"""Hook contract: events, decisions, the Hook protocol and the combination rule.

Layer: core. Hook implementations arrive in Phase 4 under ``tamga.hooks``.

Event groups and where they can fire:

* **Server-side events** (``before_tool_call`` … ``after_memory_profile``) are raised by the
  Tamga MCP server itself, so they fire in every mode: a third-party MCP client (e.g. Claude
  Code over stdio), the future Streamable HTTP transport and Tamga's own runner.
* **Client-side events** (``before_task`` … ``before_response``) concern the agent's own
  loop. The MCP server cannot observe them; they fire only in Tamga's own runner (Phase 8)
  or through a client hook adapter that forwards the client's hook events (e.g. a Claude
  Code hook script calling Tamga).

Decisions combine by "most restrictive wins": BLOCK > REQUIRE_APPROVAL > WARN > CONTINUE.
``REQUIRE_APPROVAL`` degrades to ``BLOCK`` when the client has no approval mechanism. A
*critical* hook that fails (exception/timeout) always yields BLOCK; an *informational*
hook failure follows the configured policy.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import Field

from tamga.core.base import TamgaModel
from tamga.core.provenance import Provenance


class HookEvent(StrEnum):
    """All hook events."""

    BEFORE_TOOL_CALL = "before_tool_call"
    AFTER_TOOL_CALL = "after_tool_call"
    BEFORE_COMPILE = "before_compile"
    AFTER_COMPILE = "after_compile"
    BEFORE_STATIC_ANALYSIS = "before_static_analysis"
    AFTER_STATIC_ANALYSIS = "after_static_analysis"
    BEFORE_REGISTER_LOOKUP = "before_register_lookup"
    AFTER_MEMORY_PROFILE = "after_memory_profile"
    BEFORE_TASK = "before_task"
    AFTER_TASK = "after_task"
    BEFORE_CODE_GENERATION = "before_code_generation"
    AFTER_CODE_GENERATION = "after_code_generation"
    BEFORE_FILE_MODIFY = "before_file_modify"
    AFTER_FILE_MODIFY = "after_file_modify"
    BEFORE_RESPONSE = "before_response"


SERVER_EVENTS: frozenset[HookEvent] = frozenset(
    {
        HookEvent.BEFORE_TOOL_CALL,
        HookEvent.AFTER_TOOL_CALL,
        HookEvent.BEFORE_COMPILE,
        HookEvent.AFTER_COMPILE,
        HookEvent.BEFORE_STATIC_ANALYSIS,
        HookEvent.AFTER_STATIC_ANALYSIS,
        HookEvent.BEFORE_REGISTER_LOOKUP,
        HookEvent.AFTER_MEMORY_PROFILE,
    }
)
"""Raised by the MCP server; available in every run mode."""

CLIENT_EVENTS: frozenset[HookEvent] = frozenset(set(HookEvent) - SERVER_EVENTS)
"""Raised by Tamga's own runner or a client hook adapter only."""


class HookDecision(StrEnum):
    """Outcome of a hook."""

    CONTINUE = "CONTINUE"
    WARN = "WARN"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    BLOCK = "BLOCK"


DECISION_SEVERITY: dict[HookDecision, int] = {
    HookDecision.CONTINUE: 0,
    HookDecision.WARN: 1,
    HookDecision.REQUIRE_APPROVAL: 2,
    HookDecision.BLOCK: 3,
}


class HookClass(StrEnum):
    """Criticality of a hook; decides what a hook failure means."""

    CRITICAL = "critical"
    INFORMATIONAL = "informational"


class InformationalFailurePolicy(StrEnum):
    """What a failing informational hook turns into (configurable)."""

    CONTINUE = "continue"
    WARN = "warn"
    BLOCK = "block"


class HookPermission(StrEnum):
    """Capabilities a hook may request."""

    READ_SOURCES = "read_sources"
    READ_WORKSPACE = "read_workspace"
    WRITE_WORKSPACE = "write_workspace"
    RUN_SUBPROCESS = "run_subprocess"
    NETWORK = "network"


class HookEvidence(TamgaModel):
    """Evidence supporting a decision (e.g. the unsourced value and where it appeared)."""

    description: str
    provenance: Provenance | None = None


class HookResult(TamgaModel):
    """Decision of one hook (or the combined decision of several)."""

    decision: HookDecision
    message: str = ""
    evidence: list[HookEvidence] = Field(default_factory=list)
    hook_ids: list[str] = Field(default_factory=list)


class HookContext(TamgaModel):
    """Input given to a hook."""

    event: HookEvent
    call_id: str
    timestamp: datetime
    tool_name: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    client_supports_approval: bool = False


@runtime_checkable
class Hook(Protocol):
    """A hook implementation."""

    id: str
    events: frozenset[HookEvent]
    priority: int
    """Lower runs first; ordering never changes the combined decision."""
    hook_class: HookClass
    timeout_s: float
    permissions: frozenset[HookPermission]

    def run(self, context: HookContext) -> HookResult:
        """Evaluate the event and return a decision with message and evidence."""
        ...


def combine_results(results: Sequence[HookResult]) -> HookResult:
    """Combine decisions: the most restrictive wins; messages and evidence are kept."""
    if not results:
        return HookResult(decision=HookDecision.CONTINUE)
    top = max(results, key=lambda r: DECISION_SEVERITY[r.decision]).decision
    return HookResult(
        decision=top,
        message="\n".join(r.message for r in results if r.message and r.decision is not HookDecision.CONTINUE),
        evidence=[e for r in results for e in r.evidence],
        hook_ids=[i for r in results for i in r.hook_ids],
    )


def resolve_approval(result: HookResult, client_supports_approval: bool) -> HookResult:
    """Downgrade REQUIRE_APPROVAL to BLOCK when the client cannot ask the user."""
    if result.decision is HookDecision.REQUIRE_APPROVAL and not client_supports_approval:
        return result.model_copy(
            update={
                "decision": HookDecision.BLOCK,
                "message": result.message or "approval not supported",
            }
        )
    return result


def failure_result(hook_id: str, hook_class: HookClass, policy: InformationalFailurePolicy, error: str) -> HookResult:
    """Decision for a hook that raised or timed out (critical → BLOCK, fixed)."""
    if hook_class is HookClass.CRITICAL:
        decision = HookDecision.BLOCK
    else:
        decision = {
            InformationalFailurePolicy.CONTINUE: HookDecision.CONTINUE,
            InformationalFailurePolicy.WARN: HookDecision.WARN,
            InformationalFailurePolicy.BLOCK: HookDecision.BLOCK,
        }[policy]
    return HookResult(decision=decision, message=f"hook {hook_id} failed: {error}", hook_ids=[hook_id])
