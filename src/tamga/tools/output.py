"""Turn a result envelope into the MCP tool result: size limit, paging, profile shaping, session record.

Layer: tools. Every tool body returns a :class:`~tamga.core.envelope.ResultEnvelope`; :func:`finish`:

1. **Size limit** (``limits.max_output_bytes``): items are kept from the start while the rendered result
   fits. The rest is cut: ``truncated=true`` and an ``OUTPUT_TOO_LARGE`` warning; tools that accept a
   cursor (``doc_search``) also get ``next_cursor`` (``"o:<offset>"``). If not even one item fits, the
   result is an ``OUTPUT_TOO_LARGE`` error.
2. **Profile** (``docs/tool_profiles.md``): in ``compact`` every provenance becomes its one-line form
   (``format_provenance``); in ``standard``/``full`` it stays structured. Provenance is never dropped.
3. **Session record**: one JSON line per call in ``<session>/calls.jsonl`` (tool, arguments, status,
   warnings, every provenance in one-line form). Phase 4 hooks read this file.

The MCP result carries the payload twice, as JSON text and as ``structuredContent``; ``isError`` is set for
error envelopes (the payload still holds the code and the hint).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from mcp.types import CallToolResult, TextContent
from pydantic import TypeAdapter

from tamga.core.enums import Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning, ProvenancedItem, ResultEnvelope
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.provenance import Provenance, format_provenance
from tamga.core.structured_log import LogEvent, current_call_id, log_event
from tamga.core.tool_names import ToolName
from tamga.tools.context import ToolContext

_PROV: TypeAdapter[Provenance] = TypeAdapter(Provenance)
CURSOR_PREFIX = "o:"


def parse_cursor(cursor: str | None) -> int:
    """Offset encoded in a cursor (0 when absent); raises ``ValueError`` for a foreign cursor."""
    if cursor is None:
        return 0
    if not cursor.startswith(CURSOR_PREFIX) or not cursor[len(CURSOR_PREFIX) :].isdigit():
        raise ValueError(f"invalid cursor {cursor!r}")
    return int(cursor[len(CURSOR_PREFIX) :])


def _shorten(node: Any) -> Any:
    """Replace every structured provenance below ``node`` by its one-line form."""
    if isinstance(node, list):
        return [_shorten(n) for n in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, dict) and "origin" in value and key in ("provenance", "supersedes_provenance"):
            out[key] = format_provenance(_PROV.validate_python(value))
        elif key == "provenance" and isinstance(value, list):
            out[key] = [format_provenance(_PROV.validate_python(v)) for v in value]
        else:
            out[key] = _shorten(value)
    return out


def render(envelope: ResultEnvelope[Any], profile: Profile) -> dict[str, Any]:
    """JSON payload of ``envelope`` in ``profile``."""
    data = envelope.model_dump(mode="json")
    return _shorten(data) if profile is Profile.COMPACT else data


def _size(data: dict[str, Any]) -> int:
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _fit(
    envelope: ResultEnvelope[Any], profile: Profile, max_bytes: int, offset: int, pageable: bool
) -> ResultEnvelope[Any]:
    if _size(render(envelope, profile)) <= max_bytes:
        return envelope
    items: list[ProvenancedItem] = list(envelope.items)
    keep = len(items)
    while keep > 0:
        keep -= 1
        trial = envelope.model_copy(update={"items": items[:keep]})
        if _size(render(trial, profile)) + 512 <= max_bytes:
            break
    if keep == 0:
        error = ToolError.of(
            ErrorCode.OUTPUT_TOO_LARGE,
            f"a single result item exceeds limits.max_output_bytes ({max_bytes} bytes)",
        )
        return ResultEnvelope[Any].failure(error, profile)
    warning = EnvelopeWarning(
        code=ErrorCode.OUTPUT_TOO_LARGE,
        message=f"output cut to {keep} of {len(items)} item(s) to stay under {max_bytes} bytes"
        + ("; continue with next_cursor" if pageable else "; narrow the request"),
    )
    return envelope.model_copy(
        update={
            "items": items[:keep],
            "truncated": True,
            "next_cursor": f"{CURSOR_PREFIX}{offset + keep}" if pageable else None,
            "warnings": [*envelope.warnings, warning],
        }
    )


def _record(ctx: ToolContext, tool: ToolName, arguments: dict[str, Any], envelope: ResultEnvelope[Any]) -> None:
    item_provs: list[str] = []
    for item in envelope.items:
        line = format_provenance(item.provenance)
        if line not in item_provs:
            item_provs.append(line)
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "call_id": current_call_id(),
        "tool": tool.value,
        "arguments": arguments,
        "status": envelope.status.value,
        "confidence": envelope.confidence.value,
        "profile": envelope.profile.value,
        "truncated": envelope.truncated,
        "error": envelope.error.code.value if envelope.error else None,
        "warnings": [w.code.value for w in envelope.warnings],
        "provenance": [format_provenance(p) for p in envelope.provenance],
        "item_provenance": item_provs,
    }
    try:
        ctx.session_dir.mkdir(parents=True, exist_ok=True)
        with (ctx.session_dir / "calls.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:  # recording must never break a tool call
        log_event(LogEvent.ERROR, "session record not written", level=logging.WARNING, detail=str(exc))


def finish(
    ctx: ToolContext,
    tool: ToolName,
    arguments: dict[str, Any],
    envelope: ResultEnvelope[Any],
    *,
    offset: int = 0,
    pageable: bool = False,
) -> CallToolResult:
    """Apply the size limit and profile, record the call and wrap it as an MCP result."""
    profile = envelope.profile
    envelope = _fit(envelope, profile, ctx.config.limits.max_output_bytes, offset, pageable)
    _record(ctx, tool, arguments, envelope)
    log_event(LogEvent.TOOL_CALL, "tool call", tool=tool.value, status=envelope.status.value)
    payload = render(envelope, profile)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=1))],
        structured_content=payload,
        is_error=envelope.status is ResultStatus.ERROR,
    )
