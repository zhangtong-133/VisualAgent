"""单工作线程串行调度。条件锁保护排队、动作交接和控制信号的顺序。"""

from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, ExitStack
from copy import deepcopy
from logging import ERROR, Logger
from math import isfinite
from threading import Condition, Thread, current_thread
from time import perf_counter
from uuid import UUID

from visual_agent.domain.models import AgentTask, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.ports.executors import (
    ActionExecutor, ActionResult, ActionSpec, Outcome, checked_result,
)
from visual_agent.ports.logging import emit_log

from .recovery import Recovery, RecoveryScope
from .task_manager import Attempt, TaskManager

type SessionFactory = Callable[[], AbstractContextManager[None]]


class Scheduler:
    def __init__(
        self, manager: TaskManager, executor: ActionExecutor, control_timeout: float,
        *, recovery: Recovery, claim_session: SessionFactory, logger: Logger | None = None,
    ):
        if not isfinite(control_timeout) or control_timeout <= 0:
            raise ValueError("control_timeout must be finite and positive")
        self.manager = manager
        self.recovery = recovery
        self.executor = executor
        self.timeout = control_timeout
        self.logger = logger
        self._claim_session = claim_session
        self._session = ExitStack()
        self._changed = Condition()
        self._queue: deque[UUID] = deque()
        self._active: Attempt | None = None
        self._worker: Thread | None = None
        self._stopping = False
        self._failure: Exception | None = None

    def start(self, scope: RecoveryScope | None = None) -> None:
        with self._changed:
            if self._worker is not None:
                self._check_running()
                return
            # 扫描会把 RUNNING 判为中断，必须先取得独占权。启动失败时自动释放。
            with ExitStack() as startup:
                startup.enter_context(self._claim_session())
                self._queue = deque(self.recovery.scan(scope))
                self._stopping = False
                self._failure = None
                worker = Thread(target=self._run, name="visual-agent-scheduler")
                worker.start()
                self._worker = worker
                self._session = startup.pop_all()
            emit_log(self.logger, "RuntimeStarted")

    def _raise_if_failed(self) -> None:
        if self._failure is not None:
            raise RuntimeError("Scheduler failed") from self._failure

    def _check_running(self) -> None:
        self._raise_if_failed()
        if self._worker is None or self._stopping:
            raise RuntimeError("Runtime is not accepting work")
        if current_thread() is self._worker:
            raise RuntimeError("An executor cannot control its own scheduler")

    def submit(self, task: AgentTask, steps: Sequence[ActionSpec] | None) -> UUID:
        with self._changed:
            self._check_running()
            task_id, created = self.manager.submit(task, steps)
            if created:
                self._queue.append(task_id)
                self._changed.notify_all()
            return task_id

    def resume(self, task_id: UUID) -> None:
        with self._changed:
            self._check_running()
            if self.manager.status(task_id) != TaskState.PAUSED:
                raise InvalidTransition("Only a paused task can resume")
            if task_id not in self._queue:
                self._queue.append(task_id)
                self._changed.notify_all()

    def pause(self, task_id: UUID) -> None:
        with self._changed:
            self._check_running()
            active = self._active
            if active is not None and active.task.task_id == task_id:
                active.context.pause_signal.set()
                self._wait_for_stop(active)
                return
            if self.manager.status(task_id) != TaskState.PAUSED:
                raise InvalidTransition("Only an active task can pause")
            # 尚未派发的恢复请求可以撤回，任务仍保持暂停。
            self._remove_pending(task_id)

    def cancel(self, task_id: UUID) -> None:
        with self._changed:
            # 离线取消排队任务时不先启动工作线程，避免目标动作抢先执行。
            if self._worker is None and not self._stopping:
                with self._claim_session():
                    self.manager.cancel_pending(task_id)
                return
            self._check_running()
            active = self._active
            if active is not None and active.task.task_id == task_id:
                active.context.cancellation_signal.set()
                self._wait_for_stop(active)
                return
            self.manager.cancel_pending(task_id)
            self._remove_pending(task_id)

    def _remove_pending(self, task_id: UUID) -> None:
        if task_id in self._queue:
            self._queue.remove(task_id)
            self._changed.notify_all()

    def _wait_for_stop(self, active: Attempt) -> None:
        # wait_for 会释放条件锁，让工作线程先提交最终快照再唤醒调用方。
        if not self._changed.wait_for(lambda: self._active is not active, self.timeout):
            raise TimeoutError("Executor has not confirmed the stop")
        self._raise_if_failed()
        if self.manager.status(active.task.task_id) == TaskState.RECOVERING:
            raise InvalidTransition("Action outcome requires verification")

    def wait_for_dispatch(self) -> None:
        """交互提交后等待首次派发，避免紧随其后的控制命令抢在执行意图提交之前。"""
        with self._changed:
            self._check_running()
            if not self._changed.wait_for(
                lambda: self._active is not None or not self._queue, self.timeout,
            ):
                raise TimeoutError("等待动作派发超时")
            self._raise_if_failed()

    def wait_until_idle(self, timeout: float | None) -> None:
        with self._changed:
            self._check_running()
            if not self._changed.wait_for(
                lambda: self._active is None and not self._queue, timeout,
            ):
                raise TimeoutError("Runtime is still busy")
            self._raise_if_failed()

    def shutdown(self, *, wait_for_boundary: bool = False) -> None:
        with self._changed:
            worker = self._worker
            if worker is None:
                return
            if worker is current_thread():
                raise RuntimeError("An executor cannot shut down its own scheduler")
            self._stopping = True
            self._queue.clear()
            if self._active is not None:
                self._active.context.pause_signal.set()
            self._changed.notify_all()
        # 关闭超时仍保留调度权，直到工作线程真正退出并由调用方再次确认关闭。
        worker.join(None if wait_for_boundary else self.timeout)
        if worker.is_alive():
            raise TimeoutError("Executor has not confirmed shutdown")
        with self._changed:
            if self._worker is worker:
                self._worker = None
                self._session.close()
                emit_log(self.logger, "RuntimeStopped")
            self._raise_if_failed()

    def _execute(self, attempt: Attempt) -> ActionResult:
        if self.logger is None:
            return self._call_executor(attempt)
        started = perf_counter()
        result = self._call_executor(attempt)
        action = attempt.action
        emit_log(
            self.logger, "ActionExecuted",
            task_id=action.task_id, action_id=action.action_id, attempt=action.attempt,
            duration_ms=round((perf_counter() - started) * 1000, 3),
            outcome=result.outcome, error_code=result.error_code, error_message=result.error_message,
        )
        return result

    def _call_executor(self, attempt: Attempt) -> ActionResult:
        try:
            if not self.executor.supports(attempt.action.action_type):
                return ActionResult(Outcome.FAILED, error_code="UNSUPPORTED_ACTION")
            # 隔离可变的 JSON 输入，避免执行器修改用于核对版本的动作快照。
            result = self.executor.execute(deepcopy(attempt.action), attempt.context)
        except Exception as error:
            # 异常可能发生在外部动作已经生效之后，不能自动当成可重试的失败。
            return ActionResult.from_exception("EXECUTOR_ERROR", error)

        return checked_result(result, last=not attempt.remaining)

    def _run(self) -> None:
        task_id = None
        try:
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: self._stopping or self._queue)
                    if self._stopping:
                        return
                    task_id = self._queue.popleft()
                    self._active = self.manager.begin(task_id)
                    self._changed.notify_all()
                while self._active is not None:
                    # 执行器运行期间既不持有条件锁，也不占用数据库事务。
                    result = self._execute(self._active)
                    with self._changed:
                        self._active = self.manager.finish(self._active, result)
                        self._changed.notify_all()
        except Exception as error:
            # 持久化失败时停止派发，保留最后一次成功提交的执行意图供恢复判断。
            with self._changed:
                action_id = self._active.action.action_id if self._active else None
                self._failure = error
                self._active = None
                self._queue.clear()
                self._changed.notify_all()
            emit_log(
                self.logger, "SchedulerFailed", level=ERROR,
                task_id=task_id, action_id=action_id, error_message=str(error),
            )
