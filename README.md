# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。当前处于 M0.1 工程初始化阶段。项目目标、模块协作和架构决策见 [V1.0 架构总览](docs/visual-agent-architecture-v1.0.md)。里程碑、测试要求与版本规划见[开发与验收](docs/development.md)。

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
| [`domain`](docs/modules/domain.md) | Task、Action、Event 数据模型及状态枚举 |
| [`ports`](docs/modules/ports.md) | Task、Action、Event 的仓储协议 |
| [`application`](docs/modules/application.md) | CLI 入口，支持帮助和版本查询 |
| [`runtime`](docs/modules/runtime.md) | 预留调度与任务生命周期编排 |
| [`infrastructure`](docs/modules/infrastructure.md) | 预留 SQLite、事务和系统服务 |
| [`adapters`](docs/modules/adapters.md) | 预留 Mock 动作执行器 |

下一阶段从明确动作重试的状态与事件顺序开始，再实现状态机、SQLite 仓储和工作单元。任务拆分、依赖和验收用例见 [M0.2 开发计划](docs/development.md#状态管理与持久化)。
