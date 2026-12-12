"""为同步工作单元管理 SQLite 连接和事务边界。"""

import sqlite3
from logging import Logger
from pathlib import Path
from types import TracebackType
from typing import Self

from visual_agent.infrastructure.logging import log_event
from visual_agent.infrastructure.system import SystemClock, UUIDGenerator
from visual_agent.ports.unit_of_work import Clock, IDGenerator

from .repositories import SQLiteActionRepository, SQLiteEventRepository, SQLiteTaskRepository
from .schema import BUSY_TIMEOUT, enable_wal, migrate


class SQLiteUnitOfWork:
    def __init__(
        self,
        path: str | Path = "data/agent.db",
        *,
        clock: Clock | None = None,
        ids: IDGenerator | None = None,
        logger: Logger | None = None,
    ):
        self.path = Path(path)
        self.clock = clock if clock is not None else SystemClock()
        self.ids = ids if ids is not None else UUIDGenerator()
        self.logger = logger
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        if self._connection is not None:
            raise RuntimeError("Unit of work is already open")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            enable_wal(db)
            # 迁移独立提交。业务事务提前取得写锁，避免并发请求同时通过查重。
            migrate(db)
            db.execute("BEGIN IMMEDIATE")
            self.events = SQLiteEventRepository(db, self.ids)
            self.tasks = SQLiteTaskRepository(db, self.events)
            self.actions = SQLiteActionRepository(db, self.events, self.clock)
        except BaseException:
            db.close()
            raise
        self._connection = db
        return self

    def commit(self) -> None:
        if self._connection is None:
            raise RuntimeError("Unit of work is closed")
        # 释放写锁前固定本次事务的范围，提交成功后再输出，避免记录回滚事件。
        events = self.events.transaction_events() if self.logger is not None else []
        self._connection.commit()
        if self.logger is not None:
            for event in events:
                log_event(self.logger, event)

    def rollback(self) -> None:
        if self._connection is None:
            raise RuntimeError("Unit of work is closed")
        self._connection.rollback()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._connection is not None:
            try:
                # 已提交时 rollback 是空操作，正常退出但漏掉 commit 时也能回滚。
                self._connection.rollback()
            finally:
                self._connection.close()
                self._connection = None
