"""应用服务将命令请求转换为任务和控制操作，所有业务状态由 Runtime 维护。"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID, uuid4

from visual_agent.domain.models import AgentAction, AgentEvent, AgentTask, JsonValue, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.ports.executors import ActionSpec, json_object_snapshot
from visual_agent.runtime.runtime import AgentRuntime

from .tasks import TaskDefinition, TaskRegistry, builtin_tasks


class AgentService:
    def __init__(
        self, runtime: AgentRuntime, *, interactive: bool = False, registry: TaskRegistry | None = None,
    ):
        # 以实际执行器为准，禁止用另一份同名注册表校验、执行或核实任务。
        executor = runtime.executor
        if registry is not None and registry is not executor:
            raise ValueError("应用和运行时必须使用同一份任务注册表")
        if isinstance(executor, TaskRegistry):
            if runtime.verifier is not None and runtime.verifier != executor.verify:
                raise ValueError("核实回调必须来自执行任务的注册表")
            self.registry = executor
        else:
            self.registry = builtin_tasks()
        self.runtime = runtime
        self.interactive = interactive
        self.last_id: UUID | None = None

    def start(self) -> None:
        self.runtime.start(recovery_scope=self.registry.recovery_scope(self.runtime.executor))

    def _check_request(self, existing: AgentTask, task_type: str) -> None:
        if existing.task_type != task_type:
            raise InvalidTransition("请求 ID 已被其他任务类型使用")
        # 同名任务可能保留着旧版动作。不能让重复提交把 last 指向无法接管的计划。
        actions = self.runtime.list_actions(existing.task_id)
        self._check_actions(task_type, actions)

    def create(
        self, goal: JsonValue, request_id: str | None, delay_ms: int, *, task_type: str | None = None,
    ) -> dict:
        if task_type is None:
            task_type = self.registry.names[0]
        plan = self.registry.prepare(task_type, json_object_snapshot(goal), delay_ms)
        self._check_actions(task_type, plan.steps)
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id=str(uuid4()) if request_id is None else request_id,
            task_type=task_type, goal=plan.goal, created_at=now, updated_at=now,
        )
        # 启动前先排除已有冲突，防止错误命令触发历史任务恢复。
        existing = None
        if not self.interactive and request_id is not None:
            existing = self.runtime.get_task_by_request_id(request_id)
            if existing is not None:
                self._check_request(existing, task_type)
        if not self.interactive:
            self.start()
        task_id = self.runtime.submit(task, plan.steps)
        # 预查与提交之间可能有并发写入，以事务返回的 ID 为准，冲突时保留原 last。
        if task_id != task.task_id and (existing is None or existing.task_id != task_id):
            self._check_request(self._require_task(task_id), task_type)
        self.last_id = task_id
        return self._after_dispatch(task_id)

    def _after_dispatch(self, task_id: UUID) -> dict:
        if self.interactive:
            self.runtime.wait_for_dispatch()
        else:
            self.runtime.wait_until_idle()
        return self.describe(task_id)

    def resolve_id(self, value: str) -> UUID:
        if value == "last" and self.interactive:
            if self.last_id is None:
                raise ValueError("本次会话尚未提交任务")
            return self.last_id
        try:
            return UUID(value)
        except ValueError as error:
            raise ValueError("任务 ID 必须是 UUID") from error

    def describe(self, task_id: UUID) -> dict:
        task, actions = self.runtime.task_snapshot(task_id)
        return {**asdict(task), "actions": actions}

    def _require_task(self, task_id: UUID) -> AgentTask:
        task = self.runtime.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        return task

    def events(self, task_id: UUID) -> list[AgentEvent]:
        self._require_task(task_id)
        return self.runtime.list_events(task_id)

    def _check_actions(
        self, task_type: str, actions: Iterable[AgentAction | ActionSpec],
    ) -> TaskDefinition:
        if task_type not in self.registry.names:
            raise InvalidTransition("当前应用未注册该任务类型")
        definition = self.registry.definition(task_type)
        supported = definition.supported_actions(self.runtime.executor)
        if any(action.action_type not in supported for action in actions):
            raise InvalidTransition("当前应用不支持该任务的动作")
        return definition

    def control(self, operation: str, task_id: UUID) -> dict:
        task, actions = self.runtime.task_snapshot(task_id)
        definition = self._check_actions(task.task_type, actions)
        if operation == "resume":
            if task.status != TaskState.PAUSED:
                raise InvalidTransition("只能恢复已暂停的任务")
            # 先检查运行条件，避免恢复失败后把暂停任务变成待核实并消耗尝试次数。
            definition.require_available()
            if not self.interactive:
                self.start()
            self.runtime.resume(task_id)
            return self._after_dispatch(task_id)
        if operation == "pause":
            if self.interactive:
                self.runtime.pause(task_id)
            elif task.status != TaskState.PAUSED:
                raise InvalidTransition("请在运行任务的交互会话中暂停任务")
        elif operation == "cancel":
            self.runtime.cancel(task_id)
        else:
            raise ValueError("未知控制操作")
        return self.describe(task_id)

    def runtime_status(self, running: bool) -> dict:
        counts = Counter(task.status for task in self.runtime.list_tasks())
        return {"status": "RUNNING" if running else "STOPPED", "tasks": dict(counts)}
