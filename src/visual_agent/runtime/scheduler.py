"""单工作线程串行调度。条件锁保护排队、动作交接和控制信号的顺序。"""

from collections import deque
from collections.abc import Sequence
from copy import deepcopy
from threading import Condition, Thread, current_thread
from uuid import UUID

from visual_agent.domain.models import AgentTask, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.ports.executors import ActionExecutor, ActionResult, ActionSpec, Outcome

from .task_manager import Attempt, TaskManager, require_task


class Scheduler:
    def __init__(self, manager: TaskManager, executor: ActionExecutor, control_timeout: float):
        if control_timeout <= 0:
            raise ValueError("control_timeout must be positive")
        self.manager = manager
        self.executor = executor
        self.timeout = control_timeout
        self._changed = Condition()
        self._queue: deque[UUID] = deque()
        self._active: Attempt | None = None
        self._worker: Thread | None = None
        self._stopping = False
        self._failure: Exception | None = None

    def start(self) -> None:
        with self._changed:
            if self._worker is not None:
                self._check_running()
                return
            with self.manager.work() as work:
                queued = [
                    task.task_id for task in work.tasks.list_recoverable()
                    if task.status == TaskState.QUEUED
                ]
            self._queue = deque(queued)
            self._stopping = False
            self._failure = None
            self._worker = Thread(target=self._run, name="visual-agent-scheduler")
            self._worker.start()

    def _check_running(self) -> None:
        if self._failure is not None:
            raise RuntimeError("Scheduler failed") from self._failure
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
            with self.manager.work() as work:
                if require_task(work, task_id).status != TaskState.PAUSED:
                    raise InvalidTransition("Only a paused task can resume")
            if task_id not in self._queue:
                self._queue.append(task_id)
                self._changed.notify_all()

    def pause(self, task_id: UUID) -> None:
        with self._changed:
            self._check_running()
            active = self._active
            if active is None or active.task.task_id != task_id:
                with self.manager.work() as work:
                    task = require_task(work, task_id)
                if task.status != TaskState.PAUSED:
                    raise InvalidTransition("Only an active task can pause")
                # 在调度器取出恢复请求之前，可以再次暂停并撤回该请求。
                if task_id in self._queue:
                    self._queue.remove(task_id)
                return
            active.context.pause_signal.set()
            self._wait_for_stop(active)

    def cancel(self, task_id: UUID) -> None:
        with self._changed:
            self._check_running()
            active = self._active
            if active is not None and active.task.task_id == task_id:
                active.context.cancellation_signal.set()
                self._wait_for_stop(active)
                return
            self.manager.cancel_pending(task_id)
            if task_id in self._queue:
                self._queue.remove(task_id)
            self._changed.notify_all()

    def _wait_for_stop(self, active: Attempt) -> None:
        # wait_for 会释放条件锁，让工作线程先提交最终快照再唤醒调用方。
        if not self._changed.wait_for(lambda: self._active is not active, self.timeout):
            raise TimeoutError("Executor has not confirmed the stop")
        if self._failure is not None:
            raise RuntimeError("Scheduler failed") from self._failure
        with self.manager.work() as work:
            if require_task(work, active.task.task_id).status == TaskState.RECOVERING:
                raise InvalidTransition("Action outcome requires verification")

    def wait_until_idle(self, timeout: float | None) -> None:
        with self._changed:
            self._check_running()
            if not self._changed.wait_for(
                lambda: self._active is None and not self._queue, timeout,
            ):
                raise TimeoutError("Runtime is still busy")
            if self._failure is not None:
                raise RuntimeError("Scheduler failed") from self._failure

    def shutdown(self) -> None:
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
        worker.join(self.timeout)
        if worker.is_alive():
            raise TimeoutError("Executor has not confirmed shutdown")
        with self._changed:
            if self._worker is worker:
                self._worker = None
            if self._failure is not None:
                raise RuntimeError("Scheduler failed") from self._failure

    def _execute(self, attempt: Attempt) -> ActionResult:
        try:
            if not self.executor.supports(attempt.action.action_type):
                return ActionResult(Outcome.FAILED, error_code="UNSUPPORTED_ACTION")
            # 隔离可变的 JSON 输入，避免执行器修改用于核对版本的动作快照。
            result = self.executor.execute(deepcopy(attempt.action), attempt.context)
            if not isinstance(result, ActionResult) or not isinstance(result.outcome, Outcome):
                raise TypeError("Executor returned an invalid result")
            return result
        except Exception as error:
            # 异常可能发生在外部动作已经生效之后，不能自动当成可重试的失败。
            return ActionResult(Outcome.UNKNOWN, error_code="EXECUTOR_ERROR", error_message=str(error))

    def _run(self) -> None:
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
                        more = self.manager.finish(self._active, result)
                        self._active = self.manager.begin(task_id) if more else None
                        self._changed.notify_all()
        except Exception as error:
            # 持久化失败时停止派发，保留最后一次成功提交的执行意图供恢复判断。
            with self._changed:
                self._failure = error
                self._active = None
                self._queue.clear()
                self._changed.notify_all()
