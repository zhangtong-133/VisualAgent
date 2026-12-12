import json
import logging
import unittest
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from visual_agent.adapters.mock_executor import MockActionExecutor, demo_steps
from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import ActionState, AgentAction, AgentTask, TaskState
from visual_agent.ports.executors import ActionSpec, ExecutionContext, Outcome


def demo_task():
    now = datetime.now(UTC)
    return AgentTask(
        task_id=uuid4(), request_id="demo", task_type="demo",
        goal={"target": "private-target"}, created_at=now, updated_at=now,
    )


class MockExecutorTests(unittest.TestCase):
    def setUp(self):
        self.executor = MockActionExecutor()
        self.context = ExecutionContext(uuid4(), uuid4())

    def execute(self, **options):
        action = AgentAction(
            action_id=self.context.action_id, task_id=self.context.task_id,
            action_type="move", sequence=1, input=options,
            status=ActionState.RUNNING, attempt=1, created_at=datetime.now(UTC),
        )
        return self.executor.execute(action, self.context)

    def test_delay_and_timeout_limit_wait_without_sleeping(self):
        with patch.object(self.context.cancellation_signal, "wait", return_value=False) as wait:
            self.assertEqual(self.execute(delay_ms=500).outcome, Outcome.SUCCEEDED)
            wait.assert_called_once_with(0.5)
            result = self.execute(delay_ms=5000, timeout_ms=100)
            wait.assert_called_with(0.1)
            self.assertEqual((result.error_code, result.retryable), ("MOCK_TIMEOUT", True))

    def test_expired_deadline_times_out_immediately(self):
        self.context = ExecutionContext(
            uuid4(), uuid4(), deadline=datetime.now(UTC) - timedelta(seconds=1),
        )
        self.assertEqual(self.execute(delay_ms=5000).error_code, "MOCK_TIMEOUT")

    def test_late_wakeup_rechecks_absolute_deadline(self):
        start = datetime.now(UTC)
        deadline = start + timedelta(seconds=2)
        self.context = ExecutionContext(uuid4(), uuid4(), deadline=deadline)
        with (
            patch("visual_agent.adapters.mock_executor.datetime") as clock,
            patch.object(self.context.cancellation_signal, "wait", return_value=False) as wait,
        ):
            # 计划等待一秒，线程实际在截止时间才重新获得调度。
            clock.now.side_effect = [start, deadline]
            result = self.execute(delay_ms=1000)
        wait.assert_called_once_with(1.0)
        self.assertEqual((result.error_code, result.retryable), ("MOCK_TIMEOUT", True))

    def test_late_wakeup_rechecks_relative_timeout(self):
        with (
            patch("visual_agent.adapters.mock_executor.monotonic", side_effect=[10.0, 12.5]),
            patch.object(self.context.cancellation_signal, "wait", return_value=False),
        ):
            result = self.execute(delay_ms=1000, timeout_ms=2000)
        self.assertEqual(result.error_code, "MOCK_TIMEOUT")

    def test_deadline_requires_timezone(self):
        with self.assertRaisesRegex(ValueError, "timezone"):
            ExecutionContext(uuid4(), uuid4(), deadline=datetime(2026, 12, 12))

    def test_malformed_options_are_not_retried(self):
        for options in (
            {"outcomes": []}, {"outcomes": "failure"}, {"outcomes": ["invalid"]},
            {"delay_ms": -1}, {"timeout_ms": True}, {"delay_ms": 1.5},
        ):
            with self.subTest(options=options):
                result = self.execute(**options)
                self.assertEqual(result.outcome, Outcome.FAILED)
                self.assertEqual(result.error_code, "INVALID_MOCK_INPUT")
                self.assertFalse(result.retryable)


class MockRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "demo.db"
        self.stream = StringIO()
        self.executor = MockActionExecutor()
        self.runtime = build_runtime(self.executor, self.path, log_stream=self.stream)
        self.addCleanup(self.runtime.shutdown)
        self.runtime.start()
        self.task = demo_task()

    def logs(self):
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def test_host_log_fields_do_not_override_runtime_ids(self):
        factory = logging.getLogRecordFactory()

        def host_factory(*args, **kwargs):
            record = factory(*args, **kwargs)
            record.task_id = "host-task"
            record.action_id = "host-action"
            return record

        self.addCleanup(logging.setLogRecordFactory, factory)
        logging.setLogRecordFactory(host_factory)
        task_id = self.runtime.submit(self.task, demo_steps())
        self.runtime.wait_until_idle(5)
        self.runtime.shutdown()
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertNotIn("host-", self.stream.getvalue())
        logs = self.logs()
        self.assertIsNone(logs[-1]["task_id"])
        created = next(row for row in logs if row["event_type"] == "TaskCreated")
        self.assertEqual(created["task_id"], str(task_id))

    def test_log_failure_does_not_interrupt_dispatch_or_result_commit(self):
        def failing_factory(*args, **kwargs):
            raise RuntimeError("Host logging unavailable")

        self.addCleanup(logging.setLogRecordFactory, logging.getLogRecordFactory())
        logging.setLogRecordFactory(failing_factory)
        task_id = self.runtime.submit(self.task, demo_steps())
        self.runtime.wait_until_idle(5)
        self.runtime.shutdown()
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual(self.runtime.list_events(task_id)[-1].event_type, "TaskSucceeded")

    def test_demo_retries_one_logical_move_and_logs_committed_events(self):
        task_id = self.runtime.submit(self.task, demo_steps())
        self.runtime.wait_until_idle(5)
        self.runtime.shutdown()
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        actions = self.runtime.list_actions(task_id)
        self.assertEqual([a.action_type for a in actions], ["observe", "move", "verify"])
        self.assertEqual([a.attempt for a in actions], [1, 2, 1])
        self.assertEqual(actions[1].output, {"step": "move", "attempt": 2})

        logs = self.logs()
        self.assertEqual(logs[0]["event_type"], "RuntimeStarted")
        self.assertEqual(logs[-1]["event_type"], "RuntimeStopped")
        self.assertNotIn("private-target", self.stream.getvalue())
        events = self.runtime.list_events(task_id)
        self.assertEqual(
            [row["event_id"] for row in logs if "event_id" in row],
            [str(event.event_id) for event in events],
        )
        moves = [
            row for row in logs if row["action_id"] == str(actions[1].action_id)
            and row["event_type"] == "ActionExecuted"
        ]
        self.assertEqual([row["attempt"] for row in moves], [1, 2])
        self.assertEqual([row["outcome"] for row in moves], ["FAILED", "SUCCEEDED"])
        self.assertEqual(moves[0]["error_code"], "MOCK_FAILURE")
        self.assertTrue(moves[0]["error_message"])
        for row in moves:
            self.assertEqual(row["task_id"], str(task_id))
            self.assertGreaterEqual(row["duration_ms"], 0)

    def test_paused_retry_uses_persisted_attempt_after_restart(self):
        moving = Event()
        execute = self.executor.execute

        def pause_during_move(action, context):
            if action.action_type == "move":
                moving.set()
                if not context.pause_signal.wait(3):
                    raise TimeoutError("Missing pause signal")
            return execute(action, context)

        with patch.object(self.executor, "execute", side_effect=pause_during_move):
            task_id = self.runtime.submit(self.task, demo_steps())
            self.assertTrue(moving.wait(3))
            self.runtime.pause(task_id)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.PAUSED)
        _, move, verify = self.runtime.list_actions(task_id)
        self.assertEqual((move.status, move.attempt), (ActionState.RETRY_PENDING, 1))
        self.assertEqual(verify.attempt, 0)
        self.runtime.shutdown()

        # 新执行器没有上次调用的内存状态，重试应读取同一动作的第二个模拟结果。
        restarted = build_runtime(MockActionExecutor(), self.path)
        self.addCleanup(restarted.shutdown)
        restarted.start()
        restarted.resume(task_id)
        restarted.wait_until_idle(5)
        self.assertEqual(restarted.get_task(task_id).status, TaskState.SUCCEEDED)
        actions = restarted.list_actions(task_id)
        self.assertEqual(actions[1].action_id, move.action_id)
        self.assertEqual([action.attempt for action in actions], [1, 2, 1])

    def test_confirmed_timeout_exhausts_budget_and_stops_plan(self):
        steps = [ActionSpec("move", {"outcomes": ["timeout"]}, max_attempts=2), ActionSpec("verify")]
        task_id = self.runtime.submit(self.task, steps)
        self.runtime.wait_until_idle(5)
        task = self.runtime.get_task(task_id)
        self.assertEqual((task.status, task.error_code), (TaskState.FAILED, "MOCK_TIMEOUT"))
        self.assertEqual([a.attempt for a in self.runtime.list_actions(task_id)], [2, 0])

    def test_unknown_timeout_never_retries(self):
        options = {"outcomes": ["unknown", "success"], "delay_ms": 100, "timeout_ms": 0}
        task_id = self.runtime.submit(self.task, [ActionSpec("move", options, max_attempts=2)])
        self.runtime.wait_until_idle(5)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.RECOVERING)
        action, = self.runtime.list_actions(task_id)
        self.assertEqual((action.status, action.attempt), (ActionState.RUNNING, 1))
        attempts = [row for row in self.logs() if row["event_type"] == "ActionExecuted"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["error_code"], "MOCK_UNKNOWN")

    def test_cancel_interrupts_delay(self):
        started = Event()
        execute = self.executor.execute

        def execute_and_notify(action, context):
            started.set()
            return execute(action, context)

        with patch.object(self.executor, "execute", side_effect=execute_and_notify):
            task_id = self.runtime.submit(self.task, [ActionSpec("move", {"delay_ms": 30000})])
            self.assertTrue(started.wait(3))
            self.runtime.cancel(task_id)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.CANCELLED)
        self.assertEqual(self.runtime.list_actions(task_id)[0].status, ActionState.CANCELLED)
