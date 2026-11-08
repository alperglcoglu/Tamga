"""``doc_search``: cited document search over the Phase 2 index (FTS5 provider per package, fused).

Layer: tools. Results are ``cited`` document chunks; the match tier is a separate field and the
provenance holds document id, revision, PDF and printed page ranges, section and table/figure. The
filters are the CLI's. Text per profile: ``compact`` ≈200 characters, ``standard`` ≈600, ``full`` the whole
chunk; ``text_truncated`` says when it was shortened (page locators never change). Device restrictions of a
multi-device document arrive as ``DEVICE_SPECIFIC`` warnings (status stays ``ok``). Paging: ``limit`` items
per page, ``cursor`` from ``next_cursor``. With no result for an identifier query, the closest identifiers
are listed in a warning — as suggestions, never as results.
"""

from __future__ import annotations

from tamga.core.enums import Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError, WarningCode
from tamga.core.tool_names import ToolName
from tamga.platform.search_service import search_packages
from tamga.tools.context import ToolContext
from tamga.tools.models import DocSearchInput, DocSearchItem, DocSearchOutput
from tamga.tools.output import CURSOR_PREFIX, parse_cursor

TEXT_LIMITS: dict[Profile, int | None] = {Profile.COMPACT: 200, Profile.STANDARD: 600, Profile.FULL: None}


def _clip(text: str | None, limit: int | None) -> tuple[str | None, bool]:
    if text is None:
        return None, False
    flat = " ".join(text.split()) if limit is not None else text
    if limit is None or len(flat) <= limit:
        return flat, False
    return flat[:limit].rstrip() + " …", True


def doc_search(ctx: ToolContext, params: DocSearchInput) -> tuple[DocSearchOutput, int]:
    """Search; returns the envelope and the page offset (for :func:`tamga.tools.output.finish`)."""
    profile = ctx.profile(params.profile)
    try:
        offset = parse_cursor(params.cursor)
    except ValueError as exc:
        return DocSearchOutput.failure(ToolError.of(ErrorCode.INVALID_ARGUMENT, str(exc)), profile), 0
    page = params.limit or ctx.config.search.default_limit
    packages = [d.package for d in ctx.packages]
    if not packages:
        problems = "; ".join(p.render() for p in ctx.problems_for(ToolName.DOC_SEARCH)) or "none"
        error = ToolError.of(
            ErrorCode.SEARCH_UNAVAILABLE,
            "no platform package is loaded",
            hint=f"Startup problems: {problems}. Fix the project config, then restart the server.",
        )
        return DocSearchOutput.failure(error, profile), offset
    outcome = search_packages(packages, params.query, params.filters, offset + page + 1, profile)
    env = outcome.envelope
    if env.status is ResultStatus.ERROR:
        assert env.error is not None
        return DocSearchOutput.failure(env.error, profile), offset
    window = env.items[offset : offset + page]
    more = len(env.items) > offset + page
    limit = TEXT_LIMITS[profile]
    items: list[DocSearchItem] = []
    for r in window:
        text, cut = _clip(outcome.excerpts.get(r.chunk_id), limit)
        data = r.model_dump()
        if profile is Profile.COMPACT:
            data.update(found_by=data["found_by"][:1], ranking_notes=[], fusion_score=None)
        items.append(DocSearchItem.model_validate({**data, "text": text, "text_truncated": cut}))
    shown = {i.chunk_id for i in items}
    warnings = [w for w in env.warnings if w.code is not WarningCode.DEVICE_SPECIFIC or w.component in shown]
    if not env.items and outcome.closest:
        listed = ", ".join(f"{c.name} ({c.reason})" for c in outcome.closest)
        warnings.append(
            EnvelopeWarning(
                code=ErrorCode.REGISTER_NOT_FOUND,
                message=f"no document mentions {params.query!r}; closest identifiers (not results): {listed}",
            )
        )
    provenance = list(env.provenance)
    result = DocSearchOutput(
        status=env.status,
        confidence=env.confidence,
        profile=profile,
        items=items,
        truncated=more,
        next_cursor=f"{CURSOR_PREFIX}{offset + page}" if more else None,
        warnings=warnings,
        provenance=provenance,
    )
    return result, offset
