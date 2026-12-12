"""让两个不同的应用轮流打开同一临时库，验证任务选择和动作核实边界。"""

import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from visual_agent.adapters.grid import GRID_STEP
from visual_agent.adapters.mock_executor import MockActionExecutor
from visual_agent.application.cli import main
from visual_agent.application.service import AgentService
from visual_agent.application.tasks import TaskDefinition, TaskPlan, TaskRegistry, builtin_tasks
from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import AgentTask, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork
from visual_agent.infrastructure.system import SystemClock, UUIDGenerator
from visual_agent.ports.executors import ActionResult, ActionSpec, Outcome
from visual_agent.runtime.task_manager import TaskManager


class TaskRegistryTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "shared.db"
        self.manager = TaskManager(partial(SQLiteUnitOfWork, self.path), SystemClock(), UUIDGenerator())
        self.executor = Mock()
        self.executor.supports.side_effect = lambda name: name == "replay.frame"
        self.executor.execute.return_value = ActionResult(Outcome.SUCCEEDED, {"frame": 1})
        self.verify = Mock(return_value=ActionResult(Outcome.SUCCEEDED))
        self.replay = TaskDefinition(
            "replay", frozenset({"replay.frame"}),
            lambda goal, delay: TaskPlan(goal, (ActionSpec("replay.frame", goal),)),
            self.executor, self.verify,
        )

    def service(self, registry=None, *, interactive=False):
        registry = registry or builtin_tasks()
        runtime = build_runtime(registry, self.path, verifier=registry.verify)
        self.addCleanup(runtime.shutdown)
        return AgentService(runtime, registry=registry, interactive=interactive)

    def queue(self, task_type, *actions):
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id=str(uuid4()), task_type=task_type,
            goal={}, created_at=now, updated_at=now,
        )
        self.manager.submit(task, [ActionSpec(name) for name in actions])
        return task.task_id

    def test_custom_registration_drives_both_cli_modes(self):
        registry = TaskRegistry(self.replay)
        for args, commands in (
            (["task", "create", "--type", "replay"], ""),
            (["runtime", "start"], "task create\nruntime wait\nexit\n"),
        ):
            output = StringIO()
            with redirect_stdout(output), patch("sys.stdin", StringIO(commands)):
                self.assertEqual(main(["--db", str(self.path), *args], registry=registry), 0)
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            if commands:
                self.assertEqual(rows[-1]["tasks"], {"SUCCEEDED": 2})
            else:
                self.assertEqual(rows[-1]["status"], "SUCCEEDED")
        self.assertEqual(self.executor.execute.call_count, 2)

    def test_invalid_registrations_and_cross_owner_plans_are_rejected(self):
        for definitions in (
            (), (self.replay, self.replay),
            (self.replay, replace(self.replay, name="other")),
            (replace(self.replay, actions=frozenset({"unhandled"})),),
        ):
            with self.assertRaises(ValueError):
                TaskRegistry(*definitions)
        invalid = replace(self.replay, prepare=lambda goal, delay: TaskPlan(goal, (ActionSpec("move"),)))
        with self.assertRaises(ValueError):
            self.service(TaskRegistry(invalid)).create({}, None, 0)
        self.assertFalse(self.path.exists())

    def test_registration_freezes_action_names(self):
        names = {"replay.frame"}
        registry = TaskRegistry(replace(self.replay, actions=names))
        names.add("other")
        self.assertFalse(registry.supports("other"))
        self.assertEqual(registry.recovery_scope(), {"replay": frozenset({"replay.frame"})})

    def test_prepare_snapshots_goal_and_action_input_before_dependency_checks(self):
        buffer = {"frame": [1]}
        plan = TaskPlan(buffer, (ActionSpec("replay.frame", buffer),))

        def reuse_buffer():
            buffer["frame"].append(2)

        replay = replace(self.replay, prepare=Mock(return_value=plan), unavailable_reason=reuse_buffer)
        snapshot = TaskRegistry(replay).prepare("replay", {}, 0)
        self.assertEqual(snapshot.goal, {"frame": [1]})
        self.assertEqual(snapshot.steps[0].input, {"frame": [1]})

    def test_service_uses_runtime_registry_and_rejects_inconsistent_bindings(self):
        registry = TaskRegistry(self.replay)
        other = TaskRegistry(replace(self.replay, executor=Mock()))
        runtime = build_runtime(registry, self.path, verifier=registry.verify)
        self.addCleanup(runtime.shutdown)
        with self.assertRaises(ValueError):
            AgentService(runtime, registry=other)
        with self.assertRaises(ValueError):
            AgentService(build_runtime(registry, self.path, verifier=other.verify))
        self.assertFalse(self.path.exists())
        service = AgentService(runtime)
        self.assertIs(service.registry, registry)
        self.assertEqual(service.create({}, None, 0)["task_type"], "replay")

    @patch("visual_agent.application.tasks.vision_available", return_value=True)
    def test_legacy_executor_only_recovers_and_submits_supported_actions(self, _available):
        pending = self.queue("navigate", GRID_STEP)
        runtime = build_runtime(MockActionExecutor(), self.path)
        self.addCleanup(runtime.shutdown)
        service = AgentService(runtime)
        before = service.describe(pending)
        self.assertEqual(service.create({}, None, 0)["status"], TaskState.SUCCEEDED)
        self.assertEqual(service.describe(pending), before)
        with self.assertRaises(InvalidTransition):
            service.create({}, None, 0, task_type="navigate")
        self.assertEqual(len(runtime.list_tasks()), 2)

    def test_optional_import_failure_does_not_block_other_tasks(self):
        key = self.queue("replay", "replay.frame")
        unavailable = Mock(side_effect=ImportError("optional library missing"))
        service = self.service(builtin_tasks(replace(self.replay, unavailable_reason=unavailable)))
        before = service.describe(key)
        self.assertEqual(service.create({}, None, 0)["status"], TaskState.SUCCEEDED)
        self.assertEqual(service.describe(key), before)
        with self.assertRaisesRegex(RuntimeError, "optional library missing"):
            service.create({}, None, 0, task_type="replay")

    def test_invalid_plan_cannot_trigger_startup_dispatch(self):
        key = self.queue("demo", "observe")
        for goal, step in (
            ({"score": float("inf")}, ActionSpec("replay.frame")),
            ({}, ActionSpec("replay.frame", {"position": (1, 2)})),
            ({}, ActionSpec("replay.frame", {"score": float("nan")})),
            ({}, ActionSpec("replay.frame", max_attempts=2**63)),
        ):
            with self.subTest(goal=goal, step=step):
                prepare = Mock(return_value=TaskPlan(goal, (step,)))
                service = self.service(builtin_tasks(replace(self.replay, prepare=prepare)))
                with self.assertRaises(ValueError):
                    service.create({}, None, 0, task_type="replay")
                service.runtime.shutdown()
                self.assertEqual(service.runtime.get_task(key).status, TaskState.QUEUED)
                self.assertEqual(len(service.runtime.list_tasks()), 1)

    def test_legacy_action_with_same_request_and_task_type_is_a_conflict(self):
        old = self.queue("demo", "legacy.move")
        local = self.queue("demo", "observe")
        service = self.service()
        with self.assertRaises(InvalidTransition):
            service.create({}, service.describe(old)["request_id"], 0)
        self.assertIsNone(service.last_id)
        self.assertEqual(service.runtime.get_task(local).status, TaskState.QUEUED)

    def test_only_compatible_plans_start_and_interrupted_foreign_actions_remain_untouched(self):
        queued = self.queue("replay", "replay.frame")
        running = self.queue("replay", "replay.frame")
        self.manager.begin(running)
        old = self.queue("demo", "observe", "legacy.move")
        unknown = self.queue("other", "move")
        local = self.queue("demo", "observe")
        service = self.service()
        runtime = service.runtime
        untouched = [queued, running, old, unknown]
        before = {key: (runtime.task_snapshot(key), runtime.list_events(key)) for key in untouched}
        service.start()
        runtime.wait_until_idle(5)
        self.assertEqual(runtime.get_task(local).status, TaskState.SUCCEEDED)
        for key in untouched:
            with self.assertRaises(InvalidTransition):
                service.control("cancel", key)
            self.assertEqual((runtime.task_snapshot(key), runtime.list_events(key)), before[key])
        runtime.shutdown()

        # 切换到原应用。排队动作只执行一次，中断动作只核实一次。
        owner = self.service(TaskRegistry(self.replay))
        owner.start()
        owner.runtime.wait_until_idle(5)
        self.assertEqual(self.executor.execute.call_count, 1)
        self.assertEqual(self.executor.execute.call_args.args[0].task_id, queued)
        self.assertEqual(self.verify.call_count, 1)
        self.assertEqual(self.verify.call_args.args[0].task_id, running)
        for key in (queued, running):
            self.assertEqual(owner.runtime.get_task(key).status, TaskState.SUCCEEDED)

    def test_missing_dependency_preserves_queued_attempt(self):
        key = self.queue("navigate", GRID_STEP)
        service = self.service()
        before = service.describe(key)
        with patch("visual_agent.application.tasks.vision_available", return_value=False):
            service.create({}, None, 0)
        self.assertEqual(service.describe(key), before)

    def test_cross_type_duplicate_does_not_replace_last(self):
        first = self.service()
        first.create({}, "existing", 0)
        first.runtime.shutdown()
        other = self.service(TaskRegistry(self.replay), interactive=True)
        other.start()
        previous = other.create({}, "new", 0)
        with self.assertRaises(InvalidTransition):
            other.create({}, "existing", 0)
        self.assertEqual(other.resolve_id("last"), previous["task_id"])
        self.assertEqual(len(other.runtime.list_tasks()), 2)

    def test_conflicting_command_does_not_start_a_queued_task(self):
        key = self.queue("replay", "replay.frame")
        service = self.service(builtin_tasks(self.replay))
        before = service.describe(key)
        with self.assertRaises(InvalidTransition):
            service.create({}, before["request_id"], 0, task_type="demo")
        self.assertEqual(service.describe(key), before)
        self.executor.execute.assert_not_called()

    def test_cross_owner_continuations_are_rejected_on_execution_and_recovery(self):
        wrong = ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("move"))
        self.executor.execute.return_value = self.verify.return_value = wrong
        service = self.service(builtin_tasks(self.replay))
        task = service.create({}, None, 0, task_type="replay")
        self.assertEqual(task["status"], TaskState.RECOVERING)
        self.assertEqual(task["error_code"], "INVALID_CONTINUATION")
        service.runtime.shutdown()
        service.start()
        service.runtime.wait_until_idle(5)
        self.verify.assert_called_once()
        self.executor.execute.assert_called_once()
        self.assertEqual(service.describe(task["task_id"]), task)
