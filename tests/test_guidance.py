"""不依赖图像库，用脚本环境核对单步决策、回执和沙箱状态。"""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from visual_agent.adapters.grid import GridState
from visual_agent.adapters.navigation import _execute_step
from visual_agent.capabilities.localization import GridMap, WorldModel
from visual_agent.capabilities.navigation import Feedback, Guidance
from visual_agent.capabilities.perception.models import BoundingBox, FrameInfo
from visual_agent.ports.executors import ExecutionContext, Outcome


def new_frame(**changes):
    frame = FrameInfo("script", (120, 40), BoundingBox(0, 0, 120, 40))
    return replace(frame, **changes)


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        frame = new_frame(captured_at=self.now)
        self.world = WorldModel(GridMap(("...",)), (0, 0), (2, 0), frame=frame)
        self.after = replace(self.world, start=(1, 0), frame=new_frame(captured_at=self.now))
        self.guidance = Guidance(self.world)

    def verify(self, after, moved=True):
        return self.guidance.verify(after, moved=moved, observed_since=self.now, now=self.now)

    def test_read_only_guidance_needs_no_executor_or_pixels(self):
        self.assertEqual(Guidance(replace(self.world, frame=None)).next_cell, (1, 0))
        for world, reason in (
            (replace(self.world, start=None), "start_not_found"),
            (replace(self.world, goal=None), "goal_not_found"),
            (replace(self.world, ambiguous_markers=True), "ambiguous_markers"),
            (replace(self.world, grid=GridMap((".#.",))), "unreachable"),
            (replace(self.world, start=(2, 0)), None),
        ):
            with self.subTest(reason=reason):
                decision = Guidance(world)
                self.assertIsNone(decision.next_cell)
                self.assertEqual(decision.route.reason, reason)
                self.assertEqual(decision.arrived, reason is None)
                feedback = decision.verify(self.after, moved=True, observed_since=self.now, now=self.now)
                self.assertEqual(feedback, Feedback.UNCONFIRMED)

    def test_receipt_and_position_must_agree(self):
        stationary = replace(self.after, start=(0, 0))
        self.assertEqual(self.verify(self.after), Feedback.MOVED)
        self.assertEqual(self.verify(stationary, False), Feedback.BLOCKED)
        for after, receipt in (
            (stationary, True), (stationary, None), (self.after, None), (self.after, False),
            (replace(self.after, start=None), True), (replace(self.after, start=(2, 0)), True),
            (replace(self.after, goal=(1, 0)), True), (replace(self.after, ambiguous_markers=True), True),
        ):
            with self.subTest(after=after, receipt=receipt):
                self.assertEqual(self.verify(after, receipt), Feedback.UNCONFIRMED)

    def test_only_the_new_observation_can_confirm_arrival(self):
        final = Guidance(self.after)
        at_goal = replace(self.after, start=(2, 0), frame=new_frame(captured_at=self.now))
        self.assertEqual(final.next_cell, (2, 0))
        self.assertEqual(final.verify(at_goal, moved=True, observed_since=self.now, now=self.now), Feedback.ARRIVED)

    def test_verification_requires_a_new_frame_in_the_same_view_and_time_window(self):
        for frame in (
            None, self.world.frame, new_frame(captured_at=self.now - timedelta(microseconds=1)),
            new_frame(captured_at=self.now + timedelta(microseconds=1)),
        ):
            self.assertEqual(self.verify(replace(self.after, frame=frame)), Feedback.STALE_FRAME)
        other_view = replace(self.after.frame, region=BoundingBox(1, 0, 119, 40))
        for world in (
            replace(self.after, frame=other_view),
            replace(self.after, grid=GridMap(("..#",))),
        ):
            self.assertEqual(self.verify(world), Feedback.VIEW_MISMATCH)

    def test_clock_rollback_cannot_validate_an_observation(self):
        prior = self.now - timedelta(seconds=1)
        result = self.guidance.verify(self.after, moved=True, observed_since=prior, now=self.now)
        self.assertEqual(result, Feedback.STALE_FRAME)
        with self.assertRaises(ValueError):
            self.guidance.verify(self.after, moved=True, observed_since=self.now, now=self.now.replace(tzinfo=None))


class ScriptedSandbox:
    """回执与观察独立设置，模拟回执丢失或另一种观察来源。"""

    def __init__(self, state, receipt, final):
        self.state = state
        self.receipt = receipt
        self.final = final
        self.calls = []

    def observe(self):
        position = self.final if self.calls else self.state.position
        return WorldModel(self.state.grid, position, self.state.target, frame=new_frame())

    def move(self, destination):
        self.calls.append(destination)
        return self.receipt


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.context = ExecutionContext(uuid4(), uuid4())
        self.state = GridState.parse({"rows": ["..."], "start": [0, 0], "target": [2, 0]})

    def test_scripted_environment_can_replace_image_rendering(self):
        env = ScriptedSandbox(self.state, True, (1, 0))
        result = _execute_step(self.state, env, self.context)
        self.assertEqual(result.outcome, Outcome.SUCCEEDED)
        self.assertEqual(env.calls, [(1, 0)])
        self.assertEqual(GridState.parse(result.next_action.input).position, (1, 0))
        self.assertEqual(self.state.position, (0, 0))

    def test_unconfirmed_or_contradictory_receipt_cannot_change_the_map(self):
        hidden = replace(self.state, hidden=frozenset({(1, 0)}))
        for state, receipt, position in (
            (hidden, None, (0, 0)), (hidden, True, (1, 0)), (self.state, False, (0, 0)),
        ):
            with self.subTest(receipt=receipt):
                env = ScriptedSandbox(state, receipt, position)
                result = _execute_step(state, env, self.context)
                self.assertEqual(result.error_code, "VERIFICATION_FAILED")
                self.assertFalse(result.output["verified"])
                self.assertIsNone(result.next_action)
                self.assertEqual(state.grid.rows, ("...",))

    def test_only_verified_blockage_is_committed_to_the_successor(self):
        state = replace(self.state, hidden=frozenset({(1, 0)}))
        env = ScriptedSandbox(state, False, (0, 0))
        result = _execute_step(state, env, self.context)
        self.assertEqual(result.output["feedback"], "blocked")
        following = GridState.parse(result.next_action.input)
        self.assertEqual(following.grid.rows, (".#.",))
        self.assertEqual(following.position, (0, 0))
        self.assertFalse(following.hidden)
        self.assertEqual(state.grid.rows, ("...",))
