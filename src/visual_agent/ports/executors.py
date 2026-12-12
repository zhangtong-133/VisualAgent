"""同步执行器协议。运行时信号仅在当前执行尝试内有效。"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from threading import Event
from typing import Protocol
from uuid import UUID

from visual_agent.domain.models import AgentAction, JsonObject, JsonValue
from visual_agent.domain.transitions import RetryPolicy


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """调用方指定步骤内容，运行时负责分配动作 ID 和执行顺序。"""

    action_type: str
    input: JsonObject = field(default_factory=dict)
    max_attempts: int = 1

    def __post_init__(self) -> None:
        if not self.action_type.strip() or self.max_attempts < 1:
            raise ValueError("An action needs a type and a positive attempt budget")


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    task_id: UUID
    action_id: UUID
    cancellation_signal: Event = field(default_factory=Event)
    pause_signal: Event = field(default_factory=Event)
    deadline: datetime | None = None
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    metadata: JsonObject = field(default_factory=dict)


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


class ActionExecutor(Protocol):
    """执行器只报告本次结果。无法确认外部效果时返回 UNKNOWN。"""

    def supports(self, action_type: str) -> bool: ...
    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult: ...
