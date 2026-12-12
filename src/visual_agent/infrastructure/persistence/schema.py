import sqlite3
import time

BUSY_TIMEOUT = 5.0

_SCHEMA_V1 = (
    """
    CREATE TABLE agent_tasks (
        task_id TEXT PRIMARY KEY NOT NULL,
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
    )
    """,
    """
    CREATE TABLE agent_actions (
        action_id TEXT PRIMARY KEY NOT NULL,
        task_id TEXT NOT NULL REFERENCES agent_tasks(task_id),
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
        UNIQUE(task_id, action_id),
        UNIQUE(task_id, sequence)
    )
    """,
    """
    CREATE TABLE agent_events (
        event_seq INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL UNIQUE,
        task_id TEXT NOT NULL REFERENCES agent_tasks(task_id),
        action_id TEXT,
        event_type TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(task_id, action_id) REFERENCES agent_actions(task_id, action_id)
    )
    """,
    "CREATE INDEX idx_tasks_status ON agent_tasks(status)",
    "CREATE INDEX idx_events_task_seq ON agent_events(task_id, event_seq)",
)


def enable_wal(connection: sqlite3.Connection) -> None:
    # 多个连接首次切换 WAL 时，锁升级可能跳过 SQLite 的忙等待并立即失败。
    # 仅对 SQLITE_BUSY 限时重试，其他错误交给调用方处理。
    deadline = time.monotonic() + BUSY_TIMEOUT
    while True:
        try:
            connection.execute("PRAGMA journal_mode = WAL").fetchone()
            return
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def migrate(connection: sqlite3.Connection) -> None:
    # 在同一写锁内检查版本、执行建表和登记版本，防止并发初始化重复迁移。
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
    version = connection.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).fetchone()[0]
    if version > 1:
        raise RuntimeError(f"Unsupported database version: {version}")
    if version == 0:
        for statement in _SCHEMA_V1:
            connection.execute(statement)
        connection.execute("INSERT INTO schema_migrations (version) VALUES (1)")
    connection.commit()
