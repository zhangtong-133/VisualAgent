# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。M0.2 已实现状态机和 SQLite 持久化，可通过 Python 接口使用。项目目标、模块协作和架构决策见 [V1.0 架构总览](docs/visual-agent-architecture-v1.0.md)。里程碑、测试要求与版本规划见[开发与验收](docs/development.md)。

## 本地运行

在项目根目录用 PowerShell 执行以下命令。需要 Python 3.12 或更高版本。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\visual-agent --help
.\.venv\Scripts\python -m unittest discover -s tests -v
```

## 模块设计与实现进度

| 包（位于 `src/visual_agent/`） | 职责与当前进度 |
| --- | --- |
| [`domain`](docs/modules/domain.md) | 领域模型、状态机、重试策略与异常 |
| [`ports`](docs/modules/ports.md) | 仓储、工作单元、时钟与 ID 生成协议 |
| [`application`](docs/modules/application.md) | CLI 入口，支持帮助和版本查询 |
| [`runtime`](docs/modules/runtime.md) | 预留调度与任务生命周期编排 |
| [`infrastructure`](docs/modules/infrastructure.md) | SQLite 迁移、仓储、事务、UTC 时钟与 UUID |
| [`adapters`](docs/modules/adapters.md) | 预留 Mock 动作执行器 |

可运行[创建任务并读取事件的 Python 示例](docs/modules/infrastructure.md#创建任务并读取事件)。下一阶段将接入任务控制和串行调度，详见 [M0.3 开发计划](docs/development.md#运行时与调度)。
