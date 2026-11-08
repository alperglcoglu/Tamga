"""Search quality on the synthetic package: expected result AND order for every query class.

Layer: tests. Uses the session-initialized fake package (``tests/fake_package.py``): datasheet
``FAKE-DS-0042`` Rev. B (page labels i, 1, 2 …) superseding Rev. A, app note ``FAKE-AN-0007``
and the ADI-style header (vendor prefixes ``REG_FKAFE_``/``REG_FKGPIO_`` come from it).

The optional integration test runs the same checks on the real AD5941 files when
``TAMGA_AD5941_HEADER`` and ``TAMGA_AD5941_DATASHEET`` point at local copies (they are never
copied into the repository).
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tamga.core.device import AccessModel, DeviceKind
from tamga.core.enums import MatchKind, MatchTier, ResultStatus
from tamga.core.errors import WarningCode
from tamga.core.exit_codes import ExitCode
from tamga.core.search import RankingNote, SearchFilters, SearchResult
from tamga.platform.build import Package, load_package
from tamga.platform.check import check_package
from tamga.platform.init import InitOptions, run_init
from tamga.platform.prompter import NonInteractivePrompter
from tamga.platform.reindex import run_reindex
from tamga.platform.search_service import SearchOutcome, search_packages
from tests import fake_package
from tests.fake_package import AN_ID, DS_ID
from tests.pdf_synth import write_pdf


def run(pkg: Package, query: str, **filters: str) -> SearchOutcome:
    out = search_packages([pkg], query, SearchFilters.model_validate(filters), 10)
    assert out.envelope.status is ResultStatus.OK, out.envelope
    return out


def page(r: SearchResult) -> str | None:
    p = r.provenance.printed_pages
    return None if p is None else p.start


def where(r: SearchResult) -> tuple[str | None, str | None, str | None]:
    return r.provenance.doc_id, r.provenance.revision, page(r)


def test_exact_register_name_definition_page_first(fake_package: Package) -> None:
    items = run(fake_package, "FKAFECON").envelope.items
    first = items[0]
    assert where(first) == (DS_ID, "B", "7")
    assert first.provenance.table == "11" and first.provenance.section == "6.2"
    assert first.match_tier is MatchTier.EXACT_IDENTIFIER and first.match_kind is MatchKind.EXACT
    assert all(i.match_tier is MatchTier.EXACT_IDENTIFIER for i in items)
    assert first.provenance.short() == "FAKE-DS-0042 datasheet Rev. B, s. 7, Bölüm 6.2, Tablo 11"


@pytest.mark.parametrize("spelling", ["fkafecon", "FkAfeCon", "reg_fkafe.fkafecon", "REG_FKAFE->FKAFECON"])
def test_other_spelling_is_normalized_same_page(fake_package: Package, spelling: str) -> None:
    items = run(fake_package, spelling).envelope.items
    assert where(items[0]) == (DS_ID, "B", "7")
    assert items[0].match_tier is MatchTier.NORMALIZED_IDENTIFIER
    assert {i.match_tier for i in items} == {MatchTier.NORMALIZED_IDENTIFIER}


def test_unprefixed_name_is_normalized_below_the_prefixed_exact_name(fake_package: Package) -> None:
    prefixed = run(fake_package, "REG_FKAFE_FKADCCON").envelope.items
    assert (where(prefixed[0]), prefixed[0].match_tier) == ((DS_ID, "B", "2"), MatchTier.EXACT_IDENTIFIER)
    assert (where(prefixed[1]), prefixed[1].match_kind) == ((DS_ID, "B", "8"), MatchKind.PREFIX_STRIPPED)
    assert prefixed[1].match_tier is MatchTier.NORMALIZED_IDENTIFIER
    bare = run(fake_package, "FKADCCON").envelope.items
    assert [(page(i), i.match_tier) for i in bare] == [
        ("8", MatchTier.EXACT_IDENTIFIER),
        ("6", MatchTier.EXACT_IDENTIFIER),
        ("2", MatchTier.NORMALIZED_IDENTIFIER),
    ]
    assert bare[2].match_kind is MatchKind.PREFIX_STRIPPED


def test_partial_register_name(fake_package: Package) -> None:
    items = run(fake_package, "TRIGSEL").envelope.items
    assert items and all(i.match_tier is MatchTier.PARTIAL_IDENTIFIER for i in items)
    assert all(i.match_kind is MatchKind.PARTIAL_FORWARD for i in items)
    assert (page(items[0]), items[0].provenance.table) == ("8", "13")  # FKSEQ_TRIGSEL table first
    assert {page(i) for i in items} == {"4", "6", "7", "8"}


def test_block_name_main_section_first(fake_package: Package) -> None:
    items = run(fake_package, "FKGPIO").envelope.items
    assert [(page(i), i.provenance.section) for i in items] == [("3", "3"), ("1", "1")]
    assert items[0].ranking_notes == [RankingNote.DEFINITION_PRIORITY]
    assert items[0].ranking_confidence.value == "heuristic"


def test_array_index_never_matches_wrong_index(fake_package: Package) -> None:
    one = run(fake_package, "FKLPDAC1").envelope.items
    assert [page(i) for i in one] == ["10", "6"]
    bare = run(fake_package, "FKLPDAC").envelope.items
    assert [page(i) for i in bare] == ["1", "6"]  # FKLPDAC0/FKLPDAC1 pages 9 and 10 are not FKLPDAC


def test_natural_language_question_is_lexical(fake_package: Package) -> None:
    items = run(fake_package, "How is the sequencer clock derived?").envelope.items
    assert items and all(i.match_tier is MatchTier.LEXICAL for i in items)
    top5_sections = [i.provenance.section for i in items[:5]]
    assert "4" in top5_sections and top5_sections[0] == "4"


def test_missing_register_has_no_result_but_closest_candidates(fake_package: Package) -> None:
    out = run(fake_package, "FKAFECOM")
    assert out.envelope.items == []
    assert [c.name for c in out.closest][:1] == ["FKAFECON"]
    assert out.closest[0].reason == "similar_spelling"
    assert run(fake_package, "REG_FKAFE_FKNOSUCH").envelope.items == []
    assert run(fake_package, "FKLPDAC2").envelope.items == []


def test_term_in_several_documents_and_doc_filter(fake_package: Package) -> None:
    items = run(fake_package, "FKAFECON").envelope.items
    assert {i.provenance.doc_id for i in items} == {DS_ID, AN_ID}
    an_only = run(fake_package, "FKAFECON", doc_id=AN_ID).envelope.items
    assert {i.provenance.doc_id for i in an_only} == {AN_ID} and len(an_only) == 2
    assert all(i.provenance.pdf_pages is not None and i.provenance.printed_pages is None for i in an_only)


def test_latest_revision_by_default_older_with_filter(fake_package: Package) -> None:
    default = run(fake_package, "FKAFECON", doc_id=DS_ID).envelope.items
    assert {i.provenance.revision for i in default} == {"B"}
    old = run(fake_package, "FKAFECON", revision="A").envelope.items
    assert (where(old[0]), old[0].provenance.table) == ((DS_ID, "A", "3"), "9")
    assert {i.provenance.revision for i in old} == {"A"}
    assert run(fake_package, "FKOLDREG").envelope.items == []  # only in the superseded revision
    assert [page(i) for i in run(fake_package, "FKOLDREG", revision="A").envelope.items] == ["3", "2"]


def test_identifier_split_at_line_end_is_found_joined(fake_package: Package) -> None:
    items = run(fake_package, "FKSEQ_TRIGSEL").envelope.items
    assert {page(i) for i in items} == {"4", "6", "7", "8"}
    assert ("7", MatchTier.EXACT_IDENTIFIER) in [(page(i), i.match_tier) for i in items]


QUERIES = ["FKAFECON", "TRIGSEL", "FKGPIO", "sequencer clock", "FKLPDAC1", "fkadccon"]


def snapshot(pkg: Package) -> list[list[tuple[str, int, str]]]:
    return [[(i.chunk_id, i.rank, i.match_tier.value) for i in run(pkg, q).envelope.items] for q in QUERIES]


def test_reindex_twice_changes_nothing(fresh_fake_package: Path) -> None:
    pkg = load_package(fresh_fake_package)
    before = snapshot(pkg)
    for force in (True, False, True):
        assert run_reindex(fresh_fake_package, force=force).exit_code is ExitCode.OK
        assert snapshot(load_package(fresh_fake_package)) == before


def test_changed_document_old_chunks_disappear(fresh_fake_package: Path) -> None:
    old_hash = next(s.sha256 for s in load_package(fresh_fake_package).manifest.sources if s.path.name == "fake_an.pdf")
    write_pdf(fresh_fake_package / "docs" / "fake_an.pdf", fake_package.app_note_pdf(mention="FKGP0CON"))
    outcome = run_reindex(fresh_fake_package)
    assert outcome.exit_code is ExitCode.OK and outcome.report is not None
    assert outcome.report.indexed == ["docs/fake_an.pdf"]
    assert outcome.report.removed_hashes == [old_hash]  # old version deleted by its source hash
    pkg = load_package(fresh_fake_package)
    assert run(pkg, "FKAFECON", doc_id=AN_ID).envelope.items == []
    assert len(run(pkg, "FKGP0CON", doc_id=AN_ID).envelope.items) == 2
    assert not check_package(fresh_fake_package).errors  # platform.yaml now records the new hash


# --- golden set: recall@5 and MRR must stay above the thresholds ---------------------------------
GOLDEN: list[tuple[str, tuple[str, str]]] = [
    ("FKAFECON", (DS_ID, "7")),
    ("FKADCCON", (DS_ID, "8")),
    ("FKSEQ_TRIGSEL", (DS_ID, "8")),
    ("FKLPDAC0", (DS_ID, "9")),
    ("FKLPDAC1", (DS_ID, "10")),
    ("FKGP0CON", (DS_ID, "10")),
    ("FKGPIO", (DS_ID, "3")),
    ("fkafecon", (DS_ID, "7")),
    ("REG_FKGPIO_FKGP0CON", (DS_ID, "10")),
    ("sequencer clock oscillator", (DS_ID, "4")),
    ("SPI mode SCLK frequency", (DS_ID, "5")),
    ("register summary", (DS_ID, "6")),
]
RECALL_AT_5_MIN = 0.9
MRR_MIN = 0.8


SearchFn = Callable[[list[Package], str, SearchFilters, int], SearchOutcome]


def golden_metrics(pkg: Package, search: SearchFn = search_packages) -> tuple[float, float]:
    hits, rr = 0, 0.0
    for query, (doc_id, printed) in GOLDEN:
        items = search([pkg], query, SearchFilters(), 10).envelope.items
        ranks = [i.rank for i in items if (i.provenance.doc_id, page(i)) == (doc_id, printed)]
        if ranks and ranks[0] <= 5:
            hits += 1
        rr += 1.0 / ranks[0] if ranks else 0.0
    return hits / len(GOLDEN), rr / len(GOLDEN)


def test_golden_set_recall_and_mrr(fake_package: Package) -> None:
    recall, mrr = golden_metrics(fake_package)
    assert recall >= RECALL_AT_5_MIN, f"recall@5 {recall:.2f} < {RECALL_AT_5_MIN}"
    assert mrr >= MRR_MIN, f"MRR {mrr:.2f} < {MRR_MIN}"


def test_golden_threshold_detects_a_regression(fake_package: Package) -> None:
    """The metric really fails when ranking breaks (results reversed)."""

    def reversed_search(pkgs: list[Package], query: str, filters: SearchFilters, limit: int) -> SearchOutcome:
        out = search_packages(pkgs, query, filters, limit)
        items = [i.model_copy(update={"rank": n}) for n, i in enumerate(reversed(out.envelope.items), start=1)]
        out.envelope = out.envelope.model_copy(update={"items": items})
        return out

    _, mrr = golden_metrics(fake_package, reversed_search)
    assert mrr < MRR_MIN


# --- optional integration with the real AD5941 files ---------------------------------------------
AD5941_HEADER = os.environ.get("TAMGA_AD5941_HEADER")
AD5941_DATASHEET = os.environ.get("TAMGA_AD5941_DATASHEET")


@pytest.mark.skipif(
    not (AD5941_HEADER and AD5941_DATASHEET), reason="set TAMGA_AD5941_HEADER and TAMGA_AD5941_DATASHEET"
)
def test_real_ad5941_package(tmp_path: Path) -> None:
    root = tmp_path / "ad5941"
    (root / "headers").mkdir(parents=True)
    (root / "docs").mkdir()
    shutil.copy(str(AD5941_HEADER), root / "headers" / Path(str(AD5941_HEADER)).name)
    shutil.copy(str(AD5941_DATASHEET), root / "docs" / Path(str(AD5941_DATASHEET)).name)
    outcome = run_init(
        InitOptions(root, True, "AD5941", None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI), NonInteractivePrompter()
    )
    assert outcome.exit_code is ExitCode.OK, outcome.report
    assert outcome.manifest is not None
    device = outcome.manifest.devices[0]
    assert (device.kind.value, device.access_model.value) == (DeviceKind.PERIPHERAL_IC, AccessModel.SPI)
    assert not check_package(root).errors
    pkg = load_package(root)
    items = run(pkg, "AFECON").envelope.items
    assert items and items[0].match_tier is MatchTier.EXACT_IDENTIFIER
    assert items[0].provenance.pdf_pages is not None and items[0].provenance.table is not None
    assert "AFECON" in (run(pkg, "AFECON").excerpts.get(items[0].chunk_id) or "")


@pytest.mark.parametrize("limit", [1, 2, 10])
def test_definition_survives_a_small_limit(fake_package: Package, limit: int) -> None:
    """A defining chunk survives a small limit (regression from the real data sheet with --limit 3).

    The defining chunk has fewer occurrences than a mention, so cutting at the limit before fusion
    used to drop it.
    """
    items = search_packages([fake_package], "FKGPIO", SearchFilters(), limit).envelope.items
    assert (page(items[0]), items[0].provenance.section) == ("3", "3")
    assert len(items) == min(limit, 2)
    if limit >= 2:
        assert items[0].ranking_notes == [RankingNote.DEFINITION_PRIORITY]


# --- real AD5941 golden sets: ground truth read from the data sheet, independent of search -------
REAL_RECALL_AT_5_MIN = RECALL_AT_5_MIN
REAL_MRR_MIN = MRR_MIN


def real_package(tmp: Path) -> Package:
    """The real package, initialized with the engineer's decisions (doc id, prefixes; bus facts not taken)."""
    from tamga.platform.prompter import ScriptedPrompter

    root = tmp / "ad5941"
    (root / "headers").mkdir(parents=True)
    (root / "docs").mkdir()
    shutil.copy(str(AD5941_HEADER), root / "headers" / Path(str(AD5941_HEADER)).name)
    shutil.copy(str(AD5941_DATASHEET), root / "docs" / Path(str(AD5941_DATASHEET)).name)
    answers: dict[str, str | None] = {
        "document id": "AD5940/AD5941",
        "naming prefixes": "yes",
        "accept bus_protocol": "no",
    }
    opts = InitOptions(root, False, "AD5941", None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI)
    assert run_init(opts, ScriptedPrompter(answers)).exit_code is ExitCode.OK
    return load_package(root)


def real_truth(pkg: Package) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    """Registers → PDF pages with their ``Name: X`` line; subsection titles → bookmark target page."""
    import re

    from tamga.platform.build import build_register_database
    from tamga.platform.registries import default_registries
    from tamga.sources.documents.pdfium_backend import PdfiumBackend

    names = sorted({k.name for k in build_register_database(pkg, default_registries()).database.register_keys()})
    pdf = next(pkg.root / s.path for s in pkg.manifest.sources if s.kind.is_pdf)
    h = PdfiumBackend().open(pdf)
    try:
        texts = [h.page_text(i) for i in range(1, h.page_count + 1)]
        outline = h.outline()
    finally:
        h.close()
    registers = {}
    for n in names:
        pages = {i + 1 for i, t in enumerate(texts) if re.search(r"Name:\s*" + re.escape(n) + r"\b", t)}
        if pages:
            registers[n] = pages
    sections = {e.title: {e.pdf_page} for e in outline if e.level >= 1 and e.pdf_page and len(e.title.split()) >= 3}
    return registers, sections


def pdf_metrics(pkg: Package, truth: dict[str, set[int]]) -> tuple[float, float]:
    hits, rr = 0, 0.0
    for query, pages in truth.items():
        items = search_packages([pkg], query, SearchFilters(), 10).envelope.items
        ranks = [
            i.rank
            for i in items
            if i.provenance.pdf_pages
            and any(i.provenance.pdf_pages.start <= p <= i.provenance.pdf_pages.end for p in pages)
        ]
        hits += bool(ranks and ranks[0] <= 5)
        rr += 1.0 / ranks[0] if ranks else 0.0
    return hits / len(truth), rr / len(truth)


@pytest.mark.skipif(
    not (AD5941_HEADER and AD5941_DATASHEET), reason="set TAMGA_AD5941_HEADER and TAMGA_AD5941_DATASHEET"
)
def test_real_ad5941_golden_sets(tmp_path: Path) -> None:
    pkg = real_package(tmp_path)
    registers, sections = real_truth(pkg)
    assert len(registers) >= 100 and len(sections) >= 100  # the ground truth itself is substantial
    for label, truth in (("registers", registers), ("sections", sections)):
        recall, mrr = pdf_metrics(pkg, truth)
        print(f"real AD5941 {label}: n={len(truth)} recall@5={recall:.3f} MRR={mrr:.3f}")
        assert recall >= REAL_RECALL_AT_5_MIN, f"{label} recall@5 {recall:.3f}"
        assert mrr >= REAL_MRR_MIN, f"{label} MRR {mrr:.3f}"


@pytest.mark.skipif(
    not (AD5941_HEADER and AD5941_DATASHEET), reason="set TAMGA_AD5941_HEADER and TAMGA_AD5941_DATASHEET"
)
def test_real_ad5941_data_fifo_word_format_section_first(tmp_path: Path) -> None:
    """Phase 2 backlog: the phrase must return its own subsection (bookmark target PDF page 92) first."""
    pkg = real_package(tmp_path)
    items = search_packages([pkg], "Data FIFO Word Format", SearchFilters(), 10).envelope.items
    assert items[0].provenance.pdf_pages is not None
    assert items[0].provenance.pdf_pages.start <= 92 <= items[0].provenance.pdf_pages.end
    assert items[0].match_tier is MatchTier.LEXICAL


@pytest.mark.skipif(
    not (AD5941_HEADER and AD5941_DATASHEET), reason="set TAMGA_AD5941_HEADER and TAMGA_AD5941_DATASHEET"
)
def test_real_ad5941_device_specific_content(tmp_path: Path) -> None:
    """The data sheet covers AD5940 and AD5941; AD5940-only statements are flagged for the AD5941 package."""
    pkg = real_package(tmp_path)
    report = check_package(pkg.root)
    notes = report.coverage_details["device_specific"]
    other = [n for n in notes if not n["applies_to_package"]]
    assert {n["device"] for n in other} == {"AD5940"}
    assert any("AIN6 (AD5940 only)" in n["excerpt"] and "ADCCON" in n["defines"] for n in other)
    assert any("GPIO5 is available on AD5940 only" in n["excerpt"] for n in other)
    assert any(n["device"] == "AD5941" and n["applies_to_package"] for n in notes)  # "The AD5941 has three GPIO pins"
    out = search_packages([pkg], "AIN6", SearchFilters(), 10)
    flagged = [i for i in out.envelope.items if any(not n.applies_to_package for n in i.device_notes)]
    assert flagged
    assert out.envelope.status is ResultStatus.OK
    assert {w.component for w in out.envelope.warnings if w.code is WarningCode.DEVICE_SPECIFIC} >= {
        i.chunk_id for i in flagged
    }
