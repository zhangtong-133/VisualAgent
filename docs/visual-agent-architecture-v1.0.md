# Visual Agent Runtime 架构总览

Visual Agent 是面向 Windows 10/11 x64 的通用桌面视觉运行时，采用 Python 3.12+ 模块化单体、CLI 和 SQLite。总览沿用最初文件名，阶段进度见[开发计划](development.md)，发布包版本见 [pyproject.toml](../pyproject.toml)。

[运行示例](../README.md) · [开发计划与验收](development.md) · [扩展性评估](assessment.md)

## 两条调用路径

| 入口 | 执行过程 | 行为边界 |
| --- | --- | --- |
| `vision`、`plan` | CLI 直接调用感知、定位、规划或导航能力 | 返回观察、路径或离线提示报告，无需任务调度与数据库 |
| `task create`、交互会话中的任务 | 应用服务创建步骤，Runtime 调度执行器，工作单元提交快照和事件 | `demo` 模拟结果，`navigate` 仅在内存栅格中验证和重规划 |

[装配入口](../src/visual_agent/bootstrap.py)接收执行器与可选核实回调，组装存储、调度锁和 Runtime。Runtime 只依赖 Domain 和 Ports。具体图像算法、地图规则、输入设备和模板留在能力模块、适配器或应用中。

## 模块导航

| 模块 | 职责 |
| --- | --- |
| [Application 应用层](modules/application.md) | CLI 命令、任务注册、运行条件、应用服务与结果输出 |
| [Runtime 运行时](modules/runtime.md) | 任务调度、执行上下文、暂停、取消与启动恢复 |
| [Domain 领域层](modules/domain.md) | Task、Action、Event 的关系、状态机与重试规则 |
| [Ports 接口层](modules/ports.md) | 仓储、工作单元、执行器与运行时的接口契约 |
| [Infrastructure 基础设施](modules/infrastructure.md) | SQLite 表结构、事务、幂等、日志与系统服务 |
| [Adapters 适配器](modules/adapters.md) | 模拟执行、受控导航与动作核实 |
| [Perception 视觉感知](modules/perception.md) | 单帧采集、目标匹配与观察结果 |
| [Localization 定位](modules/localization.md) | 栅格地图、像素坐标转换与世界模型 |
| [Planning 规划](modules/planning.md) | A* 搜索、路径代价与不可达原因 |
| [Navigation 导航](modules/navigation.md) | 单步建议与移动反馈核实 |
| [Replay 离线回放](modules/replay.md) | 本地样本清单、逐帧提示、评分与耗时 |

## 一步动作的事务边界

1. 提交任务时保存目标、初始动作和入队事件。调度器选中动作，先提交执行意图。
2. 执行器在事务外工作。受控导航读取画面、规划一步、移动并重新观察，返回结果和可选的下一步。
3. Runtime 将本步结果、状态变化、事件和允许追加的步骤一起提交。新步骤启动时再提交自己的执行意图。
4. 数据库无法保证外部效果只发生一次。结果未知时保留现场，按[恢复策略](modules/runtime.md#恢复策略)核实后再决定是否继续。

## 当前范围

目前单进程串行执行，暂缓多 Agent、LLM、分布式服务、复杂 GUI 和大规模模型训练。项目不涉及游戏内存修改、协议模拟或绕过反作弊。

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

本页维护模块索引与跨模块决策。模块文档解释行为和约束，字段、签名与 SQL 链接到源码。新增模块只在本页登记。修改边界或执行语义时同步更新相关契约和测试，重大决策补充原因、影响和迁移方式。
