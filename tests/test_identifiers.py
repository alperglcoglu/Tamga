"""One test per identifier normalization rule (see the table in tamga.core.identifiers).

Vendor prefixes and placeholder letters are never passed as literals: they are declared by
a fake platform package and read through ``PackageInfo.identifier_rules()``.
"""

from __future__ import annotations

import pytest

from tamga.core.enums import MatchKind, MatchTier
from tamga.core.identifiers import (
    INDEX_UNVERIFIED_WARNING,
    NO_RULES,
    AliasRule,
    AliasTable,
    IdentifierAlias,
    IdentifierRules,
    match_identifier,
    match_tier,
    normalize,
    strip_prefix,
)
from tamga.core.lookup_policy import resolve_register_name
from tamga.core.platform_package import PlatformManifest
from tamga.core.provenance import DerivedProvenance
from tests.factories import FAKE_PLACEHOLDERS, FAKE_VENDOR_PREFIXES, header_prov, manifest, user_prov


def package_rules(prefixes: list[str] | None = None, placeholders: list[str] | None = None) -> IdentifierRules:
    """Rules of a fake package declaring the given conventions in its platform.yaml."""
    data = manifest(vendor_prefixes=prefixes, placeholder_tokens=placeholders)
    return PlatformManifest.model_validate(data).package.identifier_rules()


VENDOR = package_rules(prefixes=FAKE_VENDOR_PREFIXES)
PLACEHOLDER = package_rules(placeholders=FAKE_PLACEHOLDERS)
BOTH = package_rules(prefixes=FAKE_VENDOR_PREFIXES, placeholders=FAKE_PLACEHOLDERS)


def test_rules_come_from_the_package_manifest() -> None:
    assert VENDOR.vendor_prefixes == tuple(FAKE_VENDOR_PREFIXES)
    assert PLACEHOLDER.placeholder_tokens == tuple(FAKE_PLACEHOLDERS)


def test_package_without_conventions_has_no_rules() -> None:
    assert package_rules() == NO_RULES


@pytest.mark.parametrize("raw", ["GPIOA_MODER", "GPIOA.MODER", "gpioa->MODER", "gpioa_moder", " GPIOA::MODER "])
def test_rule1_separator_and_case_forms_share_one_key(raw: str) -> None:
    assert normalize(raw).key == "GPIOA_MODER"


@pytest.mark.parametrize("other", ["GPIOA.MODER", "gpioa->MODER", "gpioa_moder"])
def test_rule1_variants_match_as_normalized_not_exact(other: str) -> None:
    assert match_tier("GPIOA_MODER", other) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule1_identical_text_is_exact() -> None:
    assert match_tier("GPIOA_MODER", "GPIOA_MODER") is MatchTier.EXACT_IDENTIFIER


def test_rule2_package_prefix_strips_to_normalized_never_exact() -> None:
    assert match_tier("FAKEREG_CTRL0", "CTRL0", VENDOR) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier("CTRL0", "FAKEBITM_CTRL0", VENDOR) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier("FAKEBITP_CTRL0", "FAKEREG_CTRL0", VENDOR) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule2_core_strips_nothing_without_package_rules() -> None:
    """Rule 2: without a package-declared prefix, ``FAKEREG_CTRL0`` is never treated as ``CTRL0``.

    Originally asserted "no match at all". Rule 6 (reverse partial) now makes ``CTRL0`` a
    token-boundary partial, so the rule is asserted at the same strength by pinning the exact
    tier and kind (not normalized, not prefix_stripped) and by checking that a register lookup
    still returns no result for it (see also tests/test_lookup_policy.py).
    """
    assert strip_prefix(normalize("FAKEREG_CTRL0"), NO_RULES.vendor_prefixes) is None

    without_rule = match_identifier("FAKEREG_CTRL0", "CTRL0")
    assert without_rule is not None
    assert (without_rule.tier, without_rule.kind) == (MatchTier.PARTIAL_IDENTIFIER, MatchKind.PARTIAL_REVERSE)
    assert resolve_register_name("FAKEREG_CTRL0", ["CTRL0"]).results == []

    # Contrast: only the package rule turns it into an identity (normalized) match.
    with_rule = match_identifier("FAKEREG_CTRL0", "CTRL0", VENDOR)
    assert with_rule is not None
    assert (with_rule.tier, with_rule.kind) == (MatchTier.NORMALIZED_IDENTIFIER, MatchKind.PREFIX_STRIPPED)
    assert [r.name for r in resolve_register_name("FAKEREG_CTRL0", ["CTRL0"], VENDOR).results] == ["CTRL0"]

    # A prefix another package might use is not stripped either.
    other = match_identifier("REG_CTRL0", "CTRL0", VENDOR)
    assert other is not None
    assert (other.tier, other.kind) == (MatchTier.PARTIAL_IDENTIFIER, MatchKind.PARTIAL_REVERSE)
    assert resolve_register_name("REG_CTRL0", ["CTRL0"], VENDOR).results == []


def test_rule2_longest_package_prefix_wins() -> None:
    rules = package_rules(prefixes=["FAKE_", "FAKE_BLK_"])
    stripped = strip_prefix(normalize("FAKE_BLK_CTRL"), rules.vendor_prefixes)
    assert stripped is not None and stripped.key == "CTRL"


def test_rule2_prefix_is_never_the_whole_name() -> None:
    rules = package_rules(prefixes=["FAKEREG"])
    assert strip_prefix(normalize("FAKEREG"), rules.vendor_prefixes) is None


def test_rule2_invalid_prefix_rejected_by_package_schema() -> None:
    with pytest.raises(ValueError):
        package_rules(prefixes=["BAD PREFIX"])


@pytest.mark.parametrize(
    ("a", "b"), [("ECAP1", "ECAP"), ("ECAP", "ECAP1"), ("ECAP1_CTL", "ECAP_CTL"), ("ECAP1", "ECAP2")]
)
def test_rule3_indices_are_never_dropped(a: str, b: str) -> None:
    assert normalize(a).key != normalize(b).key
    assert match_tier(a, b, BOTH) is None


@pytest.mark.parametrize("candidate", ["GPIOA_MODER", "gpiob->MODER", "GPIO1.MODER"])
def test_rule4_placeholder_matches_as_pattern(candidate: str) -> None:
    assert match_tier("GPIOx_MODER", candidate, PLACEHOLDER) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier(candidate, "GPIOx_MODER", PLACEHOLDER) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule4_no_placeholders_without_package_rules() -> None:
    assert normalize("GPIOx_MODER").pattern is None
    assert match_tier("GPIOx_MODER", "GPIOA_MODER") is None


def test_rule4_placeholder_does_not_overmatch() -> None:
    assert match_tier("GPIOx_MODER", "GPIOA_ODR", PLACEHOLDER) is None
    assert match_tier("GPIOx_MODER", "GPIO_MODER", PLACEHOLDER) is None


def test_rule4_lowercase_names_are_not_placeholders() -> None:
    n = normalize("gpiox_moder", PLACEHOLDER.placeholder_tokens)
    assert n.pattern is None
    assert n.key == "GPIOX_MODER"


def test_rule4_multiple_placeholders() -> None:
    assert normalize("TIMx_CCRy", PLACEHOLDER.placeholder_tokens).key == "TIM{x}_CCR{y}"
    assert match_tier("TIMx_CCRy", "TIM3_CCR2", PLACEHOLDER) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule4_placeholder_combined_with_prefix() -> None:
    assert match_tier("FAKEREG_GPIOx_MODER", "GPIOC.MODER", BOTH) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule5_token_subsequence_is_partial() -> None:
    assert match_tier("MODER", "GPIOA_MODER") is MatchTier.PARTIAL_IDENTIFIER
    assert match_tier("ODE", "GPIOA_MODER") is None


def _kind(
    query: str, candidate: str, rules: IdentifierRules = NO_RULES, aliases: AliasTable | None = None
) -> MatchKind | None:
    m = match_identifier(query, candidate, rules, aliases or AliasTable())
    return None if m is None else m.kind


def test_match_kinds_of_earlier_rules() -> None:
    assert _kind("GPIOA_MODER", "GPIOA_MODER") is MatchKind.EXACT
    assert _kind("GPIOA_MODER", "gpioa.moder") is MatchKind.NORMALIZED
    assert _kind("FAKEREG_CTRL0", "CTRL0", VENDOR) is MatchKind.PREFIX_STRIPPED
    assert _kind("GPIOx_MODER", "GPIOA_MODER", PLACEHOLDER) is MatchKind.PATTERN
    assert _kind("MODER", "GPIOA_MODER") is MatchKind.PARTIAL_FORWARD


# --- rule 6: reverse partial on token boundaries -----------------------------------


@pytest.mark.parametrize(
    ("query", "candidate"),
    [("TIM2_CR1", "CR1"), ("TIM2_CR1", "TIM2"), ("gpioa.moder", "MODER"), ("FAKE_BLK_CTRL_EN", "BLK_CTRL")],
)
def test_rule6_candidate_equal_to_query_token_run_is_reverse_partial(query: str, candidate: str) -> None:
    m = match_identifier(query, candidate)
    assert m is not None
    assert (m.tier, m.kind) == (MatchTier.PARTIAL_IDENTIFIER, MatchKind.PARTIAL_REVERSE)


@pytest.mark.parametrize("candidate", ["CR", "SR", "R1", "CR12", "SCR1", "CRC", "TIM", "IM2_CR1", "TIM2_C"])
def test_rule6_short_names_inside_tokens_do_not_match(candidate: str) -> None:
    assert match_identifier("TIM2_CR1", candidate) is None


def test_rule6_short_query_noise() -> None:
    # Short names only match whole tokens, in either direction.
    candidates = ["USART_SR", "USART_ISR", "SRR", "SR1", "ADC_CR", "CRC_DR", "SCR", "CR"]
    forward = [c for c in candidates if _kind("SR", c) is MatchKind.PARTIAL_FORWARD]
    assert forward == ["USART_SR"]
    reverse_hits = [c for c in candidates if _kind("ADC_CR_EN", c) is MatchKind.PARTIAL_REVERSE]
    assert reverse_hits == ["ADC_CR", "CR"]


def test_rule6_reverse_ranks_below_forward() -> None:
    from tamga.core.enums import MATCH_KIND_SUBRANK

    assert MATCH_KIND_SUBRANK[MatchKind.PARTIAL_FORWARD] > MATCH_KIND_SUBRANK[MatchKind.PARTIAL_REVERSE]


# --- rule 7: bracket index without alias ---------------------------------------------


@pytest.mark.parametrize("candidate", ["ECAP1", "ECAP0", "ECAP2", "ecap_1", "ECAP.1"])
def test_rule7_bracket_index_is_only_partial_with_warning(candidate: str) -> None:
    for q, c in (("ECAP[1]", candidate), (candidate, "ECAP[1]")):
        m = match_identifier(q, c)
        assert m is not None, (q, c)
        assert (m.tier, m.kind) == (MatchTier.PARTIAL_IDENTIFIER, MatchKind.INDEX_UNVERIFIED)
        assert m.warning == INDEX_UNVERIFIED_WARNING


@pytest.mark.parametrize("candidate", ["ECAP3", "ECAP", "ECAP11", "EPWM1", "ECAP[2]"])
def test_rule7_unrelated_indices_do_not_match(candidate: str) -> None:
    assert match_identifier("ECAP[1]", candidate) is None


def test_rule7_bracket_index_keeps_its_brackets_in_the_key() -> None:
    assert normalize("ecap[1].ECCTL").key == "ECAP[1]_ECCTL"
    assert _kind("ECAP[1]_ECCTL", "ecap[1].ecctl") is MatchKind.NORMALIZED
    assert _kind("ECAP[1]_ECCTL", "ECAP1_ECCTL") is MatchKind.INDEX_UNVERIFIED


# --- rule 8: source-defined alias -----------------------------------------------------


def _svd_alias(alias: str = "ECAP[1]", canonical: str = "ECAP1") -> IdentifierAlias:
    return IdentifierAlias(
        alias=alias,
        canonical=canonical,
        rule=AliasRule.SVD_DIM_EXPANSION,
        provenance=DerivedProvenance(rule="dim/dimIndex expansion", based_on=[header_prov(7, "svd/fake.h")]),
    )


def test_rule8_source_alias_makes_bracket_index_equivalent() -> None:
    table = AliasTable([_svd_alias()])
    for q, c in (("ECAP[1]", "ECAP1"), ("ecap1", "ECAP[1]")):
        m = match_identifier(q, c, NO_RULES, table)
        assert m is not None
        assert (m.tier, m.kind) == (MatchTier.NORMALIZED_IDENTIFIER, MatchKind.ALIAS)
        assert m.alias is not None and m.alias.rule is AliasRule.SVD_DIM_EXPANSION
        assert m.warning is None


def test_rule8_alias_does_not_spread_to_neighbour_indices() -> None:
    table = AliasTable([_svd_alias()])
    assert _kind("ECAP[1]", "ECAP2", aliases=table) is MatchKind.INDEX_UNVERIFIED


def test_rule8_alias_requires_document_provenance() -> None:
    with pytest.raises(ValueError, match="source document"):
        IdentifierAlias(alias="ECAP[1]", canonical="ECAP1", rule=AliasRule.SOURCE_DECLARED, provenance=user_prov())
    with pytest.raises(ValueError, match="differ"):
        _svd_alias("ECAP1", "ECAP1")
