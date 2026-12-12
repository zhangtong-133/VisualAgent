"""面向应用层的同步任务接口。每次操作都通过工厂获取独立工作单元。"""

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from logging import Logger
from uuid import UUID

from visual_agent.domain.models import AgentAction, AgentEvent, AgentTask
from visual_agent.ports.executors import ActionExecutor, ActionSpec, ActionVerifier
from visual_agent.ports.unit_of_work import Clock, IDGenerator, UnitOfWork

from .recovery import Recovery, RecoveryScope
from .scheduler import Scheduler, SessionFactory
from .task_manager import TaskManager, require_task


class AgentRuntime:
    def __init__(
        self,
        work: Callable[[], UnitOfWork],
        executor: ActionExecutor,
        *,
        clock: Clock,
        ids: IDGenerator,
        control_timeout: float = 5.0,
        logger: Logger | None = None,
        verifier: ActionVerifier | None = None,
        claim_session: SessionFactory = nullcontext,
    ):
        self._work = work
        manager = TaskManager(work, clock, ids)
        self._scheduler = Scheduler(
            manager, executor, control_timeout, recovery=Recovery(manager, verifier),
            logger=logger, claim_session=claim_session,
        )

    @property
    def executor(self) -> ActionExecutor:
        return self._scheduler.executor

    @property
    def verifier(self) -> ActionVerifier | None:
        return self._scheduler.recovery.verifier

    def start(self, *, recovery_scope: RecoveryScope | None = None) -> None:
        """首次启动可限定接手的任务类型和动作类型，已启动的会话不重复扫描。"""
        self._scheduler.start(recovery_scope)

    def shutdown(self, *, wait_for_boundary: bool = False) -> None:
        self._scheduler.shutdown(wait_for_boundary=wait_for_boundary)

    def submit(self, task: AgentTask, steps: Sequence[ActionSpec] | None = None) -> UUID:
        return self._scheduler.submit(task, steps)

    def get_task(self, task_id: UUID) -> AgentTask | None:
        with self._work() as work:
            return work.tasks.get(task_id)

    def get_task_by_request_id(self, request_id: str) -> AgentTask | None:
        with self._work() as work:
            return work.tasks.get_by_request_id(request_id)

    def task_snapshot(self, task_id: UUID) -> tuple[AgentTask, list[AgentAction]]:
        """在同一事务读取任务和动作，避免查询跨越一次状态转换。"""
        with self._work() as work:
            return require_task(work, task_id), work.actions.list_by_task(task_id)

    def list_tasks(self) -> list[AgentTask]:
        with self._work() as work:
            return work.tasks.list_all()

    def list_actions(self, task_id: UUID) -> list[AgentAction]:
        with self._work() as work:
            return work.actions.list_by_task(task_id)

    def list_events(self, task_id: UUID) -> list[AgentEvent]:
        with self._work() as work:
            return work.events.list_by_task(task_id)

    def pause(self, task_id: UUID) -> None:
        self._scheduler.pause(task_id)

    def resume(self, task_id: UUID) -> None:
        self._scheduler.resume(task_id)

    def cancel(self, task_id: UUID) -> None:
        self._scheduler.cancel(task_id)

    def wait_for_dispatch(self) -> None:
        self._scheduler.wait_for_dispatch()

    def wait_until_idle(self, timeout: float | None = None) -> None:
        """等待队列清空且当前动作已持久化，暂停和待核实任务不占用队列。"""
        self._scheduler.wait_until_idle(timeout)
