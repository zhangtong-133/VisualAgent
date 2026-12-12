import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields
from datetime import UTC, datetime
from uuid import UUID

from visual_agent.domain.models import (
    ActionState, AgentAction, AgentEvent, AgentTask, JsonObject, TaskState,
)
from visual_agent.domain.transitions import (
    InvalidTransition, action_events, task_event, transition_action, transition_task,
)
from visual_agent.ports.repositories import VersionConflict
from visual_agent.ports.unit_of_work import Clock, IDGenerator

_JSON_FIELDS = {"goal", "input", "output", "payload"}


def _encode(entity: AgentTask | AgentAction | AgentEvent) -> dict:
    """将领域值转换为 SQLite 参数。拒绝缺少时区的时间，避免误用本机时区。"""
    values = {}
    for field in fields(entity):
        name = field.name
        value = getattr(entity, name)
        if name in _JSON_FIELDS and value is not None:
            value = json.dumps(value, ensure_ascii=False, allow_nan=False)
        elif isinstance(value, UUID):
            value = str(value)
        elif isinstance(value, datetime):
            if value.utcoffset() is None:
                raise ValueError(f"{name} requires a timezone")
            value = value.astimezone(UTC).isoformat()
        values[name] = value
    return values


def _decode(row: sqlite3.Row) -> dict:
    values = dict(row)
    for name, value in values.items():
        if value is None:
            continue
        if name in ("task_id", "action_id", "event_id"):
            values[name] = UUID(value)
        elif name.endswith("_at"):
            values[name] = datetime.fromisoformat(value)
        elif name in _JSON_FIELDS:
            values[name] = json.loads(value)
    return values


def _task(row: sqlite3.Row) -> AgentTask:
    values = _decode(row)
    values["status"] = TaskState(values["status"])
    return AgentTask(**values)


def _action(row: sqlite3.Row) -> AgentAction:
    values = _decode(row)
    values["status"] = ActionState(values["status"])
    return AgentAction(**values)


@contextmanager
def _atomic_write(db: sqlite3.Connection) -> Iterator[None]:
    # 快照与对应的全部事件共用保存点。即使调用方捕获异常后继续提交，
    # 本次写入也会整体撤销，之前成功的操作仍由外层事务决定是否提交。
    if not db.in_transaction:
        raise RuntimeError("A write requires an active unit of work")
    db.execute("SAVEPOINT snapshot")
    try:
        yield
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK TO snapshot")
        raise
    finally:
        if db.in_transaction:
            db.execute("RELEASE snapshot")


class SQLiteEventRepository:
    def __init__(self, db: sqlite3.Connection, ids: IDGenerator):
        self.db = db
        self.ids = ids
        self._first_sequence: int | None = None

    def append(self, event: AgentEvent) -> None:
        if not self.db.in_transaction:
            raise RuntimeError("A write requires an active unit of work")
        cursor = self.db.execute(
            """INSERT INTO agent_events
               (event_id, task_id, action_id, event_type, payload, created_at)
               VALUES (:event_id, :task_id, :action_id, :event_type, :payload, :created_at)""",
            _encode(event),
        )
        if self._first_sequence is None:
            self._first_sequence = cursor.lastrowid

    def transaction_events(self) -> list[AgentEvent]:
        """在提交前读取当前写事务新增的事件，自动排除已回滚的保存点。"""
        if self._first_sequence is None or not self.db.in_transaction:
            return []
        rows = self.db.execute(
            """SELECT event_id, task_id, action_id, event_type, payload, created_at
               FROM agent_events WHERE event_seq >= ? ORDER BY event_seq""",
            (self._first_sequence,),
        )
        return [AgentEvent(**_decode(row)) for row in rows]

    def record(
        self, entity: AgentTask | AgentAction, event_type: str, at: datetime,
    ) -> None:
        payload: JsonObject = {"status": entity.status.value}
        action_id = None
        if isinstance(entity, AgentAction):
            action_id = entity.action_id
            payload["attempt"] = entity.attempt
        else:
            payload["version"] = entity.version
        if entity.error_code is not None:
            payload["error_code"] = entity.error_code
        if entity.error_message is not None:
            payload["error_message"] = entity.error_message
        self.append(AgentEvent(
            event_id=self.ids.new_id(), task_id=entity.task_id, action_id=action_id,
            event_type=event_type, payload=payload, created_at=at,
        ))

    def list_by_task(self, task_id: UUID) -> list[AgentEvent]:
        rows = self.db.execute(
            """SELECT event_id, task_id, action_id, event_type, payload, created_at
               FROM agent_events WHERE task_id = ? ORDER BY event_seq""",
            (str(task_id),),
        )
        return [AgentEvent(**_decode(row)) for row in rows]


class SQLiteTaskRepository:
    def __init__(self, db: sqlite3.Connection, events: SQLiteEventRepository):
        self.db = db
        self.events = events

    def create(self, task: AgentTask) -> AgentTask:
        # 工作单元已取得写锁，查重与插入之间不会有其他写入者抢先创建任务。
        existing = self.get_by_request_id(task.request_id)
        if existing is not None:
            return existing
        if task.status != TaskState.CREATED or task.version != 0:
            raise InvalidTransition("New tasks must start at CREATED, version 0")
        with _atomic_write(self.db):
            self.db.execute(
                """INSERT INTO agent_tasks
                   (task_id, request_id, task_type, goal, status, error_code, error_message,
                    created_at, updated_at, started_at, finished_at, version)
                   VALUES (:task_id, :request_id, :task_type, :goal, :status, :error_code,
                           :error_message, :created_at, :updated_at, :started_at, :finished_at,
                           :version)""",
                _encode(task),
            )
            self.events.record(task, "TaskCreated", task.created_at)
        return task

    def get(self, task_id: UUID) -> AgentTask | None:
        row = self.db.execute(
            "SELECT * FROM agent_tasks WHERE task_id = ?", (str(task_id),)
        ).fetchone()
        return _task(row) if row else None

    def get_by_request_id(self, request_id: str) -> AgentTask | None:
        row = self.db.execute(
            "SELECT * FROM agent_tasks WHERE request_id = ?", (request_id,)
        ).fetchone()
        return _task(row) if row else None

    def update(self, task: AgentTask) -> None:
        previous = self.get(task.task_id)
        # 领域转换已将版本加一。用旧版本校验写入条件，再复算目标快照，
        # 防止调用方手工构造快照绕过状态机或同时改写任务目标。
        if previous is None or previous.version != task.version - 1:
            raise VersionConflict(f"Stale task snapshot: {task.task_id}")
        expected = transition_task(
            previous, task.status, task.updated_at,
            error_code=task.error_code, error_message=task.error_message,
        )
        if task != expected:
            raise InvalidTransition("Task fields do not match the transition")
        with _atomic_write(self.db):
            result = self.db.execute(
                """UPDATE agent_tasks SET status=:status, version=:version,
                   updated_at=:updated_at, started_at=:started_at, finished_at=:finished_at,
                   error_code=:error_code, error_message=:error_message
                   WHERE task_id=:task_id AND version=:version - 1""",
                _encode(task),
            )
            if result.rowcount != 1:
                raise VersionConflict(f"Stale task snapshot: {task.task_id}")
            self.events.record(task, task_event(previous.status, task.status), task.updated_at)

    def list_all(self) -> list[AgentTask]:
        rows = self.db.execute("SELECT * FROM agent_tasks ORDER BY rowid")
        return [_task(row) for row in rows]

    def list_recoverable(self) -> list[AgentTask]:
        rows = self.db.execute(
            """SELECT * FROM agent_tasks WHERE status IN (?, ?, ?, ?)
               ORDER BY rowid""",
            (TaskState.QUEUED, TaskState.RUNNING, TaskState.PAUSED, TaskState.RECOVERING),
        )
        return [_task(row) for row in rows]


class SQLiteActionRepository:
    def __init__(self, db: sqlite3.Connection, events: SQLiteEventRepository, clock: Clock):
        self.db = db
        self.events = events
        self.clock = clock

    def create(self, action: AgentAction) -> None:
        if action.status != ActionState.CREATED or action.attempt != 0:
            raise InvalidTransition("New actions must start at CREATED, attempt 0")
        with _atomic_write(self.db):
            self.db.execute(
                """INSERT INTO agent_actions
                   (action_id, task_id, action_type, sequence, status, attempt, max_attempts,
                    input, output, error_code, error_message, created_at, started_at, finished_at)
                   VALUES (:action_id, :task_id, :action_type, :sequence, :status, :attempt,
                           :max_attempts, :input, :output, :error_code, :error_message,
                           :created_at, :started_at, :finished_at)""",
                _encode(action),
            )
            self.events.record(action, "ActionCreated", action.created_at)

    def get(self, action_id: UUID) -> AgentAction | None:
        row = self.db.execute(
            "SELECT * FROM agent_actions WHERE action_id = ?", (str(action_id),)
        ).fetchone()
        return _action(row) if row else None

    def update(self, action: AgentAction) -> None:
        previous = self.get(action.action_id)
        starting = action.status == ActionState.RUNNING
        # 启动时传入的是新尝试次数，回写结果时则必须匹配当前次数。
        # 这样上一次尝试迟到的结果就无法覆盖新尝试。
        expected_attempt = action.attempt - 1 if starting else action.attempt
        if previous is None or previous.attempt != expected_attempt:
            raise VersionConflict(f"Stale action snapshot: {action.action_id}")
        if starting:
            parent = self.db.execute(
                "SELECT status FROM agent_tasks WHERE task_id = ?", (str(previous.task_id),)
            ).fetchone()
            if parent["status"] != TaskState.RUNNING:
                raise InvalidTransition("Starting an action requires a running task")
        at = action.started_at if starting else action.finished_at
        if at is None:
            # 等待重试的动作尚未结束，使用注入的时钟记录这次失败事件。
            at = self.clock.now()
        expected = transition_action(
            previous, action.status, at, output=action.output,
            error_code=action.error_code, error_message=action.error_message,
        )
        if action != expected:
            raise InvalidTransition("Action fields do not match the transition")
        with _atomic_write(self.db):
            self.db.execute(
                """UPDATE agent_actions SET status=:status, attempt=:attempt,
                   started_at=:started_at, finished_at=:finished_at, output=:output,
                   error_code=:error_code, error_message=:error_message
                   WHERE action_id=:action_id""",
                _encode(action),
            )
            for event_type in action_events(previous, action.status):
                self.events.record(action, event_type, at)

    def list_by_task(self, task_id: UUID) -> list[AgentAction]:
        rows = self.db.execute(
            "SELECT * FROM agent_actions WHERE task_id = ? ORDER BY sequence",
            (str(task_id),),
        )
        return [_action(row) for row in rows]
