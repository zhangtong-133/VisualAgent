# Infrastructure · 持久化与可观测性

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/infrastructure/) · [开发与验收](../development.md)

基础设施实现[仓储与工作单元接口](ports.md)，负责 SQLite 事务、配置加载、数据库迁移和日志。系统时钟提供 UTC 时间，ID 生成器提供 UUID。表字段对应[领域模型](domain.md)，状态转换由领域层校验。

## 创建任务并读取事件

安装项目后运行以下 Python 代码。示例使用临时文件库，两次进入工作单元分别完成写入和重新读取。默认路径和事务约定见下方说明。

```python
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from visual_agent.domain.models import AgentTask, TaskState
from visual_agent.domain.transitions import transition_task
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork

with TemporaryDirectory() as folder:
    path = Path(folder) / "demo.db"
    now = datetime.now(UTC)
    with SQLiteUnitOfWork(path) as work:
        task = work.tasks.create(AgentTask(
            task_id=uuid4(), request_id="example", task_type="demo",
            goal={"target": "demo"}, created_at=now, updated_at=now,
        ))
        work.tasks.update(transition_task(task, TaskState.QUEUED, now))
        work.commit()

    with SQLiteUnitOfWork(path) as work:
        saved = work.tasks.get(task.task_id)
        assert (saved.status, saved.version) == (TaskState.QUEUED, 1)
        events = work.events.list_by_task(task.task_id)
        assert [event.event_type for event in events] == ["TaskCreated", "TaskQueued"]
```

仓储自动追加生命周期事件。每次快照写入和相关事件共用一个保存点，任一事件写入失败会撤销本次更新。工作单元退出时回滚所有尚未显式提交的更改。

## 数据库配置

使用 SQLite，数据库文件：

```text
data/agent.db
```

每次连接启用外键和 5 秒忙等待。文件库开启 WAL。工作单元通过 `BEGIN IMMEDIATE` 串行化写入，进入时检查迁移版本。迁移和版本记录原子提交，遇到更新版本的数据库时拒绝写入。时间统一以 UTC ISO 8601 存储。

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
    UNIQUE(task_id, action_id),
    UNIQUE(task_id, sequence)
);
```

### agent_events

```sql
CREATE TABLE agent_events (
    event_seq INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL,
    action_id TEXT,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES agent_tasks(task_id),
    FOREIGN KEY(task_id, action_id) REFERENCES agent_actions(task_id, action_id)
);
```

### schema_migrations

以整数主键 `version` 记录已应用的迁移。第 1 版建立三张业务表。事件按追加顺序 `event_seq` 查询，即使时间戳相同也有稳定顺序。动作按 `sequence` 查询，使用唯一约束自带的索引。

建议索引：

```sql
CREATE INDEX idx_tasks_status
ON agent_tasks(status);

CREATE INDEX idx_events_task_seq
ON agent_events(task_id, event_seq);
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
