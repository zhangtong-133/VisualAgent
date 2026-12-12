"""协调任务、动作和事件的事务边界。执行器调用始终位于两个事务之间。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from visual_agent.domain.models import ActionState, AgentAction, AgentTask, TaskState
from visual_agent.domain.transitions import (
    InvalidTransition, mark_uncertain, transition_action, transition_task,
)
from visual_agent.ports.executors import ActionResult, ActionSpec, ExecutionContext, Outcome
from visual_agent.ports.unit_of_work import Clock, IDGenerator, UnitOfWork


@dataclass(frozen=True, slots=True)
class Attempt:
    task: AgentTask
    action: AgentAction
    context: ExecutionContext
    last_step: bool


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
                work.actions.create(AgentAction(
                    task_id=task.task_id, action_id=self.ids.new_id(),
                    action_type=step.action_type, input=step.input, sequence=sequence,
                    max_attempts=step.max_attempts, created_at=now,
                ))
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
        """启动或恢复时只选择首个未完成步骤，绝不重放结果未明的动作。"""
        with self.work() as work:
            task = require_task(work, task_id)
            now = self.clock.now()
            if task.status in (TaskState.QUEUED, TaskState.PAUSED):
                task = transition_task(task, TaskState.RUNNING, now)
                work.tasks.update(task)
            if task.status != TaskState.RUNNING:
                return None

            actions = work.actions.list_by_task(task_id)
            pending = next((a for a in actions if a.status != ActionState.SUCCEEDED), None)
            if pending is None:
                # 旧版仓储可能只保存了任务。缺少步骤时不能假定任务已完成。
                if actions:
                    work.tasks.update(transition_task(task, TaskState.SUCCEEDED, now))
                else:
                    work.tasks.update(transition_task(
                        task, TaskState.FAILED, now, error_code="MISSING_ACTIONS",
                    ))
                work.commit()
                return None
            if pending.status not in (ActionState.CREATED, ActionState.RETRY_PENDING):
                work.tasks.update(transition_task(task, TaskState.RECOVERING, now))
                work.commit()
                return None

            running = transition_action(pending, ActionState.RUNNING, now)
            work.actions.update(running)
            work.commit()
            context = ExecutionContext(task_id, running.action_id)
            return Attempt(task, running, context, pending == actions[-1])

    def finish(self, attempt: Attempt, result: ActionResult) -> bool:
        """原子保存动作和任务的结果。只有仍可继续执行时才返回 True。"""
        task, action, context = attempt.task, attempt.action, attempt.context
        now = self.clock.now()
        with self.work() as work:
            if result.outcome == Outcome.UNKNOWN:
                # 即使同时收到取消请求，也要先核实外部效果。
                work.tasks.update(mark_uncertain(
                    task, action, now,
                    error_code=result.error_code, error_message=result.error_message,
                ))
                work.commit()
                return False

            cancelled = context.cancellation_signal.is_set()
            if result.outcome == Outcome.FAILED:
                target = context.retry_policy.after_failure(
                    action, retryable=result.retryable and not cancelled,
                )
            elif result.outcome == Outcome.CANCELLED:
                target = ActionState.CANCELLED
            else:
                target = ActionState.SUCCEEDED

            work.actions.update(transition_action(
                action, target, now, output=result.output,
                error_code=result.error_code, error_message=result.error_message,
            ))
            if cancelled or target == ActionState.CANCELLED:
                state = TaskState.CANCELLED
            elif target == ActionState.FAILED:
                state = TaskState.FAILED
            elif target == ActionState.SUCCEEDED and attempt.last_step:
                state = TaskState.SUCCEEDED
            elif context.pause_signal.is_set():
                state = TaskState.PAUSED
            else:
                state = TaskState.RUNNING

            if state != TaskState.RUNNING:
                work.tasks.update(transition_task(
                    task, state, now,
                    error_code=result.error_code if state == TaskState.FAILED else None,
                    error_message=result.error_message if state == TaskState.FAILED else None,
                ))
            work.commit()
            return state == TaskState.RUNNING
