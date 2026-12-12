"""应用服务将命令请求转换为任务和控制操作，所有业务状态由 Runtime 维护。"""

import json
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID, uuid4

from visual_agent.domain.models import AgentEvent, AgentTask, JsonValue, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.runtime.runtime import AgentRuntime

from .tasks import TaskRegistry, builtin_tasks


def _check_request_type(existing: AgentTask | None, task_type: str) -> None:
    if existing is not None and existing.task_type != task_type:
        raise InvalidTransition("请求 ID 已被其他任务类型使用")


class AgentService:
    def __init__(
        self, runtime: AgentRuntime, *, interactive: bool = False, registry: TaskRegistry | None = None,
    ):
        self.runtime = runtime
        self.registry = registry if registry is not None else builtin_tasks()
        self.interactive = interactive
        self.last_id: UUID | None = None

    def start(self) -> None:
        self.runtime.start(recovery_scope=self.registry.recovery_scope())

    def create(
        self, goal: JsonValue, request_id: str | None, delay_ms: int, *, task_type: str | None = None,
    ) -> dict:
        if not isinstance(goal, dict):
            raise ValueError("目标必须是 JSON 对象")
        try:
            # Python 默认接受 NaN、无穷大及不完整的代理字符，启动前统一拒绝。
            json.dumps(goal, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise ValueError("目标必须是有效的 UTF-8 JSON") from error
        if task_type is None:
            task_type = self.registry.names[0]
        plan = self.registry.prepare(task_type, goal, delay_ms)
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id=str(uuid4()) if request_id is None else request_id,
            task_type=task_type, goal=plan.goal, created_at=now, updated_at=now,
        )
        # 启动前先排除已有冲突，防止错误命令触发历史任务恢复。
        if not self.interactive:
            if request_id is not None:
                _check_request_type(self.runtime.get_task_by_request_id(request_id), task_type)
            self.start()
        task_id = self.runtime.submit(task, plan.steps)
        # 预查与提交之间可能有并发写入，以事务返回的 ID 为准，冲突时保留原 last。
        if task_id != task.task_id:
            _check_request_type(self._require_task(task_id), task_type)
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

    def control(self, operation: str, task_id: UUID) -> dict:
        task, actions = self.runtime.task_snapshot(task_id)
        if task.task_type not in self.registry.names:
            raise InvalidTransition("当前应用未注册该任务类型")
        definition = self.registry.definition(task.task_type)
        if any(action.action_type not in definition.actions for action in actions):
            raise InvalidTransition("当前应用不支持该任务的动作")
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
