"""同步执行器协议。运行时信号仅在当前执行尝试内有效。"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from threading import Event
from typing import Protocol, Self
from uuid import UUID

from visual_agent.domain.models import AgentAction, JsonObject, JsonValue, validate_attempt_budget
from visual_agent.domain.transitions import RetryPolicy


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """调用方指定步骤内容，运行时负责分配动作 ID 和执行顺序。"""

    action_type: str
    input: JsonObject = field(default_factory=dict)
    max_attempts: int = 1

    def __post_init__(self) -> None:
        if not self.action_type.strip():
            raise ValueError("An action needs a type")
        validate_attempt_budget(self.max_attempts)


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    task_id: UUID
    action_id: UUID
    cancellation_signal: Event = field(default_factory=Event)
    pause_signal: Event = field(default_factory=Event)
    deadline: datetime | None = None
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    metadata: JsonObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.deadline is not None and self.deadline.utcoffset() is None:
            raise ValueError("deadline requires a timezone")


class Outcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class ActionResult:
    outcome: Outcome
    output: JsonValue = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    next_action: ActionSpec | None = None

    @classmethod
    def from_exception(cls, code: str, error: Exception) -> Self:
        """回调抛错时外部效果未知，诊断文本本身也必须能写入 SQLite。"""
        try:
            # 文件路径可能含有孤立代理字符，保留其转义形式方便排查。
            message = str(error).encode("utf-8", "backslashreplace").decode("utf-8")
        except Exception:
            # 第三方异常的 __str__ 也可能抛错，不能让它中断整个队列。
            message = type(error).__name__
        return cls(Outcome.UNKNOWN, error_code=code, error_message=message)

    def validate(self) -> None:
        """在执行器边界检查返回值，避免非法输出进入结果事务。"""
        self.validated_snapshot()

    def validated_snapshot(self) -> Self:
        """保留校验通过的 JSON 副本，执行器后续复用缓冲区不会影响调度。"""
        if not isinstance(self.outcome, Outcome) or not isinstance(self.retryable, bool):
            raise TypeError("Invalid outcome or retry flag")
        for message in (self.error_code, self.error_message):
            if message is not None and not isinstance(message, str):
                raise TypeError("Error details must be strings")
        step = self.next_action
        if step is not None:
            if self.outcome != Outcome.SUCCEEDED or not isinstance(step, ActionSpec):
                raise ValueError("Only a successful action can propose a next step")
            # 后续动作可能从内存直接派发，也可能重启后从数据库读取。
            # 拒绝 JSON 往返会改变的元组、非字符串键和超出持久化范围的计数。
            if step.max_attempts > 2**63 - 1:
                raise ValueError("Next action attempt budget exceeds storage range")
            if not isinstance(step.input, dict):
                raise TypeError("Next action input must be a JSON object")
        # Python 的浮点数允许 NaN 和无穷值，标准 JSON 无法表示它们。
        fields = (
            self.output, step.input if step else None,
            self.error_code, self.error_message, step.action_type if step else None,
        )
        encoded = json.dumps(fields, allow_nan=False, ensure_ascii=False).encode("utf-8")
        output, inputs, *_ = json.loads(encoded)
        if step is not None:
            if inputs != step.input:
                raise TypeError("Next action input must survive a JSON round trip")
            step = replace(step, input=inputs)
        return replace(self, output=output, next_action=step)


# 核实回调只查询指定动作此次尝试的外部回执，不具备重新执行的职责。
type ActionVerifier = Callable[[AgentAction, ExecutionContext], ActionResult]


def checked_result(result: object, *, last: bool = True) -> ActionResult:
    """执行和核实共用相同的返回值约束，格式错误时不能推断动作是否生效。"""
    try:
        if not isinstance(result, ActionResult):
            raise TypeError("Expected an ActionResult")
        if result.next_action is not None and not last:
            raise ValueError("Cannot extend a plan with pending steps")
        return result.validated_snapshot()
    except (TypeError, ValueError, RecursionError) as error:
        return ActionResult.from_exception("INVALID_RESULT", error)


class ActionExecutor(Protocol):
    """执行器只报告本次结果。无法确认外部效果时返回 UNKNOWN。"""

    def supports(self, action_type: str) -> bool: ...
    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult: ...
