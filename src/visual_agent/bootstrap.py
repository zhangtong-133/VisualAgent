"""在应用边界组装 SQLite、系统服务和调用方提供的执行器。"""

from functools import partial
from pathlib import Path
from typing import TextIO

from visual_agent.infrastructure.logging import create_logger
from visual_agent.infrastructure.persistence import SQLiteUnitOfWork
from visual_agent.infrastructure.session import claim_session
from visual_agent.infrastructure.system import SystemClock, UUIDGenerator
from visual_agent.ports.executors import ActionExecutor, ActionVerifier
from visual_agent.runtime.runtime import AgentRuntime


def build_runtime(
    executor: ActionExecutor,
    path: str | Path = "data/agent.db",
    *,
    control_timeout: float = 5.0,
    log_stream: TextIO | None = None,
    verifier: ActionVerifier | None = None,
) -> AgentRuntime:
    clock = SystemClock()
    ids = UUIDGenerator()
    logger = create_logger(log_stream) if log_stream is not None else None
    # 固定数据库与锁文件的共同路径，避免宿主切换工作目录后两者指向不同位置。
    path = Path(path).resolve()
    work = partial(SQLiteUnitOfWork, path, clock=clock, ids=ids, logger=logger)
    return AgentRuntime(
        work, executor, clock=clock, ids=ids, control_timeout=control_timeout,
        logger=logger, verifier=verifier, claim_session=partial(claim_session, path),
    )
