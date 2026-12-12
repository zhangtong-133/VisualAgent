"""每个 Runtime 使用独立的 JSON 日志流，避免改动宿主程序的日志配置。"""

import json
import logging
from datetime import UTC, datetime
from typing import TextIO

from visual_agent.domain.models import AgentEvent
from visual_agent.ports.logging import emit_log


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        details = getattr(record, "visual_agent", {})
        fields = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "module": record.module,
            "event_type": record.msg,
            "task_id": details.get("task_id"),
            "action_id": details.get("action_id"),
            "message": details.get("error_message") or record.getMessage(),
        }
        for key in ("event_id", "attempt", "duration_ms", "outcome", "error_code", "error_message"):
            if key in details:
                fields[key] = details[key]
        return json.dumps(fields, ensure_ascii=False, default=str)


def create_logger(stream: TextIO) -> logging.Logger:
    logger = logging.Logger("visual_agent", level=logging.INFO)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    return logger


def log_event(logger: logging.Logger, event: AgentEvent) -> None:
    # 只提取排查执行问题所需的字段，不把任务目标和动作输入输出写入日志。
    details = {
        key: event.payload[key]
        for key in ("attempt", "error_code", "error_message")
        if key in event.payload
    }
    emit_log(
        logger, event.event_type, stacklevel=2,
        event_id=event.event_id, task_id=event.task_id, action_id=event.action_id,
        **details,
    )
