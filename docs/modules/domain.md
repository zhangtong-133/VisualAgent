# Domain · 领域模型与状态机

[架构总览](../visual-agent-architecture-v1.0.md) · [模型定义](../../src/visual_agent/domain/models.py) · [转换规则](../../src/visual_agent/domain/transitions.py) · [测试](../../tests/test_transitions.py)

`AgentTask` 保存请求、目标和当前进度，`AgentAction` 表示有序的逻辑步骤，`AgentEvent` 记录已发生的事实。一个任务可有多个动作，一次重试沿用动作 ID。任务和动作终态均不可逆，非法转换抛出 `InvalidTransition`。

## Task 状态机

| 当前状态 | 允许转入 |
| --- | --- |
| CREATED | QUEUED、CANCELLED |
| QUEUED | RUNNING、CANCELLED |
| RUNNING | PAUSED、RECOVERING、SUCCEEDED、FAILED、CANCELLED |
| PAUSED | RUNNING、CANCELLED |
| RECOVERING | RUNNING、FAILED、CANCELLED |

每次转换生成版本加一的新快照。首次运行记录 `TaskStarted`，从暂停或恢复状态继续记录 `TaskResumed`，保留首次启动时间。终态记录结束时间。

## Action 状态机

`CREATED` 或 `RETRY_PENDING` 进入 `RUNNING` 时记录 `ActionStarted`，增加 `attempt` 并清空上次错误。`max_attempts` 包含首次执行。运行中的动作按以下规则处理。

| 本次结果 | 动作状态 | 事件与约束 |
| --- | --- | --- |
| 成功或确认取消 | SUCCEEDED 或 CANCELLED | ActionSucceeded 或 ActionCancelled |
| 确认失败，可重试且有预算 | RETRY_PENDING | ActionAttemptFailed、ActionRetryScheduled，保留错误和尝试次数 |
| 确认失败，不可重试或预算耗尽 | FAILED | ActionAttemptFailed、ActionFailed |
| 结果未知 | 保持 RUNNING | 所属任务进入 RECOVERING，记录 TaskRecovering，等待核实 |

[Runtime](runtime.md) 保证同一动作同时最多有一个执行者，任务取消后不再启动新步骤。[工作单元](ports.md#unitofwork)原子保存快照与事件。
