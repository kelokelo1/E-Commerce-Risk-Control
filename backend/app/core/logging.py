"""结构化日志：JSON 行，带 traceId，敏感字段自动脱敏。"""
from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from typing import Any

from app.core.config import settings

trace_id_var: ContextVar[str | None] = ContextVar("trace_id", default=None)

_SENSITIVE = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization|otp|code)", re.I)


def set_trace_id(trace_id: str | None) -> None:
    trace_id_var.set(trace_id)


def get_trace_id() -> str | None:
    return trace_id_var.get()


def _scrub(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "***"
    if isinstance(value, dict):
        return {
            k: ("***" if _SENSITIVE.search(str(k)) else _scrub(v, depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(v, depth + 1) for v in value[:50]]
    if isinstance(value, str) and len(value) > 2000:
        return value[:2000] + "...(truncated)"
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        tid = trace_id_var.get()
        if tid:
            payload["traceId"] = tid
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(_scrub(extra))
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(settings.log_level.upper())
    for noisy in ("uvicorn.access", "aiokafka", "neo4j"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log(level: int, msg: str, **fields: Any) -> None:
    logging.getLogger("risk").log(level, msg, extra={"extra_fields": fields})
