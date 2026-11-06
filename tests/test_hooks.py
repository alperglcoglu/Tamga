"""Tests of the hook combination rule, approval fallback and failure policy."""

from __future__ import annotations

import pytest

from tamga.core.hooks import (
    CLIENT_EVENTS,
    SERVER_EVENTS,
    HookClass,
    HookDecision,
    HookEvent,
    HookResult,
    InformationalFailurePolicy,
    combine_results,
    failure_result,
    resolve_approval,
)

D = HookDecision


def r(decision: HookDecision, hook_id: str = "h") -> HookResult:
    """Fake hook result."""
    return HookResult(decision=decision, message=f"{hook_id}:{decision.value}", hook_ids=[hook_id])


@pytest.mark.parametrize(
    ("decisions", "expected"),
    [
        ([], D.CONTINUE),
        ([D.CONTINUE, D.CONTINUE], D.CONTINUE),
        ([D.CONTINUE, D.WARN], D.WARN),
        ([D.WARN, D.REQUIRE_APPROVAL, D.CONTINUE], D.REQUIRE_APPROVAL),
        ([D.REQUIRE_APPROVAL, D.BLOCK, D.WARN], D.BLOCK),
        ([D.BLOCK, D.CONTINUE], D.BLOCK),
    ],
)
def test_most_restrictive_wins(decisions: list[HookDecision], expected: HookDecision) -> None:
    assert combine_results([r(d, f"h{i}") for i, d in enumerate(decisions)]).decision is expected


def test_combination_is_order_independent() -> None:
    items = [r(D.WARN, "a"), r(D.BLOCK, "b"), r(D.CONTINUE, "c")]
    assert combine_results(items).decision is combine_results(list(reversed(items))).decision


def test_combined_keeps_messages_and_ids() -> None:
    c = combine_results([r(D.WARN, "a"), r(D.BLOCK, "b")])
    assert c.hook_ids == ["a", "b"]
    assert "a:WARN" in c.message and "b:BLOCK" in c.message


def test_require_approval_falls_back_to_block() -> None:
    assert resolve_approval(r(D.REQUIRE_APPROVAL), client_supports_approval=False).decision is D.BLOCK
    assert resolve_approval(r(D.REQUIRE_APPROVAL), client_supports_approval=True).decision is D.REQUIRE_APPROVAL


def test_critical_failure_is_always_block() -> None:
    for policy in InformationalFailurePolicy:
        assert failure_result("h", HookClass.CRITICAL, policy, "boom").decision is D.BLOCK


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        (InformationalFailurePolicy.CONTINUE, D.CONTINUE),
        (InformationalFailurePolicy.WARN, D.WARN),
        (InformationalFailurePolicy.BLOCK, D.BLOCK),
    ],
)
def test_informational_failure_follows_policy(policy: InformationalFailurePolicy, expected: HookDecision) -> None:
    assert failure_result("h", HookClass.INFORMATIONAL, policy, "boom").decision is expected


def test_event_groups_partition_all_events() -> None:
    assert set(HookEvent) == SERVER_EVENTS | CLIENT_EVENTS
    assert not SERVER_EVENTS & CLIENT_EVENTS
    assert HookEvent.BEFORE_RESPONSE in CLIENT_EVENTS
    assert HookEvent.BEFORE_COMPILE in SERVER_EVENTS
