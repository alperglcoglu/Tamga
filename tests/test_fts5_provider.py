"""FTS5 SearchProvider: idempotent upsert, deletions, filters, degradation, query safety."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from tamga.core.documents import DocumentChunk, make_chunk_id
from tamga.core.enums import MatchKind, MatchTier, ResultStatus, SourceKind
from tamga.core.errors import ErrorCode
from tamga.core.identifiers import IdentifierRules
from tamga.core.provenance import PdfPageRange
from tamga.core.search import (
    DocumentIndex,
    ProviderCapability,
    ProviderHealth,
    ProviderHit,
    SearchFilters,
    SearchProvider,
    UpsertReport,
)
from tamga.core.search_fusion import FederatedDocumentIndex
from tamga.search.fts5 import TRIGRAM_DISABLED_WARNING, Fts5SearchProvider
from tamga.search.fts5_probe import Fts5Probe
from tamga.search.revisions import RevisionIndex

RULES = IdentifierRules(vendor_prefixes=("FKREG_",))


def chunk(
    text: str,
    page: int,
    *,
    doc_id: str = "FAKE-DS",
    revision: str = "B",
    source_hash: str = "aa" * 32,
    kind: SourceKind = SourceKind.PDF_DATASHEET,
    section: str | None = "1",
    idents: Sequence[str] = (),
    defined: Sequence[str] = (),
    ordinal: int | None = None,
) -> DocumentChunk:
    pages = PdfPageRange(start=page, end=page)
    o = page if ordinal is None else ordinal
    return DocumentChunk(
        chunk_id=make_chunk_id(source_hash, pages, o),
        package_id="fake",
        device_id="FAKE-AFE1",
        doc_id=doc_id,
        doc_kind=kind,
        revision=revision,
        source_file=f"docs/{doc_id}_{revision}.pdf",
        source_hash=source_hash,
        ordinal=o,
        pdf_pages=pages,
        section_number=section,
        section_title=f"Section {section}" if section else None,
        text=text,
        identifiers=list(idents),
        defined_identifiers=list(defined),
    )


CHUNKS = [
    chunk("Overview of FKREG_CTRL0 and the sequencer clock", 1, idents=["FKREG_CTRL0"]),
    chunk(
        "Table 3. FKREG_CTRL0 Register\nName: FKREG_CTRL0",
        2,
        section="2",
        idents=["FKREG_CTRL0"],
        defined=["FKREG_CTRL0"],
    ),
    chunk("The channel FKCH[1] and FKCH_STATUS flag", 3, section="3", idents=["FKCH[1]", "FKCH_STATUS"]),
]


def provider(tmp_path: Path | None = None, **kw: object) -> Fts5SearchProvider:
    p = Fts5SearchProvider(":memory:" if tmp_path is None else tmp_path / "s.sqlite", rules=RULES, **kw)  # type: ignore[arg-type]
    return p


def test_protocol_capabilities_and_health() -> None:
    p = provider()
    assert isinstance(p, SearchProvider)
    assert ProviderCapability.LEXICAL in p.capabilities() and ProviderCapability.IDENTIFIER in p.capabilities()
    assert p.health() == ProviderHealth(provider_id="fts5", available=True)
    assert p.partial_enabled and p.warnings() == []


def test_upsert_is_idempotent_and_hit_fields_are_filled() -> None:
    p = provider()
    assert p.upsert(CHUNKS) == UpsertReport(inserted=3, updated=0)
    before = p.search("FKREG_CTRL0", SearchFilters(), 10)
    assert p.upsert(CHUNKS) == UpsertReport(inserted=0, updated=3)
    assert p.chunk_count() == 3
    after = p.search("FKREG_CTRL0", SearchFilters(), 10)
    assert after == before
    hit = after[0]
    assert (hit.provider_id, hit.provider_rank, hit.match_tier, hit.match_kind) == (
        "fts5",
        1,
        MatchTier.EXACT_IDENTIFIER,
        MatchKind.EXACT,
    )
    assert hit.chunk_id in {c.chunk_id for c in CHUNKS} and hit.provider_score > 0
    assert hit.provenance.pdf_pages is not None and hit.provenance.doc_id == "FAKE-DS"
    assert [h.defines_identifier for h in after] == [False, True] or [h.defines_identifier for h in after] == [
        True,
        False,
    ]


def test_delete_by_source_hash_and_document() -> None:
    p = provider()
    other = chunk(
        "FKREG_CTRL0 in another file", 1, doc_id="FAKE-AN", revision="0", source_hash="bb" * 32, idents=["FKREG_CTRL0"]
    )
    p.upsert([*CHUNKS, other])
    assert p.delete_by_source_hash("aa" * 32) == 3
    assert {h.provenance.doc_id for h in p.search("FKREG_CTRL0", SearchFilters(), 10)} == {"FAKE-AN"}
    assert p.delete_document("FAKE-AN") == 1
    assert p.search("FKREG_CTRL0", SearchFilters(), 10) == []
    assert p.chunk_count() == 0


def test_filters() -> None:
    p = provider()
    an = chunk(
        "FKREG_CTRL0 app note",
        1,
        doc_id="FAKE-AN",
        revision="0",
        kind=SourceKind.PDF_APP_NOTE,
        source_hash="bb" * 32,
        idents=["FKREG_CTRL0"],
    )
    p.upsert([*CHUNKS, an])
    q = "FKREG_CTRL0"
    assert {h.provenance.doc_id for h in p.search(q, SearchFilters(), 10)} == {"FAKE-DS", "FAKE-AN"}
    assert {h.provenance.doc_id for h in p.search(q, SearchFilters(doc_id="FAKE-AN"), 10)} == {"FAKE-AN"}
    assert {h.provenance.doc_id for h in p.search(q, SearchFilters(doc_kind=SourceKind.PDF_APP_NOTE), 10)} == {
        "FAKE-AN"
    }
    assert [h.provenance.section for h in p.search(q, SearchFilters(section="2"), 10)] == ["2"]
    assert p.search(q, SearchFilters(package_id="other"), 10) == []
    assert p.search(q, SearchFilters(device_id="OTHER"), 10) == []
    assert {h.provenance.file for h in p.search(q, SearchFilters(source_file="docs/FAKE-AN_0.pdf"), 10)} == {
        "docs/FAKE-AN_0.pdf"
    }


def test_latest_revision_and_ambiguity() -> None:
    old = chunk("FKREG_CTRL0 old text", 1, revision="A", source_hash="cc" * 32, idents=["FKREG_CTRL0"])
    p = provider(revisions=RevisionIndex.from_links([("FAKE-DS", "B", ["A"])]))
    p.upsert([*CHUNKS, old])
    assert {h.provenance.revision for h in p.search("FKREG_CTRL0", SearchFilters(), 10)} == {"B"}
    assert {h.provenance.revision for h in p.search("FKREG_CTRL0", SearchFilters(revision="A"), 10)} == {"A"}
    unknown = provider()
    unknown.upsert([*CHUNKS, old])
    assert {h.provenance.revision for h in unknown.search("FKREG_CTRL0", SearchFilters(), 10)} == {"A", "B"}
    assert unknown.revisions.ambiguous(unknown.revisions_by_document(SearchFilters())) == {"FAKE-DS": ["A", "B"]}
    assert p.revisions.ambiguous(p.revisions_by_document(SearchFilters())) == {}


@pytest.mark.parametrize(
    "query",
    [
        '"',
        "a OR",
        "NEAR(x y)",
        "x*",
        "col:val",
        "(((",
        'FKREG_CTRL0" OR "x',
        "-",
        "^start",
        "{x}",
        "'; DROP TABLE chunks; --",
    ],
)
def test_query_syntax_is_never_passed_through(query: str) -> None:
    p = provider()
    p.upsert(CHUNKS)
    p.search(query, SearchFilters(), 10)  # must not raise
    assert p.chunk_count() == 3


def test_identifier_terms_never_go_to_full_text() -> None:
    p = provider()
    p.upsert(CHUNKS)
    assert p.search("FKREG_NOSUCH", SearchFilters(), 10) == []  # no BM25 near-miss on FKREG


def test_index_spelling_is_partial_with_warning_kind() -> None:
    p = provider()
    p.upsert([chunk("FKCH1 enables channel one", 4, section="4", idents=["FKCH1"])])
    hits = p.search("FKCH[1]", SearchFilters(), 10)
    assert [(h.match_tier, h.match_kind) for h in hits] == [(MatchTier.PARTIAL_IDENTIFIER, MatchKind.INDEX_UNVERIFIED)]
    env = FederatedDocumentIndex([p]).search("FKCH[1]", SearchFilters(), 10)
    assert env.items[0].match_warning and env.warnings[0].code is ErrorCode.INDEX_MAPPING_UNVERIFIED


def test_without_trigram_partial_layer_is_disabled_with_warning() -> None:
    p = provider(probe=lambda: Fts5Probe(True, False, "3.x"))
    p.upsert(CHUNKS)
    assert not p.partial_enabled and p.warnings() == [TRIGRAM_DISABLED_WARNING]
    assert p.health() == ProviderHealth(provider_id="fts5", available=True, warnings=[TRIGRAM_DISABLED_WARNING])
    assert p.search("CTRL0", SearchFilters(), 10)[0].match_tier is MatchTier.NORMALIZED_IDENTIFIER
    # the partial match of FKCH_STATUS is off; the word still matches as plain text
    assert [h.match_tier for h in p.search("STATUS", SearchFilters(), 10)] == [MatchTier.LEXICAL]
    assert p.search("FKCH_STAT", SearchFilters(), 10) == []
    full = provider()
    full.upsert(CHUNKS)
    assert [h.match_kind for h in full.search("STATUS", SearchFilters(), 10)] == [MatchKind.PARTIAL_FORWARD]


def test_without_fts5_the_index_reports_search_unavailable() -> None:
    p = provider(probe=lambda: Fts5Probe(False, False, "3.x", "no such module: fts5"))
    health = p.health()
    assert not health.available and "fts5" in (health.reason or "")
    env = FederatedDocumentIndex([p]).search("FKREG_CTRL0", SearchFilters(), 10)
    assert env.status is ResultStatus.ERROR and env.error is not None
    assert env.error.code is ErrorCode.SEARCH_UNAVAILABLE


def test_missing_index_file_is_unavailable(tmp_path: Path) -> None:
    p = Fts5SearchProvider(tmp_path / "none.sqlite", create=False)
    assert not p.health().available and "reindex" in (p.health().reason or "")


class FakeSemanticProvider:
    """A second provider (stand-in for a future embedding provider)."""

    provider_id = "fake-semantic"

    def capabilities(self) -> frozenset[ProviderCapability]:
        return frozenset({ProviderCapability.SEMANTIC})

    def upsert(self, chunks: Sequence[DocumentChunk]) -> UpsertReport:
        self.chunks = list(chunks)
        return UpsertReport(inserted=len(chunks), updated=0)

    def delete_document(self, doc_id: str, revision: str | None = None) -> int:
        return 0

    def delete_by_source_hash(self, source_hash: str) -> int:
        return 0

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[ProviderHit]:
        c = self.chunks[2]
        return [
            ProviderHit(
                provider_id=self.provider_id,
                provider_score=0.9,
                provider_rank=1,
                match_tier=MatchTier.SEMANTIC,
                chunk_id=c.chunk_id,
                provenance=c.provenance(),
            )
        ]

    def health(self) -> ProviderHealth:
        return ProviderHealth(provider_id=self.provider_id, available=True)


def test_second_provider_plugs_in_without_changing_the_index() -> None:
    fts, sem = provider(), FakeSemanticProvider()
    assert isinstance(sem, SearchProvider)
    index = FederatedDocumentIndex([fts, sem])
    assert isinstance(index, DocumentIndex)
    index.upsert(CHUNKS)
    env = index.search("sequencer clock", SearchFilters(), 10)
    assert env.status is ResultStatus.OK
    assert {a.provider_id for item in env.items for a in item.found_by} == {"fts5", "fake-semantic"}
    assert env.items[0].fusion_score is not None  # same tier, two providers → RRF


def test_natural_language_words_are_not_promoted_to_identifiers() -> None:
    """Regression (real data sheet: "Data FIFO Word Format"): a phrase is searched as text.

    ``Data`` matches a field ``FKDATA``-style key ``DATA`` and ``FIFO`` is upper case, but neither is
    an identifier any chunk defines, so the section BM25 finds must come first, not every chunk
    naming the field. A defined upper-case name in a phrase still reaches the identifier layers.
    """
    p = Fts5SearchProvider(rules=RULES)
    p.upsert(
        [
            chunk("Bits [15:0] DATA conversion data. The FIFO holds samples.", 1, idents=["DATA"], defined=["DATA"]),
            chunk("Writing DATA to the FIFO is not allowed.", 2, idents=["DATA"]),
            chunk("Data FIFO Word Format. Each word in the data FIFO is 32 bits.", 3, section="7"),
            chunk("Name: FKCTRL configuration register", 4, idents=["FKCTRL"], defined=["FKCTRL"]),
        ]
    )
    hits = p.search("Data FIFO Word Format", SearchFilters(), 5)
    assert hits[0].provenance.pdf_pages is not None and hits[0].provenance.pdf_pages.start == 3
    assert {h.match_tier for h in hits} == {MatchTier.LEXICAL}
    assert p.search("data", SearchFilters(), 5)[0].match_tier is MatchTier.NORMALIZED_IDENTIFIER  # single term: kept
    phrase = p.search("FKCTRL reset value", SearchFilters(), 5)
    assert phrase[0].match_tier is MatchTier.EXACT_IDENTIFIER and phrase[0].provenance.pdf_pages.start == 4  # type: ignore[union-attr]
