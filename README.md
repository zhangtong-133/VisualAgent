# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。M0.3 已支持通过 Python 接口提交、查询、暂停、恢复和取消任务。项目目标、模块协作和架构决策见 [V1.0 架构总览](docs/visual-agent-architecture-v1.0.md)。里程碑、测试要求与版本规划见[开发与验收](docs/development.md)。

## 本地运行

在项目根目录用 PowerShell 执行以下命令。需要 Python 3.12 或更高版本。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\visual-agent --help
.\.venv\Scripts\python -m unittest discover -s tests -v
```

## 运行两步任务

安装后可用以下示例验证调度与持久化。示例执行器仅返回步骤名称，临时数据库会在示例结束后清理。使用默认的 `build_runtime(executor)` 可将数据保存到 `data/agent.db`。

```python
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import AgentTask, TaskState
from visual_agent.ports.executors import ActionResult, ActionSpec, Outcome


class ExampleExecutor:
    def supports(self, action_type):
        return action_type in {"observe", "verify"}

    def execute(self, action, context):
        return ActionResult(Outcome.SUCCEEDED, output={"step": action.action_type})


with TemporaryDirectory() as folder:
    runtime = build_runtime(ExampleExecutor(), Path(folder) / "demo.db")
    runtime.start()
    try:
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id="demo-1", task_type="demo",
            goal={"target": "demo"}, created_at=now, updated_at=now,
        )
        task_id = runtime.submit(task, [ActionSpec("observe"), ActionSpec("verify")])
        runtime.wait_until_idle(timeout=5)
        assert runtime.get_task(task_id).status == TaskState.SUCCEEDED
        print([action.output for action in runtime.list_actions(task_id)])
        print([event.event_type for event in runtime.list_events(task_id)])
    finally:
        runtime.shutdown()
```

在动作执行期间，调用线程可通过 `pause(task_id)`、`resume(task_id)` 和 `cancel(task_id)` 控制任务。暂停在步骤边界生效，超时与取消行为见[调度与控制约定](docs/modules/runtime.md#调度与控制约定)。

## 模块设计与实现进度

| 包（位于 `src/visual_agent/`） | 职责与当前进度 |
| --- | --- |
| [`domain`](docs/modules/domain.md) | 领域模型、状态机、重试策略与异常 |
| [`ports`](docs/modules/ports.md) | 执行器、仓储、工作单元、时钟与 ID 生成协议 |
| [`application`](docs/modules/application.md) | CLI 入口，支持帮助和版本查询 |
| [`runtime`](docs/modules/runtime.md) | 单工作线程串行调度、任务控制与状态查询 |
| [`infrastructure`](docs/modules/infrastructure.md) | SQLite 迁移、仓储、事务、UTC 时钟与 UUID |
| [`adapters`](docs/modules/adapters.md) | 预留 Mock 动作执行器 |

存储层示例见[创建任务并读取事件](docs/modules/infrastructure.md#创建任务并读取事件)。下一阶段将实现可配置的 Mock 执行器和结构化日志，详见 [M0.4 开发计划](docs/development.md#模拟执行)。
