# Application · 应用服务与 CLI

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/application/) · [开发与验收](../development.md)

应用层解析命令行参数，校验请求，调用应用服务并输出任务状态、事件和运行结果。应用服务通过 [AgentRuntime 接口](ports.md#agentruntime) 发起操作。任务状态由[领域规则](domain.md)约束，数据库访问与动作执行由 [Runtime](runtime.md) 协调。

## V1.0 命令设计

以下命令是目标接口。当前可用命令见 [README](../../README.md)。

```bash
# 创建任务
visual-agent task create --type demo --goal '{"target":"demo"}'

# 查询任务
visual-agent task status <task_id>

# 列出任务
visual-agent task list

# 暂停任务
visual-agent task pause <task_id>

# 恢复任务
visual-agent task resume <task_id>

# 取消任务
visual-agent task cancel <task_id>

# 查看任务事件
visual-agent task events <task_id>

# 启动 Runtime
visual-agent runtime start

# 查看系统状态
visual-agent runtime status
```
