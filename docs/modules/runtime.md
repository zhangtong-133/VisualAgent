# Runtime · 调度与恢复

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/runtime/) · [开发与验收](../development.md)

AgentRuntime 管理启动与关闭，TaskManager 管理任务生命周期，Scheduler 串行调度动作，Recovery 判定中断后如何继续。Runtime 使用[领域规则](domain.md)和[接口契约](ports.md)协调执行。SQL 由[基础设施](infrastructure.md)实现，具体动作交给[适配器](adapters.md)。

## 第一版执行方式

- 单 Runtime。
- 单任务串行执行。
- 单 Action Executor 调度入口。
- 同一时刻只执行一个 Action。
- 同步调用接口。
- 不引入多进程和分布式调度。

## 任务执行流程

```text
CLI 创建任务
     |
     v
Application Service
     |
     v
TaskManager.submit()
     |
     v
创建 Task
     |
     v
SQLite 持久化
     |
     v
Task 进入 QUEUED
     |
     v
Scheduler 获取任务
     |
     v
Task 进入 RUNNING
     |
     v
创建 Action
     |
     v
ActionExecutor 执行
     |
     v
保存执行结果
     |
     v
判断是否还有后续 Action
     |
     +---- 有：执行下一个 Action
     |
     +---- 无：Task SUCCEEDED
```

## ExecutionContext

ExecutionContext 是运行时对象，不作为独立业务实体持久化。

```text
ExecutionContext
├── task_id
├── action_id
├── cancellation_signal
├── deadline
├── retry_policy
└── metadata
```

锁、线程事件、取消信号等运行时资源不能写入 SQLite。进程恢复时根据持久化状态重新构造 ExecutionContext。

## 暂停和取消

暂停流程：

1. 接收暂停请求。
2. 阻止调度新的 Action。
3. 请求当前 Executor 在安全边界停止。
4. 保存当前执行状态。
5. Task 转入 PAUSED。

取消流程：

1. 接收取消请求。
2. 设置取消信号。
3. 阻止新的 Action 启动。
4. 等待当前动作安全停止。
5. 持久化最终结果。
6. Task 转入 CANCELLED。

如果底层动作无法中断，必须明确停止语义和最大等待时间，不能假定取消请求能够瞬间生效。

## 启动流程

```text
Runtime.start()
      |
      v
初始化基础设施
      |
      v
检查数据库版本
      |
      v
加载未完成任务
      |
      v
检查 Task 和 Action 状态
      |
      v
执行恢复判定
      |
      +---- QUEUED：重新加入调度
      |
      +---- PAUSED：保持暂停
      |
      +---- RUNNING：进入 RECOVERING
      |
      +---- RECOVERING：重新执行恢复判定
      |
      +---- 终态：不参与恢复
      |
      v
Runtime 就绪
```

## 恢复策略

| 原状态 | 恢复策略 |
|---|---|
| QUEUED | 可以重新调度 |
| PAUSED | 保持暂停 |
| RUNNING | 进入 RECOVERING |
| RECOVERING | 重新检查外部执行状态 |
| SUCCEEDED | 保持终态 |
| FAILED | 保持终态 |
| CANCELLED | 保持终态 |

RUNNING Action 不允许在启动时直接重复执行。如果无法判断外部动作是否已经完成，则进入需要专门恢复策略或人工处理的状态，不进行盲目重试。

## 关闭流程

Runtime.shutdown():
1. 停止接收新任务。
2. 停止新的 Action 调度。
3. 请求当前动作安全停止。
4. 保存检查点和执行状态。
5. 关闭数据库连接。
6. 释放资源。
7. 完成进程退出。
