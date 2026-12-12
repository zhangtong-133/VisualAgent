"""按已持久化的尝试次数复现模拟结果，执行器自身不保存进度。"""

from datetime import UTC, datetime
from threading import TIMEOUT_MAX
from time import monotonic

from visual_agent.domain.models import AgentAction, JsonObject
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome


def milliseconds(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= TIMEOUT_MAX * 1000:
        raise ValueError(f"{name} 必须是平台允许的非负毫秒数")
    return value


def demo_steps(delay_ms: int = 0) -> tuple[ActionSpec, ...]:
    """移动首次失败，重试成功后继续验证。每次调用生成独立的输入。"""
    delay = milliseconds(delay_ms, "delay_ms")
    timing: JsonObject = {"delay_ms": delay} if delay else {}
    return (
        ActionSpec("observe", timing.copy()),
        ActionSpec("move", {**timing, "outcomes": ["failure", "success"]}, max_attempts=2),
        ActionSpec("verify", timing.copy()),
    )


def _planned_outcome(options: JsonObject, attempt: int) -> str:
    outcomes = options.get("outcomes", ["success"])
    if not isinstance(outcomes, list) or not outcomes or any(
        item not in ("success", "failure", "timeout", "unknown") for item in outcomes
    ):
        raise ValueError("outcomes must be a nonempty list of mock results")
    # 尝试次数从 1 开始。列表耗尽后重复最后一个结果，便于测试重试预算。
    index = max(0, attempt - 1)
    return outcomes[min(index, len(outcomes) - 1)]


def _wait_for_outcome(
    context: ExecutionContext, planned: str, delay: float, timeout: float,
) -> str:
    """取消可打断等待，暂停由调度器在步骤边界处理。"""
    deadline = context.deadline
    wait_limit = timeout
    if deadline is not None:
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        wait_limit = min(timeout, max(0.0, remaining))

    started = monotonic()
    if context.cancellation_signal.wait(min(delay, wait_limit)):
        return "cancelled"
    # 即使超时也不能把待核实的外部效果当成已确认失败。
    if planned == "unknown":
        return planned

    # 线程可能晚于计划时间醒来。相对时长使用单调时钟，绝对截止时间按 UTC 复核。
    if delay >= wait_limit or monotonic() - started >= timeout:
        return "timeout"
    if deadline is not None and datetime.now(UTC) >= deadline:
        return "timeout"
    return planned


class MockActionExecutor:
    action_types = frozenset({"demo", "observe", "move", "verify"})

    def supports(self, action_type: str) -> bool:
        return action_type in self.action_types

    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult:
        if not self.supports(action.action_type):
            return ActionResult(Outcome.FAILED, error_code="UNSUPPORTED_ACTION")
        try:
            options = action.input
            if not isinstance(options, dict):
                raise ValueError("Mock input must be a JSON object")
            planned = _planned_outcome(options, action.attempt)
            delay = milliseconds(options.get("delay_ms", 0), "delay_ms") / 1000
            timeout = float("inf")
            if "timeout_ms" in options:
                timeout = milliseconds(options["timeout_ms"], "timeout_ms") / 1000
        except ValueError as error:
            return ActionResult(Outcome.FAILED, error_code="INVALID_MOCK_INPUT", error_message=str(error))

        outcome = _wait_for_outcome(context, planned, delay, timeout)
        if outcome == "cancelled":
            return ActionResult(Outcome.CANCELLED)
        if outcome == "unknown":
            return ActionResult(Outcome.UNKNOWN, error_code="MOCK_UNKNOWN", error_message="动作效果未确认")
        if outcome == "timeout":
            return ActionResult(
                Outcome.FAILED, error_code="MOCK_TIMEOUT", error_message="动作超时且确认未生效",
                retryable=True,
            )
        if outcome == "failure":
            return ActionResult(
                Outcome.FAILED, error_code="MOCK_FAILURE", error_message="模拟执行失败",
                retryable=True,
            )
        return ActionResult(
            Outcome.SUCCEEDED, output={"step": action.action_type, "attempt": action.attempt},
        )
