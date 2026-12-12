# Infrastructure · 持久化与可观测性

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/infrastructure/) · [开发与验收](../development.md)

基础设施实现[仓储与工作单元接口](ports.md)，负责 SQLite 事务、数据库迁移和日志。系统时钟提供 UTC 时间，ID 生成器提供 UUID。表字段对应[领域模型](domain.md)，状态转换由领域层校验。

## 创建任务并读取事件

安装项目后运行以下 Python 代码。示例使用临时文件库，两次进入工作单元分别完成写入和重新读取。示例只测试仓储，没有创建可调度的动作。完整任务通过 [Runtime](ports.md#agentruntime) 提交。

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

CLI 默认使用 `data/agent.db`。连接启用外键和 5 秒忙等待，文件库开启 WAL。工作单元进入时检查迁移，通过 `BEGIN IMMEDIATE` 取得写锁。迁移和版本记录原子提交，遇到更高版本时拒绝打开。时间以 UTC ISO 8601 存储。

## 数据表

[建表与索引](../../src/visual_agent/infrastructure/persistence/schema.py)定义列、约束和迁移版本。[持久化测试](../../tests/test_persistence.py)覆盖并发、回滚与重开。

| 表 | 存储约束 |
| --- | --- |
| `agent_tasks` | `request_id` 全库唯一，重复提交返回已有任务。更新校验版本 |
| `agent_actions` | 任务内 `sequence` 唯一。`action_id` 标识逻辑步骤，`attempt` 标识尝试次数 |
| `agent_events` | 按 `event_seq` 读取事件。指定动作时，外键约束动作属于该任务 |
| `schema_migrations` | 登记已提交的迁移版本 |

SQLite 事务只能保证库内原子性。外部效果须单独[核实](runtime.md#恢复策略)。

## 日志与可观测性

`build_runtime(..., log_stream=sys.stderr)` 开启逐行 JSON 日志。生命周期事件在事务提交后输出，按 `task_id`、`action_id` 和 `attempt` 关联。`ActionExecuted` 单独记录执行器返回的结果、实际耗时（`duration_ms`）和错误原因。持久化状态以 SQLite 为准。
