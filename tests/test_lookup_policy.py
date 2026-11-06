"""Register name resolution: no false positives for registers that do not exist.

Partial matches (forward, reverse, unverified index) name *other* registers. They are never
results; with no identity match they appear only as closest candidates beside
``REGISTER_NOT_FOUND``. All names are fake.
"""

from __future__ import annotations

import pytest

from tamga.core.enums import MatchKind
from tamga.core.errors import ErrorCode
from tamga.core.identifiers import AliasRule, AliasTable, IdentifierAlias, IdentifierRules
from tamga.core.lookup_policy import RESULT_KINDS, resolve_register_name
from tamga.core.provenance import DerivedProvenance
from tamga.tools.models import register_not_found_error
from tests.factories import header_prov

KNOWN = [
    "FAKE_CTRL",
    "FAKE_CTRL_EN",
    "CTRL0",
    "TIM2_CR1",
    "CR1",
    "CR",
    "SR",
    "USART_SR",
    "ECAP1",
    "ECAP2",
    "GPIOA_MODER",
    "GPIOB_MODER",
]
RULES = IdentifierRules(vendor_prefixes=("FAKEREG_",), placeholder_tokens=("x",))


@pytest.mark.parametrize(
    "query",
    [
        "FAKE_CTRL_EN_MODE",  # reverse partials: FAKE_CTRL, FAKE_CTRL_EN
        "TIM2_CR1_CEN",  # reverse partials: TIM2_CR1, CR1
        "TIM3_CR1",  # reverse partial: CR1 (short name inside a longer query)
        "USART2_SR",  # reverse partial: SR
        "MODER",  # forward partials: GPIOA_MODER, GPIOB_MODER
        "ECAP[1]",  # unverified index: ECAP1, ECAP2
        "REG_CTRL0",  # undeclared prefix: reverse partial CTRL0
        "NO_SUCH_REGISTER",  # nothing at all
    ],
)
def test_no_false_positive_for_nonexistent_register(query: str) -> None:
    res = resolve_register_name(query, KNOWN, RULES)
    assert not res.found
    assert res.results == []
    assert all(c.match.kind not in RESULT_KINDS for c in res.closest)

    err = register_not_found_error(query, res.closest)
    assert err.code is ErrorCode.REGISTER_NOT_FOUND
    assert err.details["closest_candidates"] == [
        {"name": c.name, "match_kind": c.match.kind.value} for c in res.closest
    ]


def test_reverse_partials_are_candidates_in_order() -> None:
    res = resolve_register_name("FAKE_CTRL_EN_MODE", KNOWN, RULES)
    assert [(c.name, c.match.kind) for c in res.closest] == [
        ("FAKE_CTRL", MatchKind.PARTIAL_REVERSE),
        ("FAKE_CTRL_EN", MatchKind.PARTIAL_REVERSE),
    ]


def test_candidates_ordered_forward_then_reverse_then_index() -> None:
    res = resolve_register_name("ECAP[1]_CTL", ["ECAP1_CTL", "CTL", "ECAP[1]_CTL_X"])
    assert not res.found
    assert [(c.name, c.match.kind) for c in res.closest] == [
        ("ECAP[1]_CTL_X", MatchKind.PARTIAL_FORWARD),
        ("CTL", MatchKind.PARTIAL_REVERSE),
        ("ECAP1_CTL", MatchKind.INDEX_UNVERIFIED),
    ]


def test_short_names_are_not_candidates_unless_whole_tokens() -> None:
    res = resolve_register_name("USART2_ISR", KNOWN, RULES)
    assert res.closest == []
    res2 = resolve_register_name("USART2_SR", KNOWN, RULES)
    assert [c.name for c in res2.closest] == ["SR"]


def test_candidates_are_capped() -> None:
    names = [f"BLK{i}_CTRL" for i in range(20)]
    assert len(resolve_register_name("CTRL", names, max_candidates=3).closest) == 3


def test_identity_match_wins_and_suppresses_candidates() -> None:
    res = resolve_register_name("tim2.cr1", KNOWN, RULES)
    assert [(r.name, r.match.kind) for r in res.results] == [("TIM2_CR1", MatchKind.NORMALIZED)]
    assert res.closest == []


def test_prefix_and_pattern_and_alias_are_results() -> None:
    assert [r.name for r in resolve_register_name("FAKEREG_CTRL0", KNOWN, RULES).results] == ["CTRL0"]
    assert [r.name for r in resolve_register_name("GPIOx_MODER", KNOWN, RULES).results] == [
        "GPIOA_MODER",
        "GPIOB_MODER",
    ]
    alias = IdentifierAlias(
        alias="ECAP[1]",
        canonical="ECAP1",
        rule=AliasRule.SVD_DIM_EXPANSION,
        provenance=DerivedProvenance(rule="dim/dimIndex expansion", based_on=[header_prov(3, "svd/fake.h")]),
    )
    res = resolve_register_name("ECAP[1]", KNOWN, RULES, AliasTable([alias]))
    assert [(r.name, r.match.kind) for r in res.results] == [("ECAP1", MatchKind.ALIAS)]
    assert res.closest == []
