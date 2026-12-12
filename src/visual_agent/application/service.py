"""应用服务将命令请求转换为任务和控制操作，所有业务状态由 Runtime 维护。"""

import json
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID, uuid4

from visual_agent.adapters.mock_executor import demo_steps
from visual_agent.adapters.navigation import navigation_step
from visual_agent.capabilities.perception import VISION_INSTALL_HINT, vision_available
from visual_agent.domain.models import AgentEvent, AgentTask, JsonValue, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.runtime.runtime import AgentRuntime


class AgentService:
    def __init__(self, runtime: AgentRuntime, *, interactive: bool = False):
        self.runtime = runtime
        self.interactive = interactive
        self.last_id: UUID | None = None

    def create(
        self, goal: JsonValue, request_id: str | None, delay_ms: int, *, task_type: str = "demo",
    ) -> dict:
        if not isinstance(goal, dict):
            raise ValueError("目标必须是 JSON 对象")
        try:
            # Python 默认接受 NaN、无穷大及不完整的代理字符，启动前统一拒绝。
            json.dumps(goal, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise ValueError("目标必须是有效的 UTF-8 JSON") from error
        if task_type == "demo":
            steps = demo_steps(delay_ms)
        elif task_type == "navigate":
            step = navigation_step(goal, delay_ms)
            if not vision_available():
                raise RuntimeError(VISION_INSTALL_HINT)
            steps = (step,)
            goal = {key: value for key, value in step.input.items() if key != "delay_ms"}
        else:
            raise ValueError("不支持的任务类型")
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id=str(uuid4()) if request_id is None else request_id,
            task_type=task_type, goal=goal, created_at=now, updated_at=now,
        )
        # 所有参数校验通过后才启动扫描，错误命令不应触发历史任务恢复。
        if not self.interactive:
            self.runtime.start()
        self.last_id = self.runtime.submit(task, steps)
        return self._after_dispatch(self.last_id)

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
        if operation == "resume":
            task = self._require_task(task_id)
            if task.status != TaskState.PAUSED:
                raise InvalidTransition("只能恢复已暂停的任务")
            # 先检查运行条件，避免恢复失败后把暂停任务变成待核实并消耗尝试次数。
            if task.task_type == "navigate" and not vision_available():
                raise RuntimeError(VISION_INSTALL_HINT)
            if not self.interactive:
                self.runtime.start()
            self.runtime.resume(task_id)
            return self._after_dispatch(task_id)
        if operation == "pause":
            if self.interactive:
                self.runtime.pause(task_id)
            elif self._require_task(task_id).status != TaskState.PAUSED:
                raise InvalidTransition("请在运行任务的交互会话中暂停任务")
        elif operation == "cancel":
            self.runtime.cancel(task_id)
        else:
            raise ValueError("未知控制操作")
        return self.describe(task_id)

    def runtime_status(self, running: bool) -> dict:
        counts = Counter(task.status for task in self.runtime.list_tasks())
        return {"status": "RUNNING" if running else "STOPPED", "tasks": dict(counts)}
