"""启动时核实未完成任务。只有调度器可以发起新的动作尝试。"""

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from uuid import UUID

from visual_agent.domain.models import (
    ActionState, AgentAction, AgentEvent, AgentTask, JsonObject, TaskState,
)
from visual_agent.domain.transitions import transition_task
from visual_agent.ports.executors import (
    ActionResult, ActionVerifier, ExecutionContext, Outcome, checked_result,
)
from visual_agent.ports.unit_of_work import UnitOfWork

from .task_manager import TaskManager, resolve_action

type RecoveryScope = Mapping[str, frozenset[str]]


class Recovery:
    def __init__(self, manager: TaskManager, verifier: ActionVerifier | None):
        self.manager = manager
        self.verifier = verifier

    def scan(self, scope: RecoveryScope | None = None) -> list[UUID]:
        """先持久化中断事实，再核实外部效果。扫描中途退出也不会重放未知动作。"""
        candidates = []
        with self.manager.work() as work:
            for task in work.tasks.list_recoverable():
                if task.status == TaskState.PAUSED:
                    continue
                # 在写入中断事件之前判断整份计划，避免接手其他应用的任务或旧版动作。
                # 直接使用 Runtime 时可省略范围，沿用原有的整库恢复约定。
                if scope is not None:
                    allowed = scope.get(task.task_type)
                    if allowed is None:
                        continue
                    actions = work.actions.list_by_task(task.task_id)
                    if any(action.action_type not in allowed for action in actions):
                        continue
                if task.status == TaskState.RUNNING:
                    task = transition_task(
                        task, TaskState.RECOVERING, self.manager.clock.now(),
                        error_code="INTERRUPTED",
                    )
                    work.tasks.update(task)
                if task.status in (TaskState.QUEUED, TaskState.RECOVERING):
                    candidates.append(task)
            work.commit()

        ready = []
        for task in candidates:
            if task.status == TaskState.QUEUED or self._recover(task):
                ready.append(task.task_id)
        return ready

    def _verify(self, action: AgentAction, context: ExecutionContext, *, last: bool) -> ActionResult:
        if self.verifier is None:
            return ActionResult(Outcome.UNKNOWN, error_code="NO_VERIFIER")
        try:
            # 回调在事务外读取外部回执。隔离可变输入，保留原始快照供写回前比对。
            return checked_result(self.verifier(deepcopy(action), context), last=last)
        except Exception as error:
            return ActionResult.from_exception("VERIFIER_ERROR", error)

    def _recover(self, task: AgentTask) -> bool:
        """返回是否可以继续调度。只有存在进行中的动作时才需要外部回执。"""
        with self.manager.work() as work:
            if work.tasks.get(task.task_id) != task:
                return False
            actions = work.actions.list_by_task(task.task_id)
            current = next((a for a in actions if a.status != ActionState.SUCCEEDED), None)
            now = self.manager.clock.now()
            if not self._valid_checkpoint(actions, current):
                self._record(work, task, current, now, "WAIT", error_code="INVALID_CHECKPOINT")
                work.commit()
                return False
            if current is None:
                self._record(work, task, None, now, "COMPLETE")
                self._complete(work, task, now)
                work.commit()
                return False
            if current.status != ActionState.RUNNING:
                # 上次退出发生在提交结果和启动下一步之间，无需查询外部系统。
                self._record(work, task, current, now, "CONTINUE")
                work.commit()
                return True

        context = ExecutionContext(task.task_id, current.action_id)
        last = current == actions[-1]
        result = self._verify(current, context, last=last)
        with self.manager.work() as work:
            # 核实可能耗时。取消、版本或尝试次数变化后，旧回执不能覆盖新状态。
            if work.tasks.get(task.task_id) != task or work.actions.list_by_task(task.task_id) != actions:
                return False
            now = self.manager.clock.now()
            action = resolve_action(current, result, now, retry_policy=context.retry_policy)
            ready = self._apply(work, task, action, result, now, last=last and result.next_action is None)
            work.commit()
            return ready

    @staticmethod
    def _valid_checkpoint(actions: list[AgentAction], current: AgentAction | None) -> bool:
        if current is None:
            return bool(actions)
        if current.status not in (ActionState.CREATED, ActionState.RUNNING, ActionState.RETRY_PENDING):
            return False
        # 串行计划中第一个未成功步骤之后的动作必须全都未启动。
        return all(a.status == ActionState.CREATED for a in actions if a.sequence > current.sequence)

    def _apply(
        self, work: UnitOfWork, task: AgentTask, action: AgentAction,
        result: ActionResult, now: datetime, *, last: bool,
    ) -> bool:
        """核实决定和对应的快照共用事务。只有继续或重试才会进入调度队列。"""
        decision = {
            ActionState.RUNNING: "WAIT",
            ActionState.SUCCEEDED: "COMPLETE" if last else "CONTINUE",
            ActionState.RETRY_PENDING: "RETRY",
            ActionState.FAILED: "FAIL",
            ActionState.CANCELLED: "CANCEL",
        }[action.status]
        self._record(
            work, task, action, now, decision, outcome=result.outcome,
            source="verifier" if self.verifier is not None else "unverified",
            error_code=result.error_code, error_message=result.error_message,
        )
        if action.status == ActionState.RUNNING:
            return False
        work.actions.update(action)
        if result.next_action is not None:
            self.manager.add_step(work, task.task_id, action.sequence + 1, result.next_action, now)
        if action.status == ActionState.FAILED:
            work.tasks.update(transition_task(
                task, TaskState.FAILED, now,
                error_code=action.error_code, error_message=action.error_message,
            ))
        elif action.status == ActionState.CANCELLED:
            work.tasks.update(transition_task(task, TaskState.CANCELLED, now))
        elif action.status == ActionState.SUCCEEDED and last:
            self._complete(work, task, now)
        else:
            return True
        return False

    @staticmethod
    def _complete(work: UnitOfWork, task: AgentTask, now: datetime) -> None:
        # 状态机要求从恢复态先回到运行态，最后一步已确认时无需再次派发。
        resumed = transition_task(task, TaskState.RUNNING, now)
        work.tasks.update(resumed)
        work.tasks.update(transition_task(resumed, TaskState.SUCCEEDED, now))

    def _record(
        self, work: UnitOfWork, task: AgentTask, action: AgentAction | None, now: datetime,
        decision: str, *, source: str = "checkpoint", **details: str | None,
    ) -> None:
        payload: JsonObject = {"decision": decision, "source": source}
        payload.update({key: value for key, value in details.items() if value is not None})
        if action is not None:
            payload["attempt"] = action.attempt
        work.events.append(AgentEvent(
            event_id=self.manager.ids.new_id(), task_id=task.task_id,
            action_id=action.action_id if action else None,
            event_type="RecoveryChecked", payload=payload, created_at=now,
        ))
