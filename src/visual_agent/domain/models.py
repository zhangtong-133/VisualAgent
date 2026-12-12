from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]


def validate_attempt_budget(max_attempts: int, attempt: int = 0) -> None:
    """在提交和读取快照时使用同一规则，拒绝布尔值、浮点数和无穷大。"""
    if type(max_attempts) is not int or type(attempt) is not int:
        raise ValueError("Action attempt counts must be integers")
    if max_attempts < 1 or not 0 <= attempt <= max_attempts:
        raise ValueError("Invalid action attempt budget")


class TaskState(StrEnum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ActionState(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    RETRY_PENDING = "RETRY_PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentTask:
    """任务快照。request_id 用于提交去重，version 用于识别过期写入。"""

    task_id: UUID
    request_id: str
    task_type: str
    goal: JsonObject
    created_at: datetime
    updated_at: datetime
    status: TaskState = TaskState.CREATED
    version: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        if not self.request_id.strip() or not self.task_type.strip():
            raise ValueError("request_id and task_type must be nonempty")


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentAction:
    """同一逻辑动作重试时沿用 action_id，attempt 只统计已开始的尝试。"""

    action_id: UUID
    task_id: UUID
    action_type: str
    sequence: int
    created_at: datetime
    input: JsonObject = field(default_factory=dict)
    status: ActionState = ActionState.CREATED
    attempt: int = 0
    max_attempts: int = 1
    output: JsonValue = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        validate_attempt_budget(self.max_attempts, self.attempt)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentEvent:
    """追加式事件记录。任务级事件的 action_id 为空。"""

    event_id: UUID
    task_id: UUID
    event_type: str
    created_at: datetime
    action_id: UUID | None = None
    payload: JsonObject = field(default_factory=dict)
