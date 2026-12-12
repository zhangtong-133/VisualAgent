"""面向应用层的同步任务接口。每次操作都通过工厂获取独立工作单元。"""

from collections.abc import Callable, Sequence
from logging import Logger
from uuid import UUID

from visual_agent.domain.models import AgentAction, AgentEvent, AgentTask
from visual_agent.ports.executors import ActionExecutor, ActionSpec, ActionVerifier
from visual_agent.ports.unit_of_work import Clock, IDGenerator, UnitOfWork

from .recovery import Recovery
from .scheduler import Scheduler
from .task_manager import TaskManager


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
    ):
        self._work = work
        manager = TaskManager(work, clock, ids)
        self._scheduler = Scheduler(
            manager, executor, control_timeout, recovery=Recovery(manager, verifier), logger=logger,
        )

    def start(self) -> None:
        self._scheduler.start()

    def shutdown(self) -> None:
        self._scheduler.shutdown()

    def submit(self, task: AgentTask, steps: Sequence[ActionSpec] | None = None) -> UUID:
        return self._scheduler.submit(task, steps)

    def get_task(self, task_id: UUID) -> AgentTask | None:
        with self._work() as work:
            return work.tasks.get(task_id)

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

    def wait_until_idle(self, timeout: float | None = None) -> None:
        """等待队列清空且当前动作已持久化，暂停和待核实任务不占用队列。"""
        self._scheduler.wait_until_idle(timeout)
