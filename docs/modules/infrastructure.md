# Infrastructure · 持久化与可观测性

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/infrastructure/) · [开发与验收](../development.md)

基础设施实现[仓储与工作单元接口](ports.md)，负责 SQLite 事务、配置加载、数据库迁移和日志。系统时钟提供 UTC 时间，ID 生成器提供 UUID。表字段对应[领域模型](domain.md)，状态转换由领域层校验。

## 数据库配置

使用 SQLite，数据库文件：

```text
data/agent.db
```

建议配置：

- Foreign Keys。
- WAL。
- 合理的 Busy Timeout。
- 显式事务。
- 数据库版本迁移机制。

所有时间统一使用 UTC 存储，建议使用 ISO 8601 格式。

## 数据表

### agent_tasks

```sql
CREATE TABLE agent_tasks (
    task_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    task_type TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    version INTEGER NOT NULL DEFAULT 0
);
```

### agent_actions

```sql
CREATE TABLE agent_actions (
    action_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 1,
    input TEXT NOT NULL,
    output TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(task_id) REFERENCES agent_tasks(task_id),
    UNIQUE(task_id, sequence)
);
```

### agent_events

```sql
CREATE TABLE agent_events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    action_id TEXT,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES agent_tasks(task_id)
);
```

### schema_migrations

记录数据库 Schema 版本，确保后续升级可控。

建议索引：

```sql
CREATE INDEX idx_tasks_status
ON agent_tasks(status);

CREATE INDEX idx_actions_task_sequence
ON agent_actions(task_id, sequence);

CREATE INDEX idx_events_task_created
ON agent_events(task_id, created_at);
```

## 幂等设计

Task 创建：

- request_id 唯一。
- 相同 request_id 重复提交时返回已有 Task。
- 不允许重复创建相同请求。

Action 执行：

- action_id 标识逻辑动作。
- attempt 标识执行次数。
- 外部执行前先持久化执行意图。
- 执行结果需要持久化。
- 结果不确定时进入恢复验证。

SQLite 事务只能保证数据库内部原子性，不能保证外部动作与数据库之间的原子性。第一版必须明确这一边界。

## 日志与可观测性

第一版必须具备基本可观测能力。

建议采用结构化日志，每条日志至少包含：

```text
timestamp
level
module
task_id
action_id
event_type
message
```

重点观测：

- Task 创建和状态转换。
- Action 执行时间。
- Action 成功率。
- Action 重试次数。
- Task 执行总耗时。
- 恢复成功率。
- Runtime 启动和关闭情况。
- 数据库异常。

重要日志和事件必须能通过 task_id 串联。

若外部动作已执行，但结果写入前进程退出，[Runtime 的恢复流程](runtime.md#恢复策略)负责判定能否继续。
