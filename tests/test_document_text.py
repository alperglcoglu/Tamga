"""Text clean-up and identifier extraction used by the PDF parser."""

from __future__ import annotations

from tamga.core.identifiers import IdentifierRules
from tamga.sources.documents.text import (
    Vocabulary,
    count_occurrences,
    extract_identifiers,
    join_split_identifiers,
    looks_like_identifier,
    normalize_text,
)

RULES = IdentifierRules(vendor_prefixes=("FKREG_",), placeholder_tokens=("x", "n"))
VOCAB = Vocabulary.build(["FAKECTRL", "FKSEQ_TRIGSEL", "FKBLOCK"], RULES)


def test_ligatures_and_invisible_characters() -> None:
    assert normalize_text("conﬁgure eﬃcient ﬂag") == "configure efficient flag"
    assert normalize_text("FAKE­REG​_X Y‑Z＿W") == "FAKEREG_X Y-Z_W"


def test_soft_hyphen_at_line_end_rejoins_the_word() -> None:
    assert normalize_text("the elec\ufffe\ntrodes and elec\u00ad \n trodes") == "the electrodes and electrodes"
    assert normalize_text("a\ufffeb") == "ab"  # mid-line marker is just dropped


def test_underscore_split_is_joined() -> None:
    assert join_split_identifiers("set FKSEQ_\nTRIGSEL now", VOCAB) == "set FKSEQ_TRIGSEL now"
    assert join_split_identifiers("set FKSEQ_  \n  TRIGSEL", VOCAB) == "set FKSEQ_TRIGSEL"


def test_hyphen_split_joined_only_for_identifiers() -> None:
    assert join_split_identifiers("the FAKE-\nCTRL register", VOCAB) == "the FAKECTRL register"
    assert join_split_identifiers("FKAB-\nCD9", VOCAB) == "FKABCD9"  # upper-case fragments
    assert join_split_identifiers("low-\npower mode", VOCAB) == "low-\npower mode"  # prose stays


def test_identifier_shapes() -> None:
    assert looks_like_identifier("FAKE_CTRL0", RULES)
    assert looks_like_identifier("CTRL0", RULES)
    assert looks_like_identifier("FKCH[2]", RULES)
    assert looks_like_identifier("GPIOx_MODER", RULES)  # placeholder declared by the package
    assert not looks_like_identifier("GPIOx_MODER".replace("_", ""), IdentifierRules())  # no rules, no placeholder
    assert not looks_like_identifier("status", RULES)
    assert not looks_like_identifier("Revision", RULES)
    assert not looks_like_identifier("0x2000", RULES)


def test_extract_known_and_shaped_identifiers() -> None:
    text = "FKBLOCK drives FKREG_CTRL0 and GPIOx_MODER; the status bit FAKECTRL is set. fakectrl in prose."
    assert extract_identifiers(text, VOCAB) == ["FKBLOCK", "FKREG_CTRL0", "GPIOx_MODER", "FAKECTRL"]


def test_count_occurrences_whole_identifiers() -> None:
    assert count_occurrences("FKCH1 FKCH10 FKCH1. xFKCH1", "FKCH1") == 2
