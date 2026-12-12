"""任务和动作的生命周期规则。每次合法转换都返回新快照。"""

from dataclasses import replace
from datetime import datetime

from .models import ActionState, AgentAction, AgentTask, JsonValue, TaskState


class InvalidTransition(ValueError):
    """请求的状态转换违反生命周期规则。"""


# 同样进入 RUNNING，首次启动与暂停、异常后的恢复需要记录不同事件。
# 终态没有后继状态，因此只作为转换目标出现。
_TASK_EVENTS = {
    TaskState.CREATED: {
        TaskState.QUEUED: "TaskQueued",
        TaskState.CANCELLED: "TaskCancelled",
    },
    TaskState.QUEUED: {
        TaskState.RUNNING: "TaskStarted",
        TaskState.CANCELLED: "TaskCancelled",
    },
    TaskState.RUNNING: {
        TaskState.PAUSED: "TaskPaused",
        TaskState.RECOVERING: "TaskRecovering",
        TaskState.SUCCEEDED: "TaskSucceeded",
        TaskState.FAILED: "TaskFailed",
        TaskState.CANCELLED: "TaskCancelled",
    },
    TaskState.PAUSED: {
        TaskState.RUNNING: "TaskResumed",
        TaskState.CANCELLED: "TaskCancelled",
    },
    TaskState.RECOVERING: {
        TaskState.RUNNING: "TaskResumed",
        TaskState.FAILED: "TaskFailed",
        TaskState.CANCELLED: "TaskCancelled",
    },
}

# 一次尝试失败后，先记录失败事实，再记录安排重试或最终失败的决定。
_ACTION_EVENTS = {
    ActionState.CREATED: {ActionState.RUNNING: ("ActionStarted",)},
    ActionState.RETRY_PENDING: {ActionState.RUNNING: ("ActionStarted",)},
    ActionState.RUNNING: {
        ActionState.SUCCEEDED: ("ActionSucceeded",),
        ActionState.CANCELLED: ("ActionCancelled",),
        ActionState.FAILED: ("ActionAttemptFailed", "ActionFailed"),
        ActionState.RETRY_PENDING: ("ActionAttemptFailed", "ActionRetryScheduled"),
    },
}


def task_event(source: TaskState, target: TaskState) -> str:
    try:
        return _TASK_EVENTS[source][target]
    except KeyError:
        raise InvalidTransition(f"Task: {source} -> {target}") from None


def transition_task(
    task: AgentTask,
    target: TaskState,
    at: datetime,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
) -> AgentTask:
    """推进任务版本。恢复执行时保留首次启动时间，进入终态时记录结束时间。"""
    task_event(task.status, target)
    return replace(
        task,
        status=target,
        version=task.version + 1,
        updated_at=at,
        started_at=task.started_at or (at if target == TaskState.RUNNING else None),
        finished_at=at if target not in _TASK_EVENTS else None,
        error_code=error_code,
        error_message=error_message,
    )


class RetryPolicy:
    @staticmethod
    def after_failure(action: AgentAction, *, retryable: bool) -> ActionState:
        """仅在本次尝试已确认失败时判断重试预算。结果未知时走恢复流程。"""
        if action.status != ActionState.RUNNING:
            raise InvalidTransition("Only a running attempt can fail")
        if retryable and action.attempt < action.max_attempts:
            return ActionState.RETRY_PENDING
        return ActionState.FAILED


def action_events(action: AgentAction, target: ActionState) -> tuple[str, ...]:
    """校验转换并按写入顺序返回事件，安排重试和实际启动都要检查剩余次数。"""
    try:
        events = _ACTION_EVENTS[action.status][target]
    except KeyError:
        raise InvalidTransition(f"Action: {action.status} -> {target}") from None
    if target in (ActionState.RUNNING, ActionState.RETRY_PENDING):
        if action.attempt >= action.max_attempts:
            raise InvalidTransition("Action attempt budget exhausted")
    return events


def transition_action(
    action: AgentAction,
    target: ActionState,
    at: datetime,
    *,
    output: JsonValue = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> AgentAction:
    action_events(action, target)
    if target == ActionState.RUNNING:
        # 等待重试期间保留上次错误，直到新尝试真正开始才清空结果并计数。
        return replace(
            action,
            status=target,
            attempt=action.attempt + 1,
            started_at=at,
            error_code=None,
            error_message=None,
            output=None,
        )
    return replace(
        action,
        status=target,
        finished_at=None if target == ActionState.RETRY_PENDING else at,
        output=output,
        error_code=error_code,
        error_message=error_message,
    )


def mark_uncertain(
    task: AgentTask,
    action: AgentAction,
    at: datetime,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
) -> AgentTask:
    """只将任务转入恢复状态。动作保留 RUNNING，等待核实外部执行结果。"""
    if action.task_id != task.task_id or action.status != ActionState.RUNNING:
        raise InvalidTransition("Expected a running action of this task")
    return transition_task(
        task, TaskState.RECOVERING, at, error_code=error_code, error_message=error_message,
    )
