import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from visual_agent.domain.models import ActionState as A
from visual_agent.domain.models import AgentAction, AgentTask
from visual_agent.domain.models import TaskState as T
from visual_agent.domain.transitions import (
    InvalidTransition,
    RetryPolicy,
    mark_uncertain,
    transition_action,
    transition_task,
)


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 12, tzinfo=UTC)
        self.task = AgentTask(
            task_id=uuid4(), request_id="demo", task_type="demo", goal={},
            created_at=self.now, updated_at=self.now,
        )
        self.action = AgentAction(
            action_id=uuid4(), task_id=self.task.task_id, action_type="observe",
            sequence=1, created_at=self.now, max_attempts=2,
        )

    def test_every_task_state_pair(self):
        allowed = {
            T.CREATED: {T.QUEUED, T.CANCELLED},
            T.QUEUED: {T.RUNNING, T.CANCELLED},
            T.RUNNING: {T.SUCCEEDED, T.FAILED, T.PAUSED, T.RECOVERING, T.CANCELLED},
            T.PAUSED: {T.RUNNING, T.CANCELLED},
            T.RECOVERING: {T.RUNNING, T.FAILED, T.CANCELLED},
        }
        for source in T:
            original = replace(self.task, status=source)
            for target in T:
                with self.subTest(source=source, target=target):
                    if target in allowed.get(source, set()):
                        updated = transition_task(original, target, self.now)
                        self.assertEqual((updated.status, updated.version), (target, 1))
                        self.assertEqual(updated.finished_at is None, target in allowed)
                    else:
                        with self.assertRaises(InvalidTransition):
                            transition_task(original, target, self.now)
                    self.assertEqual((original.status, original.version), (source, 0))

    def test_every_action_state_pair(self):
        allowed = {
            A.CREATED: {A.RUNNING},
            A.RETRY_PENDING: {A.RUNNING},
            A.RUNNING: {A.SUCCEEDED, A.FAILED, A.CANCELLED, A.RETRY_PENDING},
        }
        for source in A:
            attempt = 0 if source == A.CREATED else 1
            original = replace(self.action, status=source, attempt=attempt)
            for target in A:
                with self.subTest(source=source, target=target):
                    if target in allowed.get(source, set()):
                        updated = transition_action(original, target, self.now)
                        self.assertEqual(updated.status, target)
                        self.assertEqual(updated.attempt, attempt + (target == A.RUNNING))
                        self.assertEqual(updated.finished_at is None, target in allowed)
                    else:
                        with self.assertRaises(InvalidTransition):
                            transition_action(original, target, self.now)
                    self.assertEqual((original.status, original.attempt), (source, attempt))

    def test_retry_preserves_identity_and_cannot_exceed_budget(self):
        running = transition_action(self.action, A.RUNNING, self.now)
        self.assertEqual(RetryPolicy.after_failure(running, retryable=False), A.FAILED)
        pending = transition_action(
            running, RetryPolicy.after_failure(running, retryable=True), self.now,
            error_code="busy",
        )
        self.assertEqual((pending.status, pending.attempt), (A.RETRY_PENDING, 1))
        second = transition_action(pending, A.RUNNING, self.now + timedelta(seconds=1))
        self.assertEqual((second.action_id, second.attempt), (running.action_id, 2))
        self.assertIsNone(second.error_code)
        self.assertEqual(RetryPolicy.after_failure(second, retryable=True), A.FAILED)
        with self.assertRaises(InvalidTransition):
            transition_action(second, A.RETRY_PENDING, self.now)
        with self.assertRaises(InvalidTransition):
            RetryPolicy.after_failure(pending, retryable=True)

    def test_uncertain_outcome_requires_recovery_and_keeps_start_time(self):
        queued = transition_task(self.task, T.QUEUED, self.now)
        task = transition_task(queued, T.RUNNING, self.now)
        running = transition_action(self.action, A.RUNNING, self.now)
        later = self.now + timedelta(seconds=3)
        recovering = mark_uncertain(task, running, later)
        self.assertEqual(recovering.status, T.RECOVERING)
        self.assertEqual((running.status, running.attempt), (A.RUNNING, 1))
        with self.assertRaises(InvalidTransition):
            transition_action(running, A.RUNNING, later)
        with self.assertRaises(InvalidTransition):
            mark_uncertain(task, replace(running, task_id=uuid4()), later)
        resumed = transition_task(recovering, T.RUNNING, later)
        self.assertEqual((resumed.started_at, resumed.updated_at), (self.now, later))
