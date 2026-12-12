"""从真实命令行进程验证用户可见的返回值、退出码和跨进程恢复。"""

import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer
from unittest.mock import patch
from uuid import uuid4

from visual_agent.adapters.mock_executor import MockActionExecutor
from visual_agent.application.cli import main
from visual_agent.bootstrap import build_runtime
from visual_agent.capabilities.perception import vision_available


class CliTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "模拟 任务.db"
        self.command = [sys.executable, "-B", "-m", "visual_agent", "--db", str(self.path)]
        self.env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path), PYTHONIOENCODING="utf-8")

    def invoke(self, *args, stdin="", code=0):
        result = subprocess.run(
            [*self.command, *args], input=stdin, capture_output=True, env=self.env,
            encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def query(self, *args):
        return json.loads(self.invoke(*args).stdout)

    def session(self, *lines):
        result = self.invoke("runtime", "start", stdin="\n".join(lines))
        return [json.loads(row) for row in result.stdout.splitlines()]

    def test_redirected_help_and_errors_default_to_utf8(self):
        self.env.pop("PYTHONIOENCODING", None)
        self.assertIn("模拟任务运行时", self.invoke("--help").stdout)
        error = self.invoke("task", "status", str(uuid4()), code=3)
        self.assertIn("任务不存在", error.stderr)

    def test_missing_vision_dependencies_return_install_hint(self):
        errors = StringIO()
        with patch.dict(sys.modules, {"cv2": None, "visual_agent.capabilities.perception.demo": None}):
            with redirect_stderr(errors):
                self.assertEqual(main(["vision", "demo"]), 1)
        self.assertIn(".[vision]", errors.getvalue())

    def test_replay_requires_offline_input_and_loads_vision_only_on_execution(self):
        self.assertIn("--manifest", self.invoke("plan", "replay", "--help").stdout)
        for options in ((), ("--screen",), ("--demo", "--manifest", "data.json"), ("--demo", "--threshold", "nan")):
            with self.subTest(options=options):
                self.invoke("plan", "replay", *options, code=2)
        errors = StringIO()
        with patch.dict(sys.modules, {"visual_agent.application.replay.runner": None}), redirect_stderr(errors):
            self.assertEqual(main(["--db", str(self.path), "plan", "replay", "--demo"]), 1)
        self.assertIn(".[vision]", errors.getvalue())
        self.assertFalse(self.path.exists())

    def test_plan_route_needs_no_database_or_vision_dependencies(self):
        path = self.path.with_suffix(".txt")
        path.write_text("..#..\n..#..\n.....\n", encoding="utf-8-sig")
        args = ("plan", "route", "--map", str(path), "--start", "0", "0", "--goal", "4", "0")
        result = self.query(*args)
        self.assertEqual((result["found"], result["cost"]), (True, 8))
        self.assertEqual((result["path"][0], result["path"][-1]), ([0, 0], [4, 0]))
        path.write_text("..#..", encoding="utf-8")
        self.assertEqual(self.query(*args)["reason"], "unreachable")
        path.write_text("..X..", encoding="utf-8")
        self.assertIn("地图", self.invoke(*args, code=2).stderr)
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(vision_available(), "需要视觉依赖")
    def test_navigation_pause_and_resume_across_processes(self):
        goal = {"rows": ["..."], "start": [0, 0], "target": [2, 0]}
        command = f"task create --type navigate --delay-ms 400 --goal '{json.dumps(goal)}'"
        _, _, paused = self.session(command, "task pause last", "exit")
        self.assertEqual(paused["status"], "PAUSED")
        first, pending = paused["actions"]
        self.assertEqual(pending["input"]["start"], [1, 0])
        resumed = self.query("task", "resume", paused["task_id"])
        self.assertEqual(resumed["status"], "SUCCEEDED")
        self.assertEqual(resumed["actions"][0], first)
        self.assertEqual(resumed["actions"][1]["output"]["feedback"], "arrived")

    def test_create_idempotently_then_query_task_actions_and_events(self):
        goal = {"target": "示例 目标", "options": {"visible": True}}
        args = ("task", "create", "--type", "demo", "--request-id", "demo-1")
        result = self.invoke("--log", *args, "--goal", json.dumps(goal, ensure_ascii=False))
        task = json.loads(result.stdout)
        task_id = task["task_id"]
        self.assertEqual((task["status"], task["goal"]), ("SUCCEEDED", goal))
        self.assertEqual([action["attempt"] for action in task["actions"]], [1, 2, 1])
        self.assertEqual(self.query(*args), task)
        self.assertEqual(self.query("task", "status", task_id), task)
        self.assertEqual([row["task_id"] for row in self.query("task", "list")], [task_id])
        events = self.query("task", "events", task_id)
        logs = [json.loads(row) for row in result.stderr.splitlines()]
        self.assertEqual(
            [row["event_id"] for row in logs if "event_id" in row],
            [event["event_id"] for event in events],
        )
        self.assertEqual(events[-1]["event_type"], "TaskSucceeded")
        self.assertEqual(self.query("runtime", "status"), {"status": "STOPPED", "tasks": {"SUCCEEDED": 1}})

    def test_bad_requests_have_distinct_exit_codes_and_no_partial_tasks(self):
        for goal in ("{", "[]", '{"n": NaN}', '{"n": 1e999}'):
            with self.subTest(goal=goal):
                result = self.invoke("task", "create", "--goal", goal, code=2)
                self.assertIn("JSON", result.stderr)
        self.invoke("task", "create", "--delay-ms", "-1", code=2)
        self.invoke("task", "create", "--request-id", " ", code=2)
        self.invoke("task", "status", "not-a-uuid", code=2)
        for command in ("status", "events", "cancel", "resume", "pause"):
            result = self.invoke("task", command, str(uuid4()), code=3)
            self.assertIn("任务不存在", result.stderr)
        self.assertEqual(self.query("task", "list"), [])
        task = self.query("task", "create")
        for command in ("pause", "resume", "cancel"):
            result = self.invoke("task", command, task["task_id"], code=4)
            self.assertIn("操作被拒绝", result.stderr)
        self.assertEqual(self.query("task", "status", task["task_id"]), task)

    def test_terminal_accepts_corrections_after_a_parse_error(self):
        commands = StringIO("task create --goal bad-json\ntask list\nexit\n")
        output, errors = StringIO(), StringIO()
        with (
            patch.object(commands, "isatty", return_value=True),
            patch.object(sys, "stdin", commands),
            redirect_stdout(output), redirect_stderr(errors),
        ):
            code = main(["--db", str(self.path), "runtime", "start"])
        self.assertEqual(code, 0)
        self.assertIn("JSON", errors.getvalue())
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1]), [])

    def test_pipe_stops_before_last_can_cancel_the_wrong_task(self):
        result = self.invoke("runtime", "start", code=2, stdin="\n".join([
            "task create --delay-ms 300", "task pause last",
            "task create --goal bad-json", "task cancel last", "exit",
        ]))
        self.assertIn("JSON", result.stderr)
        original, = self.query("task", "list")
        self.assertEqual(original["status"], "PAUSED")

    def test_pipe_propagates_command_errors(self):
        for command, code in ((f"task status {uuid4()}", 3), ("task create --delay-ms -1", 2)):
            with self.subTest(command=command):
                self.invoke("runtime", "start", code=code, stdin=f"{command}\ntask create\n")
                self.assertEqual(self.query("task", "list"), [])

    def test_piped_task_controls(self):
        result = self.invoke("runtime", "start", stdin="\n".join([
            """task create --goal '{"target":"中文 目标"}' --delay-ms 300""",
            "task pause last", "task resume last", "task cancel last",
            "task status last", "runtime wait", "exit",
        ]))
        ready, first, paused, resumed, cancelled, current, idle = map(json.loads, result.stdout.splitlines())
        self.assertEqual(ready["status"], "RUNNING")
        self.assertEqual(first["goal"], {"target": "中文 目标"})
        self.assertEqual([first["status"], paused["status"], resumed["status"]],
                         ["RUNNING", "PAUSED", "RUNNING"])
        self.assertEqual(current, cancelled)
        self.assertEqual(current["status"], "CANCELLED")
        self.assertEqual(idle["tasks"], {"CANCELLED": 1})
        self.assertEqual(current["actions"][-1]["attempt"], 0)

    def test_paused_task_can_resume_in_a_new_process(self):
        _, _, paused = self.session("task create --delay-ms 200", "task pause last", "exit")
        self.assertEqual(paused["status"], "PAUSED")
        completed = self.query("task", "resume", paused["task_id"])
        self.assertEqual(completed["status"], "SUCCEEDED")
        self.assertEqual([step["attempt"] for step in completed["actions"]], [1, 2, 1])

    def test_cancel_queued_task_offline_does_not_dispatch_it(self):
        _, _, queued = self.session("task create --delay-ms 700", "task create", "exit")
        self.assertEqual(queued["status"], "QUEUED")
        cancelled = self.query("task", "cancel", queued["task_id"])
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertEqual([a["attempt"] for a in cancelled["actions"]], [0, 0, 0])

    def test_cli_respects_python_runtime_ownership(self):
        owner = build_runtime(MockActionExecutor(), self.path)
        self.addCleanup(owner.shutdown)
        owner.start()
        self.assertEqual(self.query("runtime", "status")["status"], "RUNNING")
        self.invoke("runtime", "start", code=4)
        self.invoke("task", "create", code=4)
        self.assertEqual(self.query("task", "list"), [])
        owner.shutdown()
        self.assertEqual(self.query("runtime", "status")["status"], "STOPPED")

    def test_crash_and_restart_without_replaying_an_action(self):
        # 只终止测试创建的 Python 子进程。读到 RUNNING 后，首次执行意图已经提交。
        with subprocess.Popen(
            [*self.command, "runtime", "start"], env=self.env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
        ) as process:
            watchdog = Timer(20, process.kill)
            watchdog.start()
            try:
                self.assertEqual(json.loads(process.stdout.readline())["status"], "RUNNING")
                process.stdin.write("task create --delay-ms 30000\n")
                process.stdin.flush()
                running = json.loads(process.stdout.readline())
                task_id = running["task_id"]
                self.assertEqual(running["status"], "RUNNING")
                self.assertEqual(self.query("runtime", "status")["status"], "RUNNING")
                self.invoke("runtime", "start", code=4)
                self.invoke("task", "create", code=4)
                self.assertEqual(self.query("task", "status", task_id), running)
            finally:
                watchdog.cancel()
                process.kill()
                process.wait(timeout=5)

        # 离线查询只能看到中断时的快照，显式启动才执行核实。
        self.assertEqual(self.query("task", "status", task_id), running)
        for _ in range(2):
            ready, task, events = self.session(f"task status {task_id}", f"task events {task_id}", "exit")
            self.assertEqual(ready["tasks"], {"RECOVERING": 1})
            self.assertEqual(task["status"], "RECOVERING")
            self.assertEqual([a["attempt"] for a in task["actions"]], [1, 0, 0])
            self.assertEqual(sum(e["event_type"] == "ActionStarted" for e in events), 1)
            self.assertEqual(events[-1]["payload"]["decision"], "WAIT")
