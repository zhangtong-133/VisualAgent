"""调度和持久化共用的日志写入边界。"""

import logging


def emit_log(
    logger: logging.Logger | None, event_type: str, *,
    level: int = logging.INFO, stacklevel: int = 1, **fields: object,
) -> None:
    if logger is None:
        return
    try:
        # 宿主可能已在 LogRecord 中定义 task_id 等同名字段，业务数据单独存放。
        logger.log(level, event_type, extra={"visual_agent": fields}, stacklevel=stacklevel + 1)
    except Exception:
        # 宿主的日志工厂或处理器可能抛错。动作或事务已经生效，仍须继续调度和确认。
        return
