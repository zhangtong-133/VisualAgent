# Application · 应用服务与 CLI

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/application/) · [开发与验收](../development.md)

[CLI](../../src/visual_agent/application/cli.py) 解析参数并输出 JSON。`vision` 和 `plan` 直接调用能力模块。任务命令由[应用服务](../../src/visual_agent/application/service.py)校验请求，通过 [AgentRuntime](ports.md#agentruntime) 操作任务。

## 任务注册与调度范围

[TaskDefinition](../../src/visual_agent/application/tasks.py) 声明任务名、动作集合、计划构造函数、执行器和可选的核实与依赖检查。用 `main(registry=builtin_tasks(definition))` 追加应用任务，或用 `TaskRegistry(definition)` 单独装配。单次命令和交互会话默认选择首个任务类型。参考[回放任务测试](../../tests/test_task_registry.py)。

- 每个动作名只归属一种任务。初始步骤和动态追加均受检查。跨类型追加会保留待核实状态。
- 使用 Python 时，先用 `build_runtime(registry, path, verifier=registry.verify)` 装配，再用 `AgentService(runtime)` 复用同一注册表。交互模式通过 `service.start()` 启动[限定范围的恢复](runtime.md#启动流程)。直接装配旧执行器时，只接手它支持的内置动作。
- 任务和动作类型决定调度兼容性。查询仍可见全库，类型同名的应用也无法区分。应用数据需要隔离时使用不同的数据库，不兼容的动作格式请使用新动作名。

## 命令与输出

`visual-agent [--db 路径] [--log] <命令>` 默认使用 `data/agent.db`。结果按行输出 JSON，`--log` 将执行日志写入标准错误流。完整示例见 [README](../../README.md#运行模拟任务)。

| 命令 | 行为 |
| --- | --- |
| `task create [--type TYPE] [--goal JSON] [--request-id ID] [--delay-ms N]` | 默认 `demo`，可选 [`navigate`](adapters.md#受控导航)。目标须为 JSON 对象。请求 ID 默认自动生成。重复 ID 返回类型相同且动作兼容的原任务，不比较目标。类型或动作不兼容时退出码为 4 |
| `task list`、`task status ID`、`task events ID` | 列出任务、查看任务及动作、按顺序查询事件 |
| `task pause ID`、`task resume ID`、`task cancel ID` | 按[调度约定](runtime.md#调度与控制约定)控制任务 |
| `runtime start`、`runtime status` | 启动交互会话、查看运行状态与任务计数 |
| `vision demo`、`vision match` | 独立命令，返回[单帧观察结果](perception.md)，命令成功时用 `found` 判断是否命中 |
| `plan route`、`plan demo`、`plan vision` | 独立命令，返回[规划结果](planning.md)，用 `found` 判断是否存在路径 |
| `plan replay --demo` 或 `--manifest 文件` | 独立命令，返回[逐帧建议与评估](replay.md)，不进入任务队列 |

单次创建和恢复命令等待调度空闲。会话内用 `last` 引用最近提交的任务，`runtime wait` 等待空闲，`exit` 等当前步骤结束后退出。同一数据库只允许一个运行时调度，其他进程可查询。

终端报错后可继续输入，管道遇错即停。退出码 0 表示命令成功，1 运行错误，2 参数错误，3 任务不存在，4 状态冲突或调度锁被占用。任务结果看 `status`。
