"""按已持久化的尝试次数复现模拟结果，执行器自身不保存进度。"""

from datetime import UTC, datetime
from threading import TIMEOUT_MAX

from visual_agent.domain.models import AgentAction, JsonObject
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome


def demo_steps() -> tuple[ActionSpec, ...]:
    """移动首次失败，重试成功后继续验证。每次调用生成独立的输入。"""
    return (
        ActionSpec("observe"),
        ActionSpec("move", {"outcomes": ["failure", "success"]}, max_attempts=2),
        ActionSpec("verify"),
    )


def _seconds(options: JsonObject, name: str) -> float:
    value = options.get(name, 0)
    if type(value) is not int or not 0 <= value <= TIMEOUT_MAX * 1000:
        raise ValueError(f"{name} must be a non-negative millisecond delay within platform limits")
    return value / 1000


def _planned_outcome(options: JsonObject, attempt: int) -> str:
    outcomes = options.get("outcomes", ["success"])
    if not isinstance(outcomes, list) or not outcomes or any(
        item not in ("success", "failure", "timeout", "unknown") for item in outcomes
    ):
        raise ValueError("outcomes must be a nonempty list of mock results")
    # 尝试次数从 1 开始。列表耗尽后重复最后一个结果，便于测试重试预算。
    return outcomes[min(max(attempt, 1), len(outcomes)) - 1]


class MockActionExecutor:
    def supports(self, action_type: str) -> bool:
        return action_type in {"demo", "observe", "move", "verify"}

    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult:
        if not self.supports(action.action_type):
            return ActionResult(Outcome.FAILED, error_code="UNSUPPORTED_ACTION")
        try:
            options = action.input
            if not isinstance(options, dict):
                raise ValueError("Mock input must be a JSON object")
            outcome = _planned_outcome(options, action.attempt)
            delay = _seconds(options, "delay_ms")
            timeout = _seconds(options, "timeout_ms") if "timeout_ms" in options else float("inf")
        except ValueError as error:
            return ActionResult(Outcome.FAILED, error_code="INVALID_MOCK_INPUT", error_message=str(error))

        if context.deadline is not None:
            remaining = (context.deadline - datetime.now(UTC)).total_seconds()
            timeout = min(timeout, max(0.0, remaining))

        # 使用可中断等待，取消请求无需等到模拟耗时结束。暂停由调度器在步骤边界处理。
        if context.cancellation_signal.wait(min(delay, timeout)):
            return ActionResult(Outcome.CANCELLED)

        # 超时无法证明外部动作未生效。显式模拟未知结果时优先保留核实路径。
        if outcome == "unknown":
            return ActionResult(Outcome.UNKNOWN, error_code="MOCK_UNKNOWN", error_message="动作效果未确认")
        if outcome == "timeout" or delay >= timeout:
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
