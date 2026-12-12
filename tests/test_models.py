import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from uuid import uuid4

from visual_agent.domain.models import AgentAction, AgentEvent, AgentTask, ActionState, TaskState
from visual_agent.ports.executors import ActionSpec


class ModelTests(unittest.TestCase):
    def setUp(self):
        now = datetime.now(UTC)
        self.task = AgentTask(task_id=uuid4(), request_id="request-1", task_type="demo",
                              goal={"target": "demo"}, created_at=now, updated_at=now)
        self.action = AgentAction(action_id=uuid4(), task_id=self.task.task_id,
                                  action_type="observe", sequence=1, created_at=now)

    def test_new_task_and_action(self):
        self.assertEqual((self.task.status, self.task.version), (TaskState.CREATED, 0))
        self.assertEqual((self.action.status, self.action.attempt), (ActionState.CREATED, 0))
        with self.assertRaises(FrozenInstanceError):
            self.task.status = TaskState.RUNNING

    def test_blank_request_id(self):
        with self.assertRaises(ValueError):
            replace(self.task, request_id=" ")

    def test_attempt_budget(self):
        for changes in [{"attempt": -1}, {"max_attempts": 0}, {"attempt": 2}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.action, **changes)

    def test_attempt_counts_must_be_integers_for_specs_and_snapshots(self):
        for value in (True, 1.5, float("inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ActionSpec("observe", max_attempts=value)
                with self.assertRaises(ValueError):
                    replace(self.action, max_attempts=value)
                with self.assertRaises(ValueError):
                    replace(self.action, attempt=value)

    def test_events_can_refer_to_task_or_action(self):
        event = AgentEvent(event_id=uuid4(), task_id=self.task.task_id,
                           event_type="TaskCreated", created_at=self.task.created_at)
        self.assertIsNone(event.action_id)
        action_event = replace(event, event_id=uuid4(), event_type="ActionCreated",
                               action_id=self.action.action_id)
        self.assertEqual(action_event.task_id, self.action.task_id)
