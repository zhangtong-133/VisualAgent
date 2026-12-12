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

## 调度与控制约定

M0.3 使用进程内的单个工作线程执行同步动作。调用线程通过条件变量提交任务和发送控制请求。调度器在同一把锁下选取动作、提交执行意图和登记当前上下文，再释放锁与数据库连接调用执行器。执行器返回后，调度器用新事务提交结果、事件和任务状态。后续步骤优先于其他排队任务。

提交时将任务、按输入顺序编号的动作和入队事件一起保存。重复的 `request_id` 直接返回原任务 ID。恢复暂停任务时，调度器将其放到队尾，轮到执行时才记录 `TaskResumed`。启动时载入排队任务，保留暂停与待核实状态。完整的异常退出恢复判定见 M0.5。

TaskManager 在领取或恢复任务时读取一次动作计划，跳过已完成步骤。工作线程依次取出待执行动作，重试时把同一动作放回队首。每次切换动作仍先提交上一步结果，再单独提交下一步执行意图。暂停后丢弃内存中的剩余步骤，恢复时从数据库重建。

调用方可以在执行期间查询已提交的快照。M0.6 的交互式 CLI 可在同一进程的命令循环调用这些接口，所有控制请求交给持有工作线程的 Runtime。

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
提交 ActionStarted 和动作快照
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
├── pause_signal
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

暂停和关闭由执行器在当前步骤结束时确认。还有后续步骤时任务进入 PAUSED，最后一步已经成功时任务直接完成。取消信号允许执行器提前返回已确认的 CANCELLED。若动作已经成功则保留其结果，取消任务并阻止后续步骤。结果未知或执行器抛出异常时优先进入 RECOVERING。

控制请求默认最多等待 5 秒，可通过 `control_timeout` 配置。等待超时抛出 `TimeoutError`，已发出的信号仍有效。执行器确认前保留原快照。关闭期间拒绝提交，尚未开始的任务保留在数据库中，待下次启动调度。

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
