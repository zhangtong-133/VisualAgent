# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。当前可通过 Python 接口运行和控制模拟任务，用 SQLite 查询状态与事件。详见[架构总览](docs/visual-agent-architecture-v1.0.md)和[开发计划](docs/development.md)。

## 本地运行

在项目根目录用 PowerShell 执行以下命令。需要 Python 3.12 或更高版本。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\visual-agent --help
.\.venv\Scripts\python -m unittest discover -s tests -v
```

## 运行模拟任务

安装后运行以下 Python 示例。它使用临时数据库，将 JSON 日志写入标准错误流，不会操作真实桌面。

```python
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from visual_agent.adapters.mock_executor import MockActionExecutor, demo_steps
from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import AgentTask, TaskState

with TemporaryDirectory() as folder:
    runtime = build_runtime(MockActionExecutor(), Path(folder) / "demo.db", log_stream=sys.stderr)
    runtime.start()
    try:
        now = datetime.now(UTC)
        task = AgentTask(
            task_id=uuid4(), request_id="demo-1", task_type="demo",
            goal={"target": "demo"}, created_at=now, updated_at=now,
        )
        task_id = runtime.submit(task, demo_steps())
        runtime.wait_until_idle(timeout=5)
        assert runtime.get_task(task_id).status == TaskState.SUCCEEDED
        print([(a.action_type, a.attempt) for a in runtime.list_actions(task_id)])
    finally:
        runtime.shutdown()
```

预期输出为 `[('observe', 1), ('move', 2), ('verify', 1)]`，其中移动首次失败，重试成功。可按[模拟场景](docs/modules/adapters.md#模拟场景)调整结果和耗时，暂停、恢复和取消见[调度与控制约定](docs/modules/runtime.md#调度与控制约定)。

## 模块设计与实现进度

| 包（位于 `src/visual_agent/`） | 职责与当前进度 |
| --- | --- |
| [`domain`](docs/modules/domain.md) | 领域模型、状态机、重试策略与异常 |
| [`ports`](docs/modules/ports.md) | 执行器、仓储、工作单元、时钟与 ID 生成协议 |
| [`application`](docs/modules/application.md) | CLI 入口，支持帮助和版本查询 |
| [`runtime`](docs/modules/runtime.md) | 串行调度、任务控制、状态查询与[重启恢复](docs/modules/runtime.md#恢复策略) |
| [`infrastructure`](docs/modules/infrastructure.md) | SQLite 持久化、JSON 日志、UTC 时钟与 UUID |
| [`adapters`](docs/modules/adapters.md) | 模拟动作执行器与三步演示任务 |

省略数据库路径时，任务保存在 `data/agent.db`。存储示例见[创建任务并读取事件](docs/modules/infrastructure.md#创建任务并读取事件)。
