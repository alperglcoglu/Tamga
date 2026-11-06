"""One test per identifier normalization rule (see the table in tamga.core.identifiers)."""

from __future__ import annotations

import pytest

from tamga.core.enums import MatchTier
from tamga.core.identifiers import match_tier, normalize, strip_prefix

PLACEHOLDERS = ("x", "n", "y")


@pytest.mark.parametrize("raw", ["GPIOA_MODER", "GPIOA.MODER", "gpioa->MODER", "gpioa_moder", " GPIOA::MODER "])
def test_rule1_separator_and_case_forms_share_one_key(raw: str) -> None:
    assert normalize(raw).key == "GPIOA_MODER"


@pytest.mark.parametrize("other", ["GPIOA.MODER", "gpioa->MODER", "gpioa_moder"])
def test_rule1_variants_match_as_normalized_not_exact(other: str) -> None:
    assert match_tier("GPIOA_MODER", other) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule1_identical_text_is_exact() -> None:
    assert match_tier("GPIOA_MODER", "GPIOA_MODER") is MatchTier.EXACT_IDENTIFIER


def test_rule2_declared_vendor_prefix_strips_to_normalized() -> None:
    prefixes = ["FAKEREG_", "FAKEBITM_"]
    assert match_tier("FAKEREG_CTRL0", "CTRL0", vendor_prefixes=prefixes) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier("CTRL0", "FAKEBITM_CTRL0", vendor_prefixes=prefixes) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier("FAKEREG_CTRL0", "CTRL0", vendor_prefixes=prefixes) is not MatchTier.EXACT_IDENTIFIER


def test_rule2_core_embeds_no_prefix_list() -> None:
    ident = normalize("REG_CTRL0")
    assert strip_prefix(ident, []) is None
    assert match_tier("REG_CTRL0", "CTRL0") is None


def test_rule2_longest_prefix_wins() -> None:
    ident = normalize("FAKE_BLK_CTRL")
    stripped = strip_prefix(ident, ["FAKE_", "FAKE_BLK_"])
    assert stripped is not None and stripped.key == "CTRL"


def test_rule2_prefix_is_never_the_whole_name() -> None:
    assert strip_prefix(normalize("FAKEREG"), ["FAKEREG"]) is None


@pytest.mark.parametrize(
    ("a", "b"), [("ECAP1", "ECAP"), ("ECAP", "ECAP1"), ("ECAP1_CTL", "ECAP_CTL"), ("ECAP1", "ECAP2")]
)
def test_rule3_indices_are_never_dropped(a: str, b: str) -> None:
    assert normalize(a).key != normalize(b).key
    assert match_tier(a, b) is None


@pytest.mark.parametrize("candidate", ["GPIOA_MODER", "gpiob->MODER", "GPIO1.MODER"])
def test_rule4_placeholder_matches_as_pattern(candidate: str) -> None:
    assert match_tier("GPIOx_MODER", candidate, placeholder_tokens=PLACEHOLDERS) is MatchTier.NORMALIZED_IDENTIFIER
    assert match_tier(candidate, "GPIOx_MODER", placeholder_tokens=PLACEHOLDERS) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule4_placeholder_does_not_overmatch() -> None:
    assert match_tier("GPIOx_MODER", "GPIOA_ODR", placeholder_tokens=PLACEHOLDERS) is None
    assert match_tier("GPIOx_MODER", "GPIO_MODER", placeholder_tokens=PLACEHOLDERS) is None


def test_rule4_lowercase_names_are_not_placeholders() -> None:
    n = normalize("gpiox_moder", PLACEHOLDERS)
    assert n.pattern is None
    assert n.key == "GPIOX_MODER"


def test_rule4_multiple_placeholders() -> None:
    n = normalize("TIMx_CCRy", PLACEHOLDERS)
    assert n.key == "TIM{x}_CCR{y}"
    assert match_tier("TIMx_CCRy", "TIM3_CCR2", placeholder_tokens=PLACEHOLDERS) is MatchTier.NORMALIZED_IDENTIFIER


def test_rule4_placeholder_combined_with_prefix() -> None:
    tier = match_tier("FAKEREG_GPIOx_MODER", "GPIOC.MODER", vendor_prefixes=["FAKEREG_"], placeholder_tokens=["x"])
    assert tier is MatchTier.NORMALIZED_IDENTIFIER


def test_rule5_token_subsequence_is_partial() -> None:
    assert match_tier("MODER", "GPIOA_MODER") is MatchTier.PARTIAL_IDENTIFIER
    assert match_tier("ODE", "GPIOA_MODER") is None
