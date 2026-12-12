from datetime import datetime
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from .repositories import ActionRepository, EventRepository, TaskRepository


class Clock(Protocol):
    def now(self) -> datetime: ...


class IDGenerator(Protocol):
    def new_id(self) -> UUID: ...


class UnitOfWork(Protocol):
    """三个仓储共用一个事务。调用方显式提交，退出时回滚尚未提交的变更。"""

    tasks: TaskRepository
    actions: ActionRepository
    events: EventRepository

    def __enter__(self) -> Self: ...
    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
