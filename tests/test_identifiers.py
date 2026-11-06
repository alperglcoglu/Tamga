"""One test per identifier normalization rule (see the table in tamga.core.identifiers).

Vendor prefixes and placeholder letters are never passed as literals: they are declared by
a fake platform package and read through ``PackageInfo.identifier_rules()``.
"""

from __future__ import annotations

import pytest

from tamga.core.enums import MatchTier
from tamga.core.identifiers import NO_RULES, IdentifierRules, match_tier, normalize, strip_prefix
from tamga.core.platform_package import PlatformManifest
from tests.factories import FAKE_PLACEHOLDERS, FAKE_VENDOR_PREFIXES, manifest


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
    assert strip_prefix(normalize("FAKEREG_CTRL0"), NO_RULES.vendor_prefixes) is None
    assert match_tier("FAKEREG_CTRL0", "CTRL0") is None
    # A prefix another package might use is not stripped either.
    assert match_tier("REG_CTRL0", "CTRL0", VENDOR) is None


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
