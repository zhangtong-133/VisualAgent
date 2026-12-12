"""协调任务、动作和事件的事务边界。执行器调用始终位于两个事务之间。"""

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from visual_agent.domain.models import ActionState, AgentAction, AgentTask, TaskState
from visual_agent.domain.transitions import (
    InvalidTransition, mark_uncertain, transition_action, transition_task,
)
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome
from visual_agent.ports.unit_of_work import Clock, IDGenerator, UnitOfWork


@dataclass(frozen=True, slots=True)
class Attempt:
    """单次执行及本次调度尚未开始的步骤。只有工作线程会消费队列。"""

    task: AgentTask
    action: AgentAction
    context: ExecutionContext
    remaining: deque[AgentAction]

    def _action_state(self, result: ActionResult, cancelled: bool) -> ActionState:
        if result.outcome == Outcome.SUCCEEDED:
            return ActionState.SUCCEEDED
        if result.outcome == Outcome.CANCELLED:
            return ActionState.CANCELLED
        if result.outcome == Outcome.FAILED:
            return self.context.retry_policy.after_failure(
                self.action, retryable=result.retryable and not cancelled,
            )
        # 无法确认的动作保留执行意图，等待恢复流程核实。
        return ActionState.RUNNING

    def resolve(self, result: ActionResult, now: datetime) -> tuple[AgentAction, AgentTask]:
        """先确认外部动作的结果，再决定任务是否继续。未知结果优先于控制请求。"""
        cancelled = self.context.cancellation_signal.is_set()
        target = self._action_state(result, cancelled)
        if target == ActionState.RUNNING:
            recovering = mark_uncertain(
                self.task, self.action, now,
                error_code=result.error_code, error_message=result.error_message,
            )
            return self.action, recovering
        action = transition_action(
            self.action, target, now, output=result.output,
            error_code=result.error_code, error_message=result.error_message,
        )
        # 取消不能抹去已确认的动作效果。最后一步已完成时，暂停也不能阻止任务结束。
        if cancelled or target == ActionState.CANCELLED:
            task = transition_task(self.task, TaskState.CANCELLED, now)
        elif target == ActionState.FAILED:
            task = transition_task(
                self.task, TaskState.FAILED, now,
                error_code=result.error_code, error_message=result.error_message,
            )
        elif target == ActionState.SUCCEEDED and not self.remaining:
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

    def queued_ids(self) -> list[UUID]:
        with self.work() as work:
            return [
                task.task_id for task in work.tasks.list_recoverable()
                if task.status == TaskState.QUEUED
            ]

    def status(self, task_id: UUID) -> TaskState:
        with self.work() as work:
            return require_task(work, task_id).status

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
                action = AgentAction(
                    task_id=task.task_id,
                    action_id=self.ids.new_id(),
                    action_type=step.action_type,
                    input=step.input,
                    sequence=sequence,
                    max_attempts=step.max_attempts,
                    created_at=now,
                )
                work.actions.create(action)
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
            if task.status not in (TaskState.QUEUED, TaskState.PAUSED):
                return None

            now = self.clock.now()
            task = transition_task(task, TaskState.RUNNING, now)
            work.tasks.update(task)
            actions = work.actions.list_by_task(task_id)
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
        action, task = attempt.resolve(result, self.clock.now())
        with self.work() as work:
            # 结果未知时动作仍为 RUNNING，只保存任务的恢复状态。
            if action.status != ActionState.RUNNING:
                work.actions.update(action)
            if task.status != TaskState.RUNNING:
                work.tasks.update(task)
            work.commit()

        if task.status != TaskState.RUNNING:
            return None
        if action.status == ActionState.RETRY_PENDING:
            attempt.remaining.appendleft(action)
        with self.work() as work:
            following = self._start_next(work, task, attempt.remaining)
            work.commit()
            return following
