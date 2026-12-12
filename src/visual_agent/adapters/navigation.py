"""受控导航的一次闭环。Runtime 决定何时调度、暂停、重试或恢复。"""

from datetime import UTC, datetime
from typing import Protocol

from visual_agent.capabilities.localization import Cell, WorldModel
from visual_agent.capabilities.navigation import Feedback, Guidance
from visual_agent.capabilities.perception import vision_available
from visual_agent.domain.models import AgentAction, JsonObject
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome

from .grid import GRID_STEP, GridEnvironment, GridState
from .mock_executor import MockActionExecutor


def navigation_step(goal: JsonObject, delay_ms: int) -> ActionSpec:
    # 空目标使用内置绕障场景，显式提供的目标则完整校验，不混入演示坐标。
    if not goal:
        goal = {"rows": [".....", ".....", "....."], "start": [0, 0], "target": [4, 0], "hidden": [[2, 0]]}
    if "delay_ms" in goal:
        raise ValueError("请通过 --delay-ms 设置动作耗时")
    return GridState.parse({**goal, "delay_ms": delay_ms}).step()


class Sandbox(Protocol):
    """一次尝试的私有环境，丢弃实例即可撤销本次移动。"""

    def observe(self) -> WorldModel: ...

    def move(self, destination: Cell) -> bool | None:
        """返回已移动、明确受阻或未收到回执。"""
        ...


def _stop_requested(context: ExecutionContext, delay_ms: int = 0) -> ActionResult | None:
    """等待不得越过截止时间。视觉计算也会耗时，每次观察后重新检查。"""
    delay = delay_ms / 1000
    deadline = context.deadline
    if deadline is not None:
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        delay = min(delay, max(0.0, remaining))
    if context.cancellation_signal.wait(delay):
        return ActionResult(Outcome.CANCELLED)
    if deadline is not None and datetime.now(UTC) >= deadline:
        # 超时只会丢弃本次沙箱副本，不提交位置或追加后续动作。
        return ActionResult(Outcome.FAILED, error_code="GRID_TIMEOUT", retryable=True)
    return None


def _execute_step(state: GridState, env: Sandbox, context: ExecutionContext) -> ActionResult:
    # 栅格环境同步生成画面，两次观察各自限定采集窗口，避免用缓存或未来帧做决策。
    started = datetime.now(UTC)
    before = env.observe()
    if stop := _stop_requested(context):
        return stop
    if before.frame is None or not started <= before.frame.captured_at <= datetime.now(UTC):
        return ActionResult(Outcome.FAILED, error_code="STALE_FRAME", retryable=True)
    if (
        before.grid != state.grid or before.ambiguous_markers
        or before.start != state.position or before.goal != state.target
    ):
        return ActionResult(Outcome.FAILED, error_code="LOCALIZATION_FAILED", retryable=True)

    guidance = Guidance(before)
    output: JsonObject = {"before": list(state.position), "planned_cost": guidance.route.cost}
    if guidance.arrived:
        return ActionResult(Outcome.SUCCEEDED, {
            **output, "feedback": "arrived", "after": list(state.position), "verified": True,
        })
    requested = guidance.next_cell
    if requested is None:
        return ActionResult(Outcome.FAILED, output, error_code="UNREACHABLE")

    if stop := _stop_requested(context, state.delay_ms):
        return stop
    moved = env.move(requested)
    verification_started = datetime.now(UTC)
    after = env.observe()
    if stop := _stop_requested(context):
        return stop
    feedback = guidance.verify(
        after, moved=moved, observed_since=verification_started, now=datetime.now(UTC),
    )
    if feedback in (Feedback.STALE_FRAME, Feedback.VIEW_MISMATCH):
        return ActionResult(Outcome.FAILED, output, error_code=feedback.name, retryable=True)
    output.update(requested=list(requested), after=list(after.start) if after.start is not None else None)
    blocked = feedback == Feedback.BLOCKED
    # 沙箱的隐藏障碍是确定的。既不能把临时失败写成墙，也不能提交站在障碍上的快照。
    if feedback == Feedback.UNCONFIRMED or blocked != (requested in state.hidden):
        # 环境是本次尝试的私有副本。验证失败时丢弃副本，重试仍从原快照开始。
        return ActionResult(
            Outcome.FAILED, {**output, "verified": False}, error_code="VERIFICATION_FAILED", retryable=True,
        )

    output.update(verified=True, feedback=feedback.value)
    if feedback == Feedback.ARRIVED:
        return ActionResult(Outcome.SUCCEEDED, output)
    if state.remaining == 1:
        return ActionResult(Outcome.FAILED, output, error_code="STEP_LIMIT")
    # 每次只提交下一次决策的快照，暂停或崩溃后不会沿旧路线继续走。
    position = state.position if blocked else requested
    following = state.advance(position, requested if blocked else None)
    return ActionResult(Outcome.SUCCEEDED, output, next_action=following.step())


class ControlledExecutor:
    """命令行共用一个执行入口，旧模拟任务继续由原执行器处理。"""

    def __init__(self):
        self.mock = MockActionExecutor()

    def supports(self, action_type: str) -> bool:
        return action_type == GRID_STEP or self.mock.supports(action_type)

    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult:
        if action.action_type != GRID_STEP:
            return self.mock.execute(action, context)
        if stop := _stop_requested(context):
            return stop
        try:
            state = GridState.parse(action.input)
        except ValueError as error:
            return ActionResult(Outcome.FAILED, error_code="INVALID_GRID", error_message=str(error))
        try:
            return _execute_step(state, GridEnvironment(state), context)
        except ImportError:
            return ActionResult(Outcome.UNKNOWN, error_code="VISION_UNAVAILABLE")

    @staticmethod
    def verify(action: AgentAction, context: ExecutionContext) -> ActionResult:
        if action.action_type != GRID_STEP:
            return ActionResult(Outcome.UNKNOWN, error_code="NO_VERIFIER")
        if not vision_available():
            return ActionResult(Outcome.UNKNOWN, error_code="VISION_UNAVAILABLE")
        # 仅限没有外部副作用的栅格沙箱。仍为 RUNNING 说明结果与下一步均未提交。
        # 不在核实回调里移动，交给 Runtime 根据剩余尝试次数决定是否重新派发。
        return ActionResult(Outcome.FAILED, error_code="GRID_NOT_COMMITTED", retryable=True)
