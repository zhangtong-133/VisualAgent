# Ports · 接口契约

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/ports/) · [开发与验收](../development.md)

模块之间使用 Python `Protocol` 定义同步接口。已实现[仓储协议](../../src/visual_agent/ports/repositories.py)、[事务、时钟与 ID 生成协议](../../src/visual_agent/ports/unit_of_work.py)和[执行器协议](../../src/visual_agent/ports/executors.py)。

## Repository

```python
class TaskRepository(Protocol):
    def create(self, task: AgentTask) -> AgentTask: ...
    def get(self, task_id: UUID) -> AgentTask | None: ...
    def get_by_request_id(self, request_id: str) -> AgentTask | None: ...
    def update(self, task: AgentTask) -> None: ...
    def list_all(self) -> list[AgentTask]: ...
    def list_recoverable(self) -> list[AgentTask]: ...

class ActionRepository(Protocol):
    def create(self, action: AgentAction) -> None: ...
    def get(self, action_id: UUID) -> AgentAction | None: ...
    def update(self, action: AgentAction) -> None: ...
    def list_by_task(self, task_id: UUID) -> list[AgentAction]: ...

class EventRepository(Protocol):
    def append(self, event: AgentEvent) -> None: ...
    def list_by_task(self, task_id: UUID) -> list[AgentEvent]: ...
```

重复创建任务按 `request_id` 返回已有任务的当前快照。Task 和 Action 仓储按领域规则校验转换并在同一事务自动追加生命周期事件。调用方仅对额外业务事件使用 `events.append`。任务版本或动作尝试次数冲突时抛出 `VersionConflict`。仓储边界使用 UUID，SQLite 适配层负责文本转换。

## UnitOfWork

```python
class UnitOfWork(Protocol):
    tasks: TaskRepository
    actions: ActionRepository
    events: EventRepository
    def __enter__(self) -> Self: ...
    def __exit__(self, exc_type, exc, tb): ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
```

一个工作单元共享同一连接。使用 `with` 进入事务，显式调用 `commit()` 提交，未提交退出或异常退出均回滚。Clock.now() 返回带时区的 UTC 时间，IDGenerator.new_id() 返回 UUID，两者都可在构造工作单元时替换。

[基础设施](infrastructure.md)实现仓储和工作单元，并提供 Clock 和 IDGenerator 的具体实现，分别负责 UTC 时间和 UUID 生成。

## ActionExecutor

```python
class ActionExecutor(Protocol):
    def supports(self, action_type: str) -> bool: ...

    def execute(
        self,
        action: AgentAction,
        context: ExecutionContext
    ) -> ActionResult: ...
```

[Runtime](runtime.md#executioncontext) 构造 ExecutionContext 并调用执行器。执行器用 ActionResult 报告成功、已确认失败、已取消或结果未知。只有确定失败时才使用 retryable 判断重试资格。执行器可在安全边界检查取消和暂停信号，控制请求由调用线程发起。

步骤的最大尝试次数必须是正整数。执行器的输出须能序列化为 UTF-8 JSON，错误码和错误信息须为字符串或空值。若结果格式无效，Runtime 保留运行中的动作，将任务转入 `RECOVERING`，记录 `INVALID_RESULT`，继续调度其他任务。

当前计划的最后一步成功后，执行器或核实回调可以通过 `ActionResult.next_action` 提供一个 `ActionSpec`。执行器负责限制规划步数，Runtime 负责分配序号和 ID，并将新步骤与当前结果原子提交。暂停时保留新步骤，取消时不再追加。

`build_runtime(..., verifier=verify)` 可注入同步回调 `verify(action, context) -> ActionResult`。回调只按 `(action_id, attempt)` 查询外部回执，禁止执行动作。没有可靠回执时返回 `UNKNOWN`，详见[恢复策略](runtime.md#恢复策略)。

## AgentRuntime

[AgentRuntime](../../src/visual_agent/runtime/runtime.py) 提供启动、提交、控制和查询接口。任务与动作使用 UUID。省略步骤时按任务类型和目标构造单步动作，显式传入的步骤不能为空。

`task_snapshot` 在同一事务读取任务与动作。`wait_for_dispatch` 等到工作线程接手或队列清空，`wait_until_idle` 等待所有执行结果提交。CLI 退出时用 `shutdown(wait_for_boundary=True)` 等待当前步骤结束后释放调度锁。

CLI 通过应用服务和 Runtime 操作任务，禁止直接调用仓储。
