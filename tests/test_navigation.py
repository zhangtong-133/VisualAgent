"""受控导航走真实图像匹配与 SQLite 事务，不调用桌面采集或输入设备。"""

import os
import subprocess
import sys
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from visual_agent.adapters.grid import GridEnvironment
from visual_agent.adapters.navigation import ControlledExecutor
from visual_agent.application.service import AgentService
from visual_agent.bootstrap import build_runtime
from visual_agent.capabilities.perception import vision_available
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork


def navigation_runtime(path):
    executor = ControlledExecutor()
    return build_runtime(executor, path, verifier=executor.verify)


def crash_during_second_step(path, *, after_commit=False):
    """第二步发现障碍后，在结果事务提交前或刚提交后强制退出子进程。"""
    commit = SQLiteUnitOfWork.commit
    completed = 0

    def interrupt(work):
        nonlocal completed
        if any(e.event_type == "ActionSucceeded" for e in work.events.transaction_events()):
            completed += 1
            if completed == 2:
                if after_commit:
                    commit(work)
                os._exit(74)
        commit(work)

    with patch.object(SQLiteUnitOfWork, "commit", interrupt):
        runtime = navigation_runtime(path)
        try:
            AgentService(runtime).create({}, None, 0, task_type="navigate")
        finally:
            runtime.shutdown()


@unittest.skipUnless(vision_available(), "需要视觉依赖")
class NavigationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "导航.db"
        self.runtime = self.open_runtime()
        self.service = AgentService(self.runtime)

    def open_runtime(self):
        runtime = navigation_runtime(self.path)
        self.addCleanup(runtime.shutdown)
        return runtime

    def create(self, **options):
        goal = {"rows": ["..."], "start": [0, 0], "target": [2, 0], **options}
        return self.service.create(goal, None, 0, task_type="navigate")

    def test_hidden_wall_changes_route_and_duplicate_request_is_read_only(self):
        task = self.service.create({}, "nav-1", 0, task_type="navigate")
        self.assertEqual(task["status"], "SUCCEEDED")
        actions = task["actions"]
        self.assertEqual([a.sequence for a in actions], list(range(1, 8)))
        self.assertTrue(all(a.output["verified"] for a in actions))
        blocked = actions[1].output
        self.assertEqual(blocked["feedback"], "blocked")
        self.assertEqual(blocked["before"], blocked["after"])
        self.assertEqual(actions[2].input["rows"][0], "..#..")
        self.assertEqual(actions[2].output["requested"], [1, 1])
        self.assertEqual(actions[-1].output["after"], [4, 0])
        for current, following in zip(actions, actions[1:]):
            self.assertEqual(current.output["after"], following.input["start"])
        repeat = self.service.create({}, "nav-1", 0, task_type="navigate")
        self.assertEqual(repeat, task)

    def test_unreachable_budget_and_arrival_boundaries(self):
        blocked = self.create(hidden=[[1, 0]])
        self.assertEqual((blocked["status"], blocked["error_code"]), ("FAILED", "UNREACHABLE"))
        limited = self.create(max_steps=1)
        self.assertEqual((limited["error_code"], len(limited["actions"])), ("STEP_LIMIT", 1))
        self.assertEqual(self.create(max_steps=2)["status"], "SUCCEEDED")
        with patch.object(GridEnvironment, "move") as move:
            arrived = self.create(start=[2, 0])
            self.assertEqual(arrived["actions"][0].output["feedback"], "arrived")
            move.assert_not_called()

    def test_unverified_move_retries_from_last_committed_position(self):
        original = GridEnvironment.move
        calls = []

        def drop_first(env, cell):
            calls.append((env.position, cell))
            return True if len(calls) == 1 else original(env, cell)

        with patch.object(GridEnvironment, "move", drop_first):
            task = self.create()
        self.assertEqual(task["status"], "SUCCEEDED")
        self.assertEqual([a.attempt for a in task["actions"]], [2, 1])
        self.assertEqual(calls[0], calls[1])
        events = self.service.events(task["task_id"])
        failed = [e for e in events if e.event_type == "ActionAttemptFailed"]
        self.assertEqual(failed[0].payload["error_code"], "VERIFICATION_FAILED")

    def test_persistent_mismatch_stops_without_creating_a_successor(self):
        with patch.object(GridEnvironment, "move", return_value=True):
            task = self.create()
        action, = task["actions"]
        self.assertEqual((task["status"], task["error_code"]), ("FAILED", "VERIFICATION_FAILED"))
        self.assertEqual(action.attempt, 3)
        self.assertFalse(action.output["verified"])

    def test_reused_or_older_frame_cannot_confirm_a_blocked_move(self):
        observe = GridEnvironment.observe

        def repeat(env):
            if not hasattr(env, "previous"):
                env.previous = observe(env)
            return env.previous

        def delayed(env):
            world = observe(env)
            if not hasattr(env, "previous"):
                env.previous = world
                return world
            old = replace(world.frame, captured_at=world.frame.captured_at - timedelta(minutes=1))
            return replace(world, frame=old)

        for reader in (repeat, delayed):
            with self.subTest(reader=reader), patch.object(GridEnvironment, "observe", reader):
                task = self.create(hidden=[[1, 0]])
                action, = task["actions"]
                self.assertEqual((task["status"], action.error_code, action.attempt), ("FAILED", "STALE_FRAME", 3))
                self.assertNotIn("feedback", action.output)

    def test_future_or_unrelated_frame_cannot_confirm_arrival(self):
        observe = GridEnvironment.observe

        def misaligned(env):
            world = observe(env)
            if env.position == env.state.position:
                return world
            return replace(world, frame=replace(world.frame, **change))

        for change in (
            {"captured_at": datetime.now(UTC) + timedelta(days=1)},
            {"source": "other"},
            {"source_size": (500, 500)},
        ):
            with self.subTest(change=change), patch.object(GridEnvironment, "observe", misaligned):
                task = self.create(target=[1, 0])
                self.assertEqual(task["status"], "FAILED")
                self.assertNotIn("feedback", task["actions"][0].output)

    def test_stale_initial_frame_does_not_authorize_movement(self):
        observe = GridEnvironment.observe

        def cached(env):
            world = observe(env)
            old = replace(world.frame, captured_at=world.frame.captured_at - timedelta(days=1))
            return replace(world, frame=old)

        with patch.object(GridEnvironment, "observe", cached), patch.object(GridEnvironment, "move") as move:
            task = self.create()
        move.assert_not_called()
        self.assertEqual(task["error_code"], "STALE_FRAME")

    def test_pause_keeps_next_step_and_resume_uses_persisted_position(self):
        execute = ControlledExecutor.execute

        def wait_for_pause(executor, action, context):
            if not context.pause_signal.wait(5):
                raise TimeoutError("未收到暂停信号")
            return execute(executor, action, context)

        self.runtime.start()
        service = AgentService(self.runtime, interactive=True)
        with patch.object(ControlledExecutor, "execute", wait_for_pause):
            task = service.create({}, None, 0, task_type="navigate")
            paused = service.control("pause", task["task_id"])
        self.assertEqual(paused["status"], "PAUSED")
        first, second = paused["actions"]
        self.assertEqual((first.status, second.status), ("SUCCEEDED", "CREATED"))
        self.runtime.shutdown()
        resumed = AgentService(self.open_runtime()).control("resume", task["task_id"])
        self.assertEqual(resumed["status"], "SUCCEEDED")
        self.assertEqual(resumed["actions"][0], first)

    def test_cancel_interrupts_wait_and_creates_no_successor(self):
        self.runtime.start()
        service = AgentService(self.runtime, interactive=True)
        task = service.create({}, None, 30000, task_type="navigate")
        cancelled = service.control("cancel", task["task_id"])
        action, = cancelled["actions"]
        self.assertEqual((cancelled["status"], action.status), ("CANCELLED", "CANCELLED"))

    def test_expired_deadline_stops_before_moving(self):
        execute = ControlledExecutor.execute

        def expire(executor, action, context):
            expired = datetime.now(UTC) - timedelta(seconds=1)
            return execute(executor, action, replace(context, deadline=expired))

        with patch.object(ControlledExecutor, "execute", expire), patch.object(GridEnvironment, "move") as move:
            task = self.create()
        move.assert_not_called()
        self.assertEqual((task["status"], task["error_code"]), ("FAILED", "GRID_TIMEOUT"))

    def test_deadline_during_verification_discards_tentative_movement(self):
        execute = ControlledExecutor.execute
        observe = GridEnvironment.observe
        now = datetime.now(UTC)
        deadline = now + timedelta(minutes=1)

        def start_attempt(executor, action, context):
            clock.now.side_effect = datetime.now
            return execute(executor, action, replace(context, deadline=deadline))

        def slow_verification(env):
            if env.position != env.state.position:
                clock.now.side_effect = None
                clock.now.return_value = deadline
            return observe(env)

        with (
            patch("visual_agent.adapters.navigation.datetime") as clock,
            patch.object(ControlledExecutor, "execute", start_attempt),
            patch.object(GridEnvironment, "observe", slow_verification),
        ):
            task = self.create()
        action, = task["actions"]
        self.assertEqual((action.error_code, action.attempt), ("GRID_TIMEOUT", 3))
        self.assertEqual(action.input["start"], [0, 0])
        self.assertIsNone(action.output)

    def crash_child(self, *, after_commit):
        child = subprocess.run(
            [sys.executable, "-B", "-c", "from test_navigation import crash_during_second_step;"
             "import sys; crash_during_second_step(sys.argv[1], after_commit=sys.argv[2]=='1')",
             str(self.path), str(int(after_commit))],
            env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).parent), *sys.path])),
            capture_output=True, timeout=20,
        )
        self.assertEqual(child.returncode, 74, child.stderr)

    def test_crash_after_commit_keeps_discovered_obstacle_without_replaying(self):
        self.crash_child(after_commit=True)
        task, = self.runtime.list_tasks()
        first, blocked, pending = self.runtime.list_actions(task.task_id)
        self.assertEqual(blocked.output["feedback"], "blocked")
        self.assertEqual((pending.status, pending.attempt), ("CREATED", 0))
        self.assertEqual(pending.input["rows"][0], "..#..")
        self.runtime.start()
        self.runtime.wait_until_idle(10)
        finished, actions = self.runtime.task_snapshot(task.task_id)
        self.assertEqual(finished.status, "SUCCEEDED")
        self.assertEqual(actions[:2], [first, blocked])
        self.assertEqual(actions[2].action_id, pending.action_id)
        self.assertEqual(actions[2].output["requested"], [1, 1])
        self.assertEqual([a.attempt for a in actions], [1] * 7)

    def test_crash_rolls_back_step_and_restarts_only_uncommitted_decision(self):
        self.crash_child(after_commit=False)
        task, = self.runtime.list_tasks()
        first, interrupted = self.runtime.list_actions(task.task_id)
        self.assertEqual((first.status, interrupted.status), ("SUCCEEDED", "RUNNING"))
        self.runtime.start()
        self.runtime.wait_until_idle(10)
        result = self.service.describe(task.task_id)
        self.assertEqual(result["status"], "SUCCEEDED")
        actions = result["actions"]
        self.assertEqual(actions[0], first)
        self.assertEqual(actions[1].action_id, interrupted.action_id)
        self.assertEqual([a.attempt for a in actions], [1, 2, 1, 1, 1, 1, 1])
        self.assertEqual(actions[1].output["feedback"], "blocked")
        self.assertEqual(actions[-1].output["after"], [4, 0])
        self.runtime.shutdown()
        restarted = self.open_runtime()
        restarted.start()
        restarted.wait_until_idle(5)
        self.assertEqual(restarted.list_actions(task.task_id), actions)
