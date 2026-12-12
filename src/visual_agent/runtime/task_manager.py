"""协调任务、动作和事件的事务边界。执行器调用始终位于两个事务之间。"""

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from visual_agent.domain.models import ActionState, AgentAction, AgentTask, TaskState
from visual_agent.domain.transitions import (
    InvalidTransition, RetryPolicy, mark_uncertain, transition_action, transition_task,
)
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome
from visual_agent.ports.unit_of_work import Clock, IDGenerator, UnitOfWork


def resolve_action(
    action: AgentAction, result: ActionResult, now: datetime,
    *, retry_policy: RetryPolicy, cancelled: bool = False,
) -> AgentAction:
    """首次执行和重启核实共用同一套重试规则。未确认的动作保留原执行意图。"""
    if result.outcome == Outcome.UNKNOWN:
        return action
    if result.outcome == Outcome.SUCCEEDED:
        target = ActionState.SUCCEEDED
    elif result.outcome == Outcome.CANCELLED:
        target = ActionState.CANCELLED
    else:
        target = retry_policy.after_failure(action, retryable=result.retryable and not cancelled)
    return transition_action(
        action, target, now, output=result.output,
        error_code=result.error_code, error_message=result.error_message,
    )


@dataclass(frozen=True, slots=True)
class Attempt:
    """单次执行及本次调度尚未开始的步骤。只有工作线程会消费队列。"""

    task: AgentTask
    action: AgentAction
    context: ExecutionContext
    remaining: deque[AgentAction]

    def resolve(self, result: ActionResult, now: datetime) -> tuple[AgentAction, AgentTask]:
        """先确认外部动作的结果，再决定任务是否继续。未知结果优先于控制请求。"""
        cancelled = self.context.cancellation_signal.is_set()
        action = resolve_action(
            self.action, result, now, retry_policy=self.context.retry_policy, cancelled=cancelled,
        )
        if action.status == ActionState.RUNNING:
            recovering = mark_uncertain(
                self.task, self.action, now,
                error_code=result.error_code, error_message=result.error_message,
            )
            return self.action, recovering
        # 取消不能抹去已确认的动作效果。最后一步已完成时，暂停也不能阻止任务结束。
        if cancelled or action.status == ActionState.CANCELLED:
            task = transition_task(self.task, TaskState.CANCELLED, now)
        elif action.status == ActionState.FAILED:
            task = transition_task(
                self.task, TaskState.FAILED, now,
                error_code=result.error_code, error_message=result.error_message,
            )
        elif action.status == ActionState.SUCCEEDED and not self.remaining and result.next_action is None:
            task = transition_task(self.task, TaskState.SUCCEEDED, now)
        elif self.context.pause_signal.is_set():
            task = transition_task(self.task, TaskState.PAUSED, now)
        else:
            task = self.task
        return action, task


def require_task(work: UnitOfWork, task_id: UUID) -> AgentTask:
    task = work.tasks.get(task_id)
    if task is None:
        raise KeyError(task_id)
    return task


class TaskManager:
    def __init__(self, work: Callable[[], UnitOfWork], clock: Clock, ids: IDGenerator):
        self.work = work
        self.clock = clock
        self.ids = ids

    def status(self, task_id: UUID) -> TaskState:
        with self.work() as work:
            return require_task(work, task_id).status

    def add_step(
        self, work: UnitOfWork, task_id: UUID, sequence: int, step: ActionSpec, now: datetime,
    ) -> AgentAction:
        action = AgentAction(
            task_id=task_id, action_id=self.ids.new_id(), action_type=step.action_type,
            input=step.input, sequence=sequence, max_attempts=step.max_attempts, created_at=now,
        )
        work.actions.create(action)
        return action

    def submit(self, task: AgentTask, steps: Sequence[ActionSpec] | None) -> tuple[UUID, bool]:
        """返回任务 ID 和是否需要入队。重复请求不再生成动作或生命周期事件。"""
        with self.work() as work:
            existing = work.tasks.get_by_request_id(task.request_id)
            if existing is not None:
                return existing.task_id, False
            if steps is None:
                steps = [ActionSpec(task.task_type, task.goal)]
            if not steps:
                raise ValueError("A task needs at least one step")
            work.tasks.create(task)
            now = self.clock.now()
            for sequence, step in enumerate(steps, start=1):
                self.add_step(work, task.task_id, sequence, step, now)
            work.tasks.update(transition_task(task, TaskState.QUEUED, now))
            work.commit()
            return task.task_id, True

    def cancel_pending(self, task_id: UUID) -> None:
        with self.work() as work:
            task = require_task(work, task_id)
            if task.status == TaskState.CANCELLED:
                return
            if task.status == TaskState.RUNNING:
                raise InvalidTransition("Running task requires confirmation from its executor")
            work.tasks.update(transition_task(task, TaskState.CANCELLED, self.clock.now()))
            work.commit()

    def begin(self, task_id: UUID) -> Attempt | None:
        """领取和恢复时各读取一次计划。暂停后丢弃内存队列，以持久化快照为准。"""
        with self.work() as work:
            task = require_task(work, task_id)
            if task.status not in (TaskState.QUEUED, TaskState.PAUSED, TaskState.RECOVERING):
                return None

            actions = work.actions.list_by_task(task_id)
            # 防止过期的排队请求绕过核实，特别是无法确认效果的外部动作。
            if any(action.status == ActionState.RUNNING for action in actions):
                return None
            now = self.clock.now()
            task = transition_task(task, TaskState.RUNNING, now)
            work.tasks.update(task)
            remaining = deque(action for action in actions if action.status != ActionState.SUCCEEDED)

            attempt = None
            if not actions:
                # 旧版仓储可能只保存了任务。缺少步骤时不能假定任务已完成。
                work.tasks.update(transition_task(
                    task, TaskState.FAILED, now, error_code="MISSING_ACTIONS",
                ))
            elif not remaining:
                work.tasks.update(transition_task(task, TaskState.SUCCEEDED, now))
            else:
                attempt = self._start_next(work, task, remaining)
            work.commit()
            return attempt

    def _start_next(
        self, work: UnitOfWork, task: AgentTask, remaining: deque[AgentAction],
    ) -> Attempt | None:
        pending = remaining.popleft()
        now = self.clock.now()
        if pending.status not in (ActionState.CREATED, ActionState.RETRY_PENDING):
            work.tasks.update(transition_task(task, TaskState.RECOVERING, now))
            return None

        running = transition_action(pending, ActionState.RUNNING, now)
        work.actions.update(running)
        return Attempt(task, running, ExecutionContext(task.task_id, running.action_id), remaining)

    def finish(self, attempt: Attempt, result: ActionResult) -> Attempt | None:
        """先提交本次结果，再单独保存下一步的执行意图。"""
        now = self.clock.now()
        action, task = attempt.resolve(result, now)
        continuation = None
        with self.work() as work:
            # 结果未知时动作仍为 RUNNING，只保存任务的恢复状态。
            if action.status != ActionState.RUNNING:
                work.actions.update(action)
            # 不能让重启扫描看到已成功的末步却找不到仍需执行的后续动作。
            if result.next_action is not None and task.status != TaskState.CANCELLED:
                continuation = self.add_step(work, task.task_id, action.sequence + 1, result.next_action, now)
            if task.status != TaskState.RUNNING:
                work.tasks.update(task)
            work.commit()

        if task.status != TaskState.RUNNING:
            return None
        if continuation is not None:
            attempt.remaining.append(continuation)
        if action.status == ActionState.RETRY_PENDING:
            attempt.remaining.appendleft(action)
        with self.work() as work:
            following = self._start_next(work, task, attempt.remaining)
            work.commit()
            return following
