"""应用侧的任务装配。执行和重启核实按持久化的动作类型找到同一实现。"""

from collections.abc import Callable
from dataclasses import dataclass

from visual_agent.adapters.grid import GRID_STEP
from visual_agent.adapters.mock_executor import MockActionExecutor, demo_steps
from visual_agent.adapters.navigation import ControlledExecutor, navigation_step
from visual_agent.capabilities.perception import VISION_INSTALL_HINT, vision_available
from visual_agent.domain.models import AgentAction, JsonObject
from visual_agent.ports.executors import (
    ActionExecutor, ActionResult, ActionSpec, ActionVerifier, ExecutionContext, Outcome,
    json_object_snapshot,
)


@dataclass(frozen=True, slots=True)
class TaskPlan:
    goal: JsonObject
    steps: tuple[ActionSpec, ...]


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    name: str
    actions: frozenset[str]
    prepare: Callable[[JsonObject, int], TaskPlan]
    executor: ActionExecutor
    verifier: ActionVerifier | None = None
    unavailable_reason: Callable[[], str | None] = lambda: None

    def __post_init__(self) -> None:
        # 调用方若传入可变集合，注册后再修改不应使恢复范围与执行路由分离。
        object.__setattr__(self, "actions", frozenset(self.actions))

    def dependency_error(self) -> str | None:
        # 可选模块或本机动态库加载失败只影响当前任务，避免阻塞其他任务恢复。
        try:
            return self.unavailable_reason()
        except (ImportError, OSError) as error:
            return f"{self.name} 依赖不可用，{error}"

    def require_available(self) -> None:
        if reason := self.dependency_error():
            raise RuntimeError(reason)

    def supported_actions(self, executor: ActionExecutor) -> frozenset[str]:
        # 兼容直接装配单个执行器的旧调用方，它可能只实现了内置动作的一部分。
        return frozenset(action for action in self.actions if executor.supports(action))


class TaskRegistry:
    def __init__(self, *definitions: TaskDefinition):
        if not definitions:
            raise ValueError("至少需要注册一种任务")
        self._tasks: dict[str, TaskDefinition] = {}
        self._actions: dict[str, TaskDefinition] = {}
        for task in definitions:
            if not task.name.strip() or task.name in self._tasks or not task.actions:
                raise ValueError(f"任务类型为空、重复或缺少动作定义 {task.name}")
            self._tasks[task.name] = task
            # AgentAction 只携带动作类型。禁止重名，避免重启后误用其他任务的执行器。
            for action in task.actions:
                if not action.strip() or action in self._actions or not task.executor.supports(action):
                    raise ValueError(f"动作类型为空、重复或执行器不支持 {action}")
                self._actions[action] = task

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._tasks)

    def definition(self, name: str) -> TaskDefinition:
        if name not in self._tasks:
            raise ValueError(f"不支持的任务类型 {name}")
        return self._tasks[name]

    def prepare(self, name: str, goal: JsonObject, delay_ms: int) -> TaskPlan:
        task = self.definition(name)
        plan = task.prepare(goal, delay_ms)
        if not isinstance(plan, TaskPlan) or not plan.steps:
            raise ValueError(f"任务 {name} 必须返回包含步骤的 TaskPlan")
        # 构造函数可生成新目标或复用输入缓冲区，启动扫描前固定真正要写入的计划。
        steps = tuple(plan.steps)
        if not steps or any(
            not isinstance(step, ActionSpec) or step.action_type not in task.actions for step in steps
        ):
            raise ValueError(f"任务 {name} 缺少步骤或包含未声明的动作")
        snapshot = TaskPlan(
            json_object_snapshot(plan.goal), tuple(step.validated_snapshot() for step in steps),
        )
        task.require_available()
        return snapshot

    def recovery_scope(self, executor: ActionExecutor | None = None) -> dict[str, frozenset[str]]:
        # 加载可选依赖必须在进入扫描事务前完成，缺少依赖的任务留给兼容环境。
        scope = {}
        for name, task in self._tasks.items():
            actions = task.supported_actions(executor) if executor is not None else task.actions
            if actions and not task.dependency_error():
                scope[name] = actions
        return scope

    def supports(self, action_type: str) -> bool:
        return action_type in self._actions

    def execute(self, action: AgentAction, context: ExecutionContext) -> ActionResult:
        task = self._actions[action.action_type]
        return self._check_next(task, task.executor.execute(action, context))

    def verify(self, action: AgentAction, context: ExecutionContext) -> ActionResult:
        task = self._actions[action.action_type]
        if task.verifier is None:
            return ActionResult(Outcome.UNKNOWN, error_code="NO_VERIFIER")
        return self._check_next(task, task.verifier(action, context))

    @staticmethod
    def _check_next(task: TaskDefinition, result: ActionResult) -> ActionResult:
        # 动态追加也必须留在原任务的动作集合内，越界时保留现场供核实。
        if result.next_action is not None and result.next_action.action_type not in task.actions:
            return ActionResult(Outcome.UNKNOWN, error_code="INVALID_CONTINUATION")
        return result


def _navigation(goal: JsonObject, delay_ms: int) -> TaskPlan:
    step = navigation_step(goal, delay_ms)
    normalized = {key: value for key, value in step.input.items() if key != "delay_ms"}
    return TaskPlan(normalized, (step,))


def builtin_tasks(*additional: TaskDefinition) -> TaskRegistry:
    """额外任务追加到内置任务之后，保持 CLI 默认类型为 demo。"""
    navigation = ControlledExecutor()
    return TaskRegistry(
        TaskDefinition(
            "demo", MockActionExecutor.action_types,
            lambda goal, delay: TaskPlan(goal, demo_steps(delay)), MockActionExecutor(),
        ),
        TaskDefinition(
            "navigate", frozenset({GRID_STEP}), _navigation, navigation, navigation.verify,
            unavailable_reason=lambda: None if vision_available() else VISION_INSTALL_HINT,
        ),
        *additional,
    )
