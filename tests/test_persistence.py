import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import UUID, uuid4

from visual_agent.domain.models import ActionState, AgentAction, AgentEvent, AgentTask, TaskState
from visual_agent.domain.transitions import (
    InvalidTransition, RetryPolicy, mark_uncertain, transition_action, transition_task,
)
from visual_agent.infrastructure.logging import create_logger
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork
from visual_agent.infrastructure.system import SystemClock, UUIDGenerator
from visual_agent.ports.repositories import VersionConflict


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 12, 10, tzinfo=UTC)


class FixedIDs:
    def new_id(self) -> UUID:
        return UUID(int=1)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data" / "agent.db"
        self.now = datetime(2026, 12, 12, 17, tzinfo=timezone(timedelta(hours=8)))
        self.task = AgentTask(
            task_id=uuid4(), request_id="request", task_type="demo",
            goal={"目标": [1, None, {"enabled": True}]},
            created_at=self.now, updated_at=self.now,
        )
        self.action = AgentAction(
            action_id=uuid4(), task_id=self.task.task_id, sequence=1,
            action_type="demo", input={"args": [False, "测试"]},
            created_at=self.now, max_attempts=2,
        )
        self.uow = SQLiteUnitOfWork(self.path, clock=FixedClock())

    def create_running_task(self):
        with self.uow as work:
            task = work.tasks.create(self.task)
            for state in (TaskState.QUEUED, TaskState.RUNNING):
                task = transition_task(task, state, self.now)
                work.tasks.update(task)
            work.commit()
        return task

    def test_queue_reopen_and_duplicate_request(self):
        with self.uow as work:
            created = work.tasks.create(self.task)
            queued = transition_task(created, TaskState.QUEUED, self.now)
            work.tasks.update(queued)
            work.commit()
        with SQLiteUnitOfWork(self.path) as work:
            duplicate = replace(self.task, task_id=uuid4(), goal={"changed": True})
            self.assertEqual(work.tasks.create(duplicate), queued)
            self.assertIsNone(work.tasks.get(duplicate.task_id))
            self.assertEqual(work.tasks.get_by_request_id("request"), queued)
            self.assertEqual(work.tasks.list_recoverable(), [queued])
            self.assertIs(work.tasks.get(queued.task_id).created_at.tzinfo, UTC)
            events = work.events.list_by_task(queued.task_id)
            self.assertEqual([e.event_type for e in events], ["TaskCreated", "TaskQueued"])
            self.assertEqual([e.payload["version"] for e in events], [0, 1])
            work.commit()

    def test_rollback_does_not_emit_uncommitted_events(self):
        stream = StringIO()
        work = SQLiteUnitOfWork(self.path, ids=FixedIDs(), logger=create_logger(stream))
        with work:
            work.tasks.create(self.task)
            work.rollback()
        self.assertEqual(stream.getvalue(), "")

        # 入队事件与创建事件共用 ID，只有保存点之前的创建事件可以输出。
        with work:
            work.tasks.create(self.task)
            with self.assertRaises(sqlite3.IntegrityError):
                work.tasks.update(transition_task(self.task, TaskState.QUEUED, self.now))
            self.assertEqual(stream.getvalue(), "")
            work.commit()
        self.assertEqual(json.loads(stream.getvalue())["event_type"], "TaskCreated")

    def test_failed_event_cannot_commit_a_partial_snapshot(self):
        # 复用创建事件的 ID，让任务更新后的事件插入触发唯一约束。
        with SQLiteUnitOfWork(self.path, ids=FixedIDs()) as work:
            work.tasks.create(self.task)
            work.commit()
        with SQLiteUnitOfWork(self.path, ids=FixedIDs()) as work:
            with self.assertRaises(sqlite3.IntegrityError):
                work.tasks.update(transition_task(self.task, TaskState.QUEUED, self.now))
            work.commit()
        with self.uow as work:
            self.assertEqual(work.tasks.get(self.task.task_id), self.task)
            events = work.events.list_by_task(self.task.task_id)
            self.assertEqual([e.event_id for e in events], [UUID(int=1)])

    def test_simultaneous_first_submissions_create_one_task_and_one_event(self):
        gate = Barrier(4, timeout=10)

        def submit(task):
            gate.wait()
            with SQLiteUnitOfWork(self.path) as work:
                saved = work.tasks.create(task)
                work.commit()
                return saved.task_id

        requests = [replace(self.task, task_id=uuid4()) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = set(pool.map(submit, requests))
        self.assertEqual(len(results), 1)
        with self.uow as work:
            events = work.events.list_by_task(results.pop())
            self.assertEqual([e.event_type for e in events], ["TaskCreated"])

    def test_exception_rolls_back_task_action_and_events_together(self):
        with self.assertRaises(sqlite3.IntegrityError), self.uow as work:
            work.tasks.create(self.task)
            work.actions.create(self.action)
            work.actions.create(replace(self.action, action_id=uuid4()))
        with self.uow as work:
            self.assertIsNone(work.tasks.get(self.task.task_id))
            self.assertEqual(work.actions.list_by_task(self.task.task_id), [])
            self.assertEqual(work.events.list_by_task(self.task.task_id), [])

    def test_explicit_rollback_and_uncommitted_exit(self):
        with self.uow as work:
            work.tasks.create(self.task)
        with self.uow as work:
            self.assertIsNone(work.tasks.get(self.task.task_id))
            work.tasks.create(self.task)
            work.rollback()
            with self.assertRaises(RuntimeError):
                work.tasks.create(self.task)
        with self.uow as work:
            self.assertEqual(work.events.list_by_task(self.task.task_id), [])

    def test_stale_write_and_forged_transition_leave_no_events(self):
        task = self.create_running_task()
        paused = transition_task(task, TaskState.PAUSED, self.now)
        with self.uow as work:
            work.tasks.update(paused)
            work.commit()
        with self.assertRaises(VersionConflict), self.uow as work:
            work.tasks.update(transition_task(task, TaskState.CANCELLED, self.now))
        with self.uow as work:
            with self.assertRaises(InvalidTransition):
                work.tasks.update(replace(paused, status=TaskState.SUCCEEDED, version=4))
            self.assertEqual(work.tasks.get(task.task_id), paused)
            self.assertEqual(len(work.events.list_by_task(task.task_id)), 4)
            resumed = transition_task(paused, TaskState.RUNNING, self.now)
            work.tasks.update(resumed)
            work.tasks.update(transition_task(resumed, TaskState.SUCCEEDED, self.now))
            self.assertEqual(work.tasks.list_recoverable(), [])
            events = work.events.list_by_task(task.task_id)
            self.assertEqual([e.event_type for e in events[-2:]], ["TaskResumed", "TaskSucceeded"])
            work.commit()

    def test_retry_event_order_and_nested_output(self):
        task = self.create_running_task()
        second = replace(self.action, action_id=uuid4(), sequence=2)
        with self.uow as work:
            work.actions.create(second)
            work.actions.create(self.action)
            first = transition_action(self.action, ActionState.RUNNING, self.now)
            work.actions.update(first)
            pending = transition_action(
                first, RetryPolicy.after_failure(first, retryable=True),
                FixedClock().now(), error_code="busy",
            )
            work.actions.update(pending)
            work.commit()
        with self.uow as work:
            self.assertEqual(work.actions.get(pending.action_id), pending)
            retry = transition_action(pending, ActionState.RUNNING, FixedClock().now())
            work.actions.update(retry)
            with self.assertRaises(VersionConflict):
                work.actions.update(transition_action(first, ActionState.FAILED, self.now))
            done = transition_action(
                retry, ActionState.SUCCEEDED, FixedClock().now(), output=[{"ok": True}, 0],
            )
            work.actions.update(done)
            work.commit()
        with self.uow as work:
            self.assertEqual(work.actions.list_by_task(task.task_id), [done, second])
            history = [
                e for e in work.events.list_by_task(task.task_id)
                if e.action_id == done.action_id
            ]
            self.assertEqual(
                [e.event_type for e in history],
                ["ActionCreated", "ActionStarted", "ActionAttemptFailed",
                 "ActionRetryScheduled", "ActionStarted", "ActionSucceeded"],
            )
            self.assertEqual([e.payload["attempt"] for e in history], [0, 1, 1, 1, 2, 2])
            self.assertEqual(history[2].created_at, FixedClock().now())
            self.assertEqual(history[2].payload["error_code"], "busy")

    def test_unknown_outcome_keeps_running_action_and_blocks_new_starts(self):
        task = self.create_running_task()
        other = replace(self.action, action_id=uuid4(), sequence=2)
        running = transition_action(self.action, ActionState.RUNNING, self.now)
        with self.uow as work:
            work.actions.create(self.action)
            work.actions.create(other)
            work.actions.update(running)
            work.tasks.update(mark_uncertain(task, running, self.now))
            work.commit()
        with self.uow as work:
            self.assertEqual(work.tasks.list_recoverable()[0].status, TaskState.RECOVERING)
            self.assertEqual(work.actions.get(running.action_id), running)
            with self.assertRaises(InvalidTransition):
                work.actions.update(transition_action(other, ActionState.RUNNING, self.now))
            self.assertEqual(work.events.list_by_task(task.task_id)[-1].event_type, "TaskRecovering")

    def test_final_failure_and_both_events_are_atomic(self):
        task = self.create_running_task()
        action = replace(self.action, max_attempts=1)
        running = transition_action(action, ActionState.RUNNING, self.now)
        with self.uow as work:
            work.actions.create(action)
            work.actions.update(running)
            work.commit()

        failed = transition_action(
            running, RetryPolicy.after_failure(running, retryable=True), self.now,
            error_code="exhausted",
        )
        # 同一次更新的第二条事件与第一条冲突，验证快照和两条事件一起回滚。
        stream = StringIO()
        with SQLiteUnitOfWork(self.path, ids=FixedIDs(), logger=create_logger(stream)) as work:
            with self.assertRaises(sqlite3.IntegrityError):
                work.actions.update(failed)
            work.commit()
        self.assertEqual(stream.getvalue(), "")
        with self.uow as work:
            self.assertEqual(work.actions.get(action.action_id), running)
            self.assertEqual(work.events.list_by_task(task.task_id)[-1].event_type, "ActionStarted")
            work.actions.update(failed)
            work.tasks.update(transition_task(task, TaskState.FAILED, self.now))
            work.commit()
        with self.uow as work:
            self.assertEqual(work.actions.get(action.action_id), failed)
            events = work.events.list_by_task(task.task_id)
            self.assertEqual(
                [e.event_type for e in events[-3:]],
                ["ActionAttemptFailed", "ActionFailed", "TaskFailed"],
            )

    def test_cancelled_task_cannot_start_an_action(self):
        task = self.create_running_task()
        with self.uow as work:
            work.actions.create(self.action)
            work.tasks.update(transition_task(task, TaskState.CANCELLED, self.now))
            with self.assertRaises(InvalidTransition):
                work.actions.update(transition_action(self.action, ActionState.RUNNING, self.now))
            work.commit()

    def test_event_must_reference_an_action_of_its_own_task(self):
        other = replace(self.task, task_id=uuid4(), request_id="other")
        with self.uow as work:
            work.tasks.create(self.task)
            work.tasks.create(other)
            work.actions.create(self.action)
            event = AgentEvent(
                event_id=uuid4(), event_type="Observation", task_id=self.task.task_id,
                action_id=self.action.action_id, payload={"x": [1, 2]}, created_at=self.now,
            )
            work.events.append(event)
            with self.assertRaises(sqlite3.IntegrityError):
                work.events.append(replace(event, event_id=uuid4(), task_id=other.task_id))
            self.assertEqual(work.events.list_by_task(self.task.task_id)[-1], event)
            work.commit()

    def test_migration_is_idempotent_and_rejects_newer_schema(self):
        for _ in range(2):
            with self.uow:
                pass
        db = sqlite3.connect(self.path)
        try:
            self.assertEqual(db.execute("SELECT version FROM schema_migrations").fetchall(), [(1,)])
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            db.execute("INSERT INTO schema_migrations VALUES (2)")
            db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(RuntimeError, "version: 2"), self.uow:
            self.fail("Unsupported schema opened")

    def test_timezone_and_system_services(self):
        self.assertIs(SystemClock().now().tzinfo, UTC)
        self.assertIsInstance(UUIDGenerator().new_id(), UUID)
        with self.assertRaisesRegex(ValueError, "timezone"), self.uow as work:
            work.tasks.create(replace(self.task, created_at=datetime(2026, 1, 1)))
