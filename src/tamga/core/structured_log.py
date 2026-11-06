"""Structured JSON logging with call-id correlation.

Layer: core infrastructure. Emits one JSON object per line on the ``tamga`` logger. The
separately traceable event kinds are tool calls, errors, hook decisions and source
accesses (which file/page was read); all carry the current call id set via
:func:`call_scope`. Used by tools, hooks, the search layer and the config loader.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from tamga.constants import LOG_EXTRA_KEY, LOGGER_NAME

_call_id: ContextVar[str | None] = ContextVar(f"{LOG_EXTRA_KEY}_call_id", default=None)


class LogEvent(StrEnum):
    """Kinds of structured log events."""

    TOOL_CALL = "tool_call"
    ERROR = "error"
    HOOK_DECISION = "hook_decision"
    SOURCE_ACCESS = "source_access"
    CONFIG_CHECK = "config_check"


def new_call_id() -> str:
    """Return a fresh random call id."""
    return uuid.uuid4().hex


def current_call_id() -> str | None:
    """Return the call id of the current context, if any."""
    return _call_id.get()


@contextmanager
def call_scope(call_id: str | None = None) -> Iterator[str]:
    """Bind a call id to every log event emitted inside the ``with`` block."""
    cid = call_id or new_call_id()
    token = _call_id.set(cid)
    try:
        yield cid
    finally:
        _call_id.reset(token)


class JsonFormatter(logging.Formatter):
    """Format records as single-line JSON, merging the structured payload."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize ``record`` to JSON."""
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname.lower(),
            "message": record.getMessage(),
        }
        extra = getattr(record, LOG_EXTRA_KEY, None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload, default=str, ensure_ascii=False)


def get_logger() -> logging.Logger:
    """Return the product logger (handlers are configured by the application)."""
    return logging.getLogger(LOGGER_NAME)


def configure_json_logging(level: int = logging.INFO) -> logging.Logger:
    """Attach a JSON stderr handler to the product logger once and return it."""
    logger = get_logger()
    if not any(isinstance(h.formatter, JsonFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger


def log_event(event: LogEvent, message: str, level: int = logging.INFO, **fields: Any) -> None:
    """Emit a structured event correlated with the current call id."""
    data: dict[str, Any] = {"event": event.value, "call_id": current_call_id(), **fields}
    get_logger().log(level, message, extra={LOG_EXTRA_KEY: data})


def log_source_access(
    file: str, *, pdf_pages: tuple[int, int] | None = None, lines: tuple[int, int] | None = None
) -> None:
    """Record that a source file (and optionally which pages/lines) was read."""
    log_event(LogEvent.SOURCE_ACCESS, "source read", file=file, pdf_pages=pdf_pages, lines=lines)
