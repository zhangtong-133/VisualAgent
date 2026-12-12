"""用临时文件数据库验证启动扫描、回执核实以及故障后的事务边界。"""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from visual_agent.adapters.mock_executor import MockActionExecutor
from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import ActionState, AgentTask, TaskState
from visual_agent.domain.transitions import transition_task
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork
from visual_agent.infrastructure.persistence.repositories import SQLiteActionRepository
from visual_agent.ports.executors import ActionResult, ActionSpec, Outcome


def new_task(request_id="demo"):
    now = datetime.now(UTC)
    return AgentTask(
        task_id=uuid4(), request_id=request_id, task_type="demo", goal={},
        created_at=now, updated_at=now,
    )


@contextmanager
def reject_event(path, event_type):
    """在指定事件插入时让 SQLite 报错，检验整个业务事务的回滚。"""
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("CREATE TABLE blocked_event (name TEXT)")
        db.execute("INSERT INTO blocked_event VALUES (?)", (event_type,))
        db.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON agent_events
                      WHEN NEW.event_type IN (SELECT name FROM blocked_event)
                      BEGIN SELECT RAISE(ABORT, 'event rejected'); END""")
        try:
            yield
        finally:
            db.execute("DROP TRIGGER reject_event")
            db.execute("DROP TABLE blocked_event")


def crash_before_commit():
    """仅在测试子进程中调用，绕过正常 shutdown 和 Python 的退出清理。"""
    database, receipt = sys.argv[1:]
    commit = SQLiteUnitOfWork.commit

    def interrupt_result(work):
        if any(e.event_type == "ActionSucceeded" for e in work.events.transaction_events()):
            os._exit(73)
        commit(work)

    class ExternalExecutor(MockActionExecutor):
        def execute(self, action, context):
            result = super().execute(action, context)
            # 独立回执模拟数据库事务之外已经生效的操作。
            with open(receipt, "a", encoding="utf-8") as file:
                file.write(f"{action.action_id}:{action.attempt}\n")
            return result

    with patch.object(SQLiteUnitOfWork, "commit", interrupt_result):
        runtime = build_runtime(ExternalExecutor(), database)
        runtime.start()
        try:
            runtime.submit(new_task(), [ActionSpec("move"), ActionSpec("verify")])
            runtime.wait_until_idle(5)
        finally:
            runtime.shutdown()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "recovery.db"
        self.executor = Mock(wraps=MockActionExecutor())

    def start(self, verifier=None, log_stream=None):
        runtime = build_runtime(self.executor, self.path, verifier=verifier, log_stream=log_stream)
        self.addCleanup(runtime.shutdown)
        runtime.start()
        runtime.wait_until_idle(5)
        return runtime

    def unknown(self, max_attempts=2):
        runtime = self.start()
        step = ActionSpec("move", {"outcomes": ["unknown", "success"]}, max_attempts)
        task_id = runtime.submit(new_task(), [step])
        runtime.wait_until_idle(5)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.RECOVERING)
        runtime.shutdown()
        return task_id

    def decisions(self, runtime, task_id):
        return [
            event.payload for event in runtime.list_events(task_id)
            if event.event_type == "RecoveryChecked"
        ]

    def test_crash_after_success_never_replays_before_receipt(self):
        receipt = self.path.with_suffix(".txt")
        child = subprocess.run(
            [sys.executable, "-B", "-c",
             "from test_recovery import crash_before_commit; crash_before_commit()",
             str(self.path), str(receipt)],
            env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).parent), *sys.path])),
            capture_output=True, timeout=15,
        )
        self.assertEqual(child.returncode, 73, child.stderr)
        runtime = build_runtime(self.executor, self.path)
        task, = runtime.list_tasks()
        task_id = task.task_id
        move, verify = runtime.list_actions(task_id)
        self.assertEqual(task.status, TaskState.RUNNING)
        self.assertEqual((move.status, move.attempt), (ActionState.RUNNING, 1))
        self.assertEqual(runtime.list_events(task_id)[-1].event_type, "ActionStarted")
        self.assertEqual(receipt.read_text().splitlines(), [f"{move.action_id}:1"])

        for _ in range(2):
            runtime = self.start()
            self.assertEqual(runtime.get_task(task_id).status, TaskState.RECOVERING)
            self.assertEqual(runtime.submit(new_task()), task_id)
            self.assertEqual(runtime.list_actions(task_id), [move, verify])
            self.assertEqual(self.decisions(runtime, task_id)[-1]["decision"], "WAIT")
            runtime.shutdown()
        self.executor.execute.assert_not_called()

        def lookup(action, context):
            # 同一数据库能在核实期间取得写锁，且此时只能看见已提交的恢复状态。
            with SQLiteUnitOfWork(self.path) as work:
                self.assertEqual(work.tasks.get(task_id).status, TaskState.RECOVERING)
            self.assertEqual((context.task_id, context.action_id), (task_id, move.action_id))
            if f"{action.action_id}:{action.attempt}" in receipt.read_text().splitlines():
                return ActionResult(Outcome.SUCCEEDED, output={"confirmed": True})
            return ActionResult(Outcome.UNKNOWN)

        runtime = self.start(lookup)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.executor.execute.assert_called_once()
        self.assertEqual(self.executor.execute.call_args.args[0].action_id, verify.action_id)
        confirmed, _ = runtime.list_actions(task_id)
        self.assertEqual((confirmed.attempt, confirmed.output), (1, {"confirmed": True}))
        events = runtime.list_events(task_id)
        self.assertEqual(sum(e.event_type == "TaskRecovering" for e in events), 1)
        self.assertEqual(sum(e.event_type == "ActionStarted" for e in events), 2)
        decisions = self.decisions(runtime, task_id)
        self.assertEqual([d["decision"] for d in decisions], ["WAIT", "WAIT", "CONTINUE"])
        self.assertEqual(decisions[-1]["source"], "verifier")
        runtime.shutdown()

        restarted = self.start()
        self.assertEqual(restarted.list_events(task_id), events)
        self.executor.execute.assert_called_once()

    def test_verified_success_with_next_action_continues_instead_of_finishing(self):
        task_id = self.unknown()
        result = ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("verify"))
        runtime = self.start(lambda action, context: result)
        task, actions = runtime.task_snapshot(task_id)
        self.assertEqual(task.status, TaskState.SUCCEEDED)
        self.assertEqual([a.action_type for a in actions], ["move", "verify"])
        self.assertEqual([a.attempt for a in actions], [1, 1])
        self.assertEqual(self.decisions(runtime, task_id)[0]["decision"], "CONTINUE")

    def test_continuation_insert_failure_rolls_back_verified_success(self):
        task_id = self.unknown()
        receipt = ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("verify"))
        runtime = build_runtime(self.executor, self.path, verifier=lambda *_: receipt)
        self.addCleanup(runtime.shutdown)
        before = runtime.task_snapshot(task_id)
        events = runtime.list_events(task_id)
        with reject_event(self.path, "ActionCreated"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "event rejected"):
                runtime.start()
        self.assertEqual(runtime.task_snapshot(task_id), before)
        self.assertEqual(runtime.list_events(task_id), events)
        runtime.start()
        runtime.wait_until_idle(5)
        task, actions = runtime.task_snapshot(task_id)
        self.assertEqual(task.status, TaskState.SUCCEEDED)
        self.assertEqual([a.action_type for a in actions], ["move", "verify"])
        self.assertEqual(len(self.decisions(runtime, task_id)), 1)

    def test_confirmed_retryable_failure_reuses_action_and_budget(self):
        task_id = self.unknown()
        original, old_context = self.executor.execute.call_args.args
        verifier = Mock(return_value=ActionResult(
            Outcome.FAILED, error_code="NOT_APPLIED", retryable=True,
        ))
        runtime = self.start(verifier)
        checked, fresh_context = verifier.call_args.args
        self.assertEqual(checked, original)
        self.assertIsNot(fresh_context.cancellation_signal, old_context.cancellation_signal)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual(self.decisions(runtime, task_id)[0]["decision"], "RETRY")
        calls = [call.args[0] for call in self.executor.execute.call_args_list]
        self.assertEqual([a.action_id for a in calls], [original.action_id] * 2)
        self.assertEqual([a.attempt for a in calls], [1, 2])

    def test_confirmed_failure_with_exhausted_budget_is_terminal(self):
        task_id = self.unknown(max_attempts=1)
        result = ActionResult(Outcome.FAILED, error_code="NOT_APPLIED", retryable=True)
        runtime = self.start(lambda action, context: result)
        task = runtime.get_task(task_id)
        self.assertEqual((task.status, task.error_code), (TaskState.FAILED, "NOT_APPLIED"))
        self.assertEqual(runtime.list_actions(task_id)[0].status, ActionState.FAILED)
        self.assertEqual(self.decisions(runtime, task_id)[0]["decision"], "FAIL")
        self.executor.execute.assert_called_once()

    def test_permanent_failure_does_not_consume_remaining_attempts(self):
        task_id = self.unknown(max_attempts=3)
        result = ActionResult(Outcome.FAILED, error_code="REJECTED", retryable=False)
        runtime = self.start(lambda action, context: result)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.FAILED)
        self.assertEqual(runtime.list_actions(task_id)[0].attempt, 1)
        self.executor.execute.assert_called_once()

    def test_confirmed_cancellation_is_not_replayed(self):
        task_id = self.unknown()
        verifier = Mock(return_value=ActionResult(Outcome.CANCELLED))
        runtime = self.start(verifier)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.CANCELLED)
        self.assertEqual(runtime.list_actions(task_id)[0].status, ActionState.CANCELLED)
        runtime.shutdown()
        self.start(verifier)
        verifier.assert_called_once()
        self.executor.execute.assert_called_once()

    def test_unavailable_or_invalid_receipt_does_not_block_other_tasks(self):
        task_id = self.unknown()
        verifier = Mock(side_effect=[
            OSError("offline"), ActionResult(Outcome.SUCCEEDED, output=float("nan")),
            ActionResult(Outcome.UNKNOWN, error_code="NO_RECEIPT"),
        ])
        for code in ("VERIFIER_ERROR", "INVALID_RESULT", "NO_RECEIPT"):
            runtime = self.start(verifier)
            self.assertEqual(runtime.get_task(task_id).status, TaskState.RECOVERING)
            decision = self.decisions(runtime, task_id)[-1]
            self.assertEqual((decision["decision"], decision["error_code"]), ("WAIT", code))
            other = runtime.submit(new_task(code))
            runtime.wait_until_idle(5)
            self.assertEqual(runtime.get_task(other).status, TaskState.SUCCEEDED)
            runtime.shutdown()
        calls = [call.args[0].task_id for call in self.executor.execute.call_args_list]
        self.assertEqual(calls.count(task_id), 1)

    def test_unprintable_verifier_error_does_not_abort_recovery(self):
        class BrokenReceiptError(Exception):
            def __str__(self):
                raise ValueError("bad error formatter")

        task_id = self.unknown()
        runtime = self.start(Mock(side_effect=BrokenReceiptError()))
        self.assertEqual(runtime.get_task(task_id).status, TaskState.RECOVERING)
        decision, = self.decisions(runtime, task_id)
        self.assertEqual(decision["error_code"], "VERIFIER_ERROR")
        self.assertEqual(decision["error_message"], "BrokenReceiptError")
        self.executor.execute.assert_called_once()

    def test_final_receipt_completes_without_an_extra_attempt(self):
        task_id = self.unknown()
        stream = StringIO()
        runtime = self.start(lambda action, context: ActionResult(Outcome.SUCCEEDED), stream)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual(self.decisions(runtime, task_id)[0]["decision"], "COMPLETE")
        logs = [json.loads(line) for line in stream.getvalue().splitlines()]
        check, = [row for row in logs if row["event_type"] == "RecoveryChecked"]
        self.assertEqual((check["decision"], check["source"]), ("COMPLETE", "verifier"))
        self.assertEqual((check["outcome"], check["attempt"]), ("SUCCEEDED", 1))
        self.executor.execute.assert_called_once()

    def test_stale_receipt_cannot_overwrite_cancellation(self):
        task_id = self.unknown()

        def delayed_receipt(action, context):
            # 注入另一事务已经提交的取消，模拟回执返回时原任务版本已过期。
            with SQLiteUnitOfWork(self.path) as work:
                task = work.tasks.get(task_id)
                work.tasks.update(transition_task(task, TaskState.CANCELLED, datetime.now(UTC)))
                work.commit()
            return ActionResult(Outcome.SUCCEEDED)

        runtime = self.start(delayed_receipt)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.CANCELLED)
        self.assertEqual(runtime.list_events(task_id)[-1].event_type, "TaskCancelled")
        self.assertEqual(self.decisions(runtime, task_id), [])
        self.executor.execute.assert_called_once()

    def test_result_write_failure_rolls_back_the_recovery_decision(self):
        task_id = self.unknown()
        verifier = Mock(return_value=ActionResult(Outcome.SUCCEEDED))
        runtime = build_runtime(self.executor, self.path, verifier=verifier)
        self.addCleanup(runtime.shutdown)
        before = runtime.list_events(task_id)
        with reject_event(self.path, "TaskSucceeded"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "event rejected"):
                runtime.start()
        self.assertEqual(runtime.list_events(task_id), before)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.RECOVERING)
        self.assertEqual(runtime.list_actions(task_id)[0].status, ActionState.RUNNING)
        runtime.start()
        runtime.wait_until_idle(5)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual(verifier.call_count, 2)
        self.executor.execute.assert_called_once()

    def test_interruption_between_steps_continues_from_checkpoint(self):
        steps = [ActionSpec("observe"), ActionSpec("move")]
        task_id = self.interrupt_second_dispatch(steps)
        verifier = Mock()
        restarted = self.start(verifier)
        verifier.assert_not_called()
        self.assertEqual(restarted.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual(self.decisions(restarted, task_id)[0]["source"], "checkpoint")
        self.assertEqual([call.args[0].sequence for call in self.executor.execute.call_args_list], [1, 2])

    def test_interruption_before_retry_preserves_the_retry_budget(self):
        steps = [ActionSpec("move", {"outcomes": ["failure", "success"]}, max_attempts=2)]
        task_id = self.interrupt_second_dispatch(steps)
        verifier = Mock()
        restarted = self.start(verifier)
        verifier.assert_not_called()
        self.assertEqual(restarted.get_task(task_id).status, TaskState.SUCCEEDED)
        self.assertEqual([call.args[0].attempt for call in self.executor.execute.call_args_list], [1, 2])

    def interrupt_second_dispatch(self, steps):
        update = SQLiteActionRepository.update

        def fail_second_start(repo, action):
            if action.status == ActionState.RUNNING and self.executor.execute.call_count == 1:
                raise sqlite3.OperationalError("disk full")
            update(repo, action)

        runtime = self.start()
        with patch.object(SQLiteActionRepository, "update", fail_second_start):
            task_id = runtime.submit(new_task(), steps)
            with self.assertRaisesRegex(RuntimeError, "Scheduler failed"):
                runtime.wait_until_idle(5)
            with self.assertRaisesRegex(RuntimeError, "Scheduler failed"):
                runtime.shutdown()
        return task_id

    def test_submit_transaction_failure_leaves_request_reusable(self):
        runtime = self.start()
        with reject_event(self.path, "TaskQueued"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "event rejected"):
                runtime.submit(new_task())
            self.assertEqual(runtime.list_tasks(), [])
            self.executor.execute.assert_not_called()
        task_id = runtime.submit(new_task())
        runtime.wait_until_idle(5)
        self.assertEqual(runtime.submit(new_task()), task_id)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.SUCCEEDED)
        self.executor.execute.assert_called_once()
