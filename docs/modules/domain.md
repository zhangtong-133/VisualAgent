# Domain · 领域模型与状态机

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/domain/) · [开发与验收](../development.md)

领域层定义任务、动作和事件，以及合法的状态转换、重试策略和领域异常。模型独立于数据库、操作系统和第三方框架。现有数据类和枚举见 [models.py](../../src/visual_agent/domain/models.py)。

## 领域模型关系

```text
AgentTask 1 -------- N AgentAction
    |
    +--------------- N AgentEvent

AgentAction 1 ------ N 执行尝试（第一版通过 attempt 字段记录）
```

第一版暂不单独建立 ActionAttempt 表。若后续需要详细保留每次尝试的输入、输出、耗时和错误，可在后续版本拆分。

## AgentTask

Task 表示用户提交的一个完整目标。Runtime 不需要理解所有 task_type 对应的业务细节，只负责管理任务生命周期并将任务交给相应的执行流程。

示例：

```json
{
  "task_id": "task-001",
  "request_id": "request-001",
  "task_type": "navigation",
  "goal": {
    "type": "reach_destination",
    "destination": {"x": 100, "y": 200}
  },
  "status": "CREATED"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| task_id | UUID | 任务唯一标识 |
| request_id | String | 外部请求幂等标识 |
| task_type | String | 任务类型 |
| goal | JSON | 任务目标 |
| status | Enum | 任务状态 |
| error_code | String，可空 | 失败错误码 |
| error_message | String，可空 | 失败原因 |
| created_at | UTC DateTime | 创建时间 |
| updated_at | UTC DateTime | 更新时间 |
| started_at | UTC DateTime，可空 | 开始时间 |
| finished_at | UTC DateTime，可空 | 结束时间 |
| version | Integer | 乐观锁版本 |

约束：

- task_id 创建后不可修改。
- request_id 在创建任务时保证幂等。
- goal 创建后原则上不可修改；若需要修改，应定义明确的任务变更用例。
- 状态转换必须经过领域规则。
- version 每次成功更新递增。

## AgentAction

Action 表示 Task 中一个具体的执行单元。Task 表达目标，Action 表达实现目标的步骤。

示例：

```json
{
  "action_id": "action-001",
  "task_id": "task-001",
  "action_type": "observe",
  "sequence": 1,
  "status": "CREATED",
  "attempt": 0,
  "input": {},
  "output": null
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| action_id | UUID | 动作唯一标识 |
| task_id | UUID | 所属任务 |
| action_type | String | 动作类型 |
| sequence | Integer | 执行顺序 |
| status | Enum | 动作状态 |
| attempt | Integer | 已开始的执行尝试次数 |
| max_attempts | Integer | 最大尝试次数 |
| input | JSON | 动作输入 |
| output | JSON，可空 | 动作结果 |
| error_code | String，可空 | 错误码 |
| error_message | String，可空 | 错误信息 |
| created_at | UTC DateTime | 创建时间 |
| started_at | UTC DateTime，可空 | 开始时间 |
| finished_at | UTC DateTime，可空 | 结束时间 |

约束：

- Action 不包含具体执行代码。
- Executor 根据 action_type 选择执行逻辑。
- 同一个逻辑 Action 重试时保留 action_id。
- 每次执行尝试增加 attempt。
- 同一个 Task 的 Action 按 sequence 管理。
- 第一版不支持 Action 并行执行。

## AgentEvent

Event 用于记录任务和动作执行过程中的重要状态变化和业务事件。

事件类型至少包括：

```text
TaskCreated
TaskQueued
TaskStarted
TaskPaused
TaskResumed
TaskRecovering
TaskSucceeded
TaskFailed
TaskCancelled

ActionCreated
ActionStarted
ActionSucceeded
ActionFailed
ActionCancelled
ActionRetryScheduled
```

| 字段 | 类型 | 说明 |
|---|---|---|
| event_id | UUID | 事件唯一标识 |
| task_id | UUID | 所属任务 |
| action_id | UUID，可空 | 关联动作 |
| event_type | String | 事件类型 |
| payload | JSON | 事件内容 |
| created_at | UTC DateTime | 事件时间 |

第一版采用“当前状态快照 + 追加式事件记录”，不采用完整 Event Sourcing。Task 和 Action 表保存最新状态，Event 表保存历史记录。状态更新与对应 Event 写入必须处于同一数据库事务。

## Task 状态机

Task 只描述任务生命周期，不包含视觉识别、定位、规划等具体业务阶段。

| 状态 | 含义 | 终态 |
|---|---|---|
| CREATED | 已创建 | 否 |
| QUEUED | 等待调度 | 否 |
| RUNNING | 执行中 | 否 |
| PAUSED | 主动暂停 | 否 |
| RECOVERING | 异常恢复中 | 否 |
| SUCCEEDED | 成功 | 是 |
| FAILED | 失败 | 是 |
| CANCELLED | 已取消 | 是 |

合法转换：

```text
CREATED -> QUEUED
CREATED -> CANCELLED

QUEUED -> RUNNING
QUEUED -> CANCELLED

RUNNING -> PAUSED
RUNNING -> RECOVERING
RUNNING -> SUCCEEDED
RUNNING -> FAILED
RUNNING -> CANCELLED

PAUSED -> RUNNING
PAUSED -> CANCELLED

RECOVERING -> RUNNING
RECOVERING -> FAILED
RECOVERING -> CANCELLED
```

规则：

- 终态不可逆。
- 非法转换必须返回明确的领域异常。
- 暂停和取消需要与正在执行的 Action 协调。
- RECOVERING 不能直接等同于重试；必须先确认外部动作状态。

## Action 状态机

```text
CREATED -> RUNNING
RUNNING -> SUCCEEDED
RUNNING -> FAILED
RUNNING -> CANCELLED
```

Action 失败后，由 Runtime 根据 RetryPolicy 决定是否重试。

```text
Action FAILED
    |
    v
检查 attempt < max_attempts
    |
    +-- 是：安排下一次尝试
    |
    +-- 否：Task 按策略失败或进入人工处理
```

结果不确定时，不能直接当作普通 FAILED 并无条件重试。必须先进入恢复验证流程。

## 状态机不变量

1. 所有状态转换必须合法。
2. 同一 Action 同一时间最多有一个有效执行者。
3. 终态不可逆。
4. 取消后不得启动新的 Action。
5. 状态更新与对应 Event 写入必须处于同一事务。
6. 重启后不得无条件重放结果不确定的 RUNNING Action。

[Runtime](runtime.md) 负责按这些规则调度动作、协调暂停与取消，并在重启时判定能否继续执行。[基础设施](infrastructure.md)负责原子保存状态和事件。
