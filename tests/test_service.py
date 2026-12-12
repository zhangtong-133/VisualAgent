import unittest
from unittest.mock import Mock
from uuid import uuid4

from visual_agent.application.service import AgentService
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.runtime.runtime import AgentRuntime


class AgentServiceTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Mock(spec=AgentRuntime)
        self.service = AgentService(self.runtime)

    def test_invalid_request_never_starts_recovery(self):
        for goal, request_id, delay in (
            ([], None, 0), ({"n": float("nan")}, None, 0), ({"text": "\ud800"}, None, 0),
            ({}, " ", 0), ({}, None, -1), ({}, None, False),
        ):
            with self.subTest(goal=goal, request_id=request_id, delay=delay):
                with self.assertRaises(ValueError):
                    self.service.create(goal, request_id, delay)
        self.runtime.start.assert_not_called()
        self.runtime.submit.assert_not_called()

    def test_last_refers_to_the_id_returned_for_duplicate_requests(self):
        original_id = uuid4()
        self.runtime.submit.return_value = original_id
        self.runtime.get_task.return_value.task_type = "demo"
        self.runtime.list_actions.return_value = []
        interactive = AgentService(self.runtime, interactive=True)
        with self.assertRaises(ValueError):
            interactive.resolve_id("last")
        with unittest.mock.patch.object(interactive, "describe") as describe:
            interactive.create({}, "existing", 0)
            describe.assert_called_once_with(original_id)
        self.assertEqual(interactive.resolve_id("last"), original_id)
        self.runtime.wait_for_dispatch.assert_called_once()
        self.runtime.wait_until_idle.assert_not_called()
        self.runtime.start.assert_not_called()

    def test_invalid_navigation_never_starts_recovery(self):
        goal = {"rows": ["..."], "start": [0, 0], "target": [2, 0]}
        for changes in (
            {"rows": ["..", "."]}, {"start": [True, 0]}, {"target": [3, 0]},
            {"max_steps": 0}, {"max_steps": True}, {"hidden": [[0, 0]]},
            {"hidden": [[2, 0]]}, {"hidden": [1, 0]}, {"unexpected": 1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.service.create({**goal, **changes}, None, 0, task_type="navigate")
        self.runtime.start.assert_not_called()
        self.runtime.submit.assert_not_called()

    def test_missing_navigation_dependencies_do_not_dispatch_other_tasks(self):
        with unittest.mock.patch("visual_agent.application.tasks.vision_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "vision"):
                self.service.create({}, None, 0, task_type="navigate")
        self.runtime.start.assert_not_called()
        self.runtime.submit.assert_not_called()

    def test_illegal_resume_does_not_start_other_tasks(self):
        self.runtime.task_snapshot.return_value = (Mock(task_type="demo", status="SUCCEEDED"), [])
        with self.assertRaises(InvalidTransition):
            self.service.control("resume", uuid4())
        self.runtime.start.assert_not_called()
        self.runtime.resume.assert_not_called()

    def test_missing_vision_does_not_consume_a_paused_navigation_attempt(self):
        self.runtime.task_snapshot.return_value = (Mock(task_type="navigate", status="PAUSED"), [])
        for interactive in (True, False):
            service = AgentService(self.runtime, interactive=interactive)
            with unittest.mock.patch("visual_agent.application.tasks.vision_available", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "vision"):
                    service.control("resume", uuid4())
        self.runtime.start.assert_not_called()
        self.runtime.resume.assert_not_called()
