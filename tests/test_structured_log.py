"""Tests of structured JSON logging and call-id correlation."""

from __future__ import annotations

import json
import logging

import pytest

from tamga.constants import LOGGER_NAME
from tamga.core.structured_log import JsonFormatter, LogEvent, call_scope, current_call_id, log_event, log_source_access


def test_events_carry_call_id(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with call_scope("fakecall") as cid:
        assert current_call_id() == cid == "fakecall"
        log_event(LogEvent.TOOL_CALL, "called", tool="register_lookup")
        log_source_access("docs/fake.pdf", pdf_pages=(1, 2))
    assert current_call_id() is None
    lines = [json.loads(JsonFormatter().format(r)) for r in caplog.records]
    assert [line["event"] for line in lines] == ["tool_call", "source_access"]
    assert all(line["call_id"] == "fakecall" for line in lines)
    assert lines[1]["file"] == "docs/fake.pdf"
