# Visual Agent Runtime 架构总览

- **文档版本：** V1.0
- **文档状态：** 第一版架构基线，已验证
- **项目代号：** Visual Agent
- **目标平台：** Windows 10/11 x64
- **主要语言：** Python 3.12+
- **架构模式：** 模块化单体（Modular Monolith）
- **交互入口：** CLI
- **持久化：** SQLite
- **执行模型：** 单 Runtime、单任务串行、同步接口

Visual Agent 是面向桌面视觉自动化的通用运行时。第一版用模拟执行器验证任务调度和故障恢复。独立命令支持视觉感知、栅格定位和路径规划，真实动作控制留待后续版本接入。

本文及各模块文档描述 V1.0 的目标设计。当前实现进度见 [README](../README.md)，阶段安排、工程结构、测试要求和后续版本规划见[开发与验收](development.md)。

## 模块导航

| 模块 | 设计内容 |
| --- | --- |
| [Application 应用层](modules/application.md) | CLI 命令、参数校验、应用服务与结果输出 |
| [Runtime 运行时](modules/runtime.md) | 任务调度、执行上下文、暂停、取消与启动恢复 |
| [Domain 领域层](modules/domain.md) | Task、Action、Event 的字段、状态机与重试规则 |
| [Ports 接口层](modules/ports.md) | 仓储、工作单元、执行器与运行时的接口契约 |
| [Infrastructure 基础设施](modules/infrastructure.md) | SQLite 表结构、事务、幂等、日志与系统服务 |
| [Adapters 适配器](modules/adapters.md) | Mock 执行场景、结果判定与适配器扩展 |
| [Perception 视觉感知](modules/perception.md) | 单帧采集、目标匹配与观察结果 |
| [Localization 定位](modules/localization.md) | 栅格地图、像素坐标转换与世界模型 |
| [Planning 规划](modules/planning.md) | A* 搜索、路径代价与不可达原因 |

## 模块如何协作

```text
                    CLI
                     |
                     v
             Application Service
                     |
                     v
                AgentRuntime
                     |
                     v
                 TaskManager
                 /         \
                v           v
          Domain Rules   ActionExecutor
                |           |
                v           v
           Repository   Mock Adapter
                |
                v
              SQLite
```

1. 用户通过 CLI 提交目标。应用服务校验请求并调用 AgentRuntime。
2. TaskManager 根据领域规则创建任务并入队。Scheduler 按顺序调度动作。
3. Runtime 先通过工作单元保存执行意图，再调用 ActionExecutor。第一版由 MockActionExecutor 模拟执行。
4. Runtime 根据结果推进任务，将状态快照与事件写入同一事务。结果不确定时进入恢复流程，确认外部状态后再决定下一步。

Domain 定义业务规则，Ports 定义协作接口。Runtime 依赖这两层，Infrastructure 和 Adapters 提供接口实现。

## 第一版目标

1. 建立通用 Agent Runtime。
2. 建立 Task、Action、Event 核心领域模型。
3. 实现任务生命周期管理和状态机。
4. 实现任务、动作和事件的持久化。
5. 实现任务暂停、恢复、取消和异常处理。
6. 建立统一的 Action Executor 接口。
7. 使用 Mock Executor 验证完整任务执行链路。
8. 建立可测试、可观测、可扩展的工程结构。

## 非目标

第一版暂不实现：

- 多 Agent 协作。
- LLM 自主任务规划。
- 分布式任务调度。
- 多进程或微服务架构。
- Pulsar、Redis 等外部基础设施。
- 复杂桌面 GUI。
- 大规模视觉模型训练。
- 游戏进程内存修改、游戏协议模拟或反作弊绕过。

## 架构原则

1. **模块化单体：** 所有模块运行在同一个 Python 进程中，通过明确模块边界和接口解耦。
2. **单一职责：** 每个模块只负责一个明确的业务或技术职责。
3. **依赖倒置：** Runtime 依赖抽象接口，不直接依赖 SQLite、OpenCV 或具体执行器。
4. **领域与基础设施分离：** Domain 不依赖数据库、操作系统和第三方框架。
5. **状态集中管理：** Task 和 Action 的状态转换必须经过领域规则校验。
6. **可恢复性：** 持久化关键业务状态。进程重启后识别未完成任务，并进入安全恢复流程。
7. **渐进演进：** 只有出现明确需求时，才引入异步、多进程、分布式组件或 LLM。

## 架构决策记录（ADR）

| ADR | 决策 | 原因 |
|---|---|---|
| ADR-001 | 模块化单体 | 降低初期复杂度，保留模块边界 |
| ADR-002 | Python 主语言 | 视觉和 AI 生态成熟 |
| ADR-003 | SQLite | 第一版无需外部数据库 |
| ADR-004 | CLI | 优先验证核心业务能力 |
| ADR-005 | 单任务串行执行 | 降低并发一致性复杂度 |
| ADR-006 | 同步接口 | 避免过早引入异步复杂度 |
| ADR-007 | Task/Action 双层模型 | 分离任务目标与执行步骤 |
| ADR-008 | 状态快照 + Event | 兼顾当前状态查询和历史追踪 |
| ADR-009 | Mock Executor | 先独立验证 Runtime |
| ADR-010 | LLM 延后引入 | 确定性执行优先 |
| ADR-011 | 在单工作线程中同步执行动作 | 调用线程可在执行器阻塞时发出控制信号。调度器在事务提交后确认停止，具体约定见 [Runtime](modules/runtime.md#调度与控制约定) |

## 文档维护

模块内部的字段、规则和实现方案维护在对应模块文档中。跨模块接口统一维护在 [Ports](modules/ports.md)，调用方和实现方通过链接引用。新增模块时，在 `docs/modules/` 下按包名创建文档，并在上方导航和 [README](../README.md) 中添加入口。

涉及模块边界、数据结构、状态转换或执行语义的重大变更，先更新相关设计，再修改代码。架构决策记录应说明原有设计、遇到的问题、新方案、选择理由、影响范围以及迁移和兼容方案。版本演进记录维护在[开发与验收](development.md)。
