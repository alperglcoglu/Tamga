"""Tests of DocumentIndex fusion rules with two fake providers defined here."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from tamga.core.documents import DocumentChunk
from tamga.core.enums import Confidence, MatchKind, MatchTier, Profile, ResultStatus
from tamga.core.errors import ErrorCode
from tamga.core.identifiers import INDEX_UNVERIFIED_WARNING
from tamga.core.search import (
    DocumentIndex,
    ProviderCapability,
    ProviderHealth,
    ProviderHit,
    SearchFilters,
    SearchProvider,
    UpsertReport,
)
from tamga.core.search_fusion import RRF_K, FederatedDocumentIndex, fuse_hits
from tests.factories import pdf_prov


def hit(
    provider: str,
    chunk: str,
    rank: int,
    tier: MatchTier,
    score: float = 1.0,
    defines: bool = False,
    kind: MatchKind | None = None,
) -> ProviderHit:
    """A fake hit; provenance page derived from the chunk name length (fake)."""
    return ProviderHit(
        provider_id=provider,
        provider_score=score,
        provider_rank=rank,
        match_tier=tier,
        match_kind=kind,
        chunk_id=chunk,
        provenance=pdf_prov(page=len(chunk) + 1),
        defines_identifier=defines,
    )


class FakeProvider:
    """In-memory fake provider returning canned hits, optionally failing."""

    def __init__(
        self, provider_id: str, hits: list[ProviderHit], *, fail: bool = False, available: bool = True
    ) -> None:
        self._id = provider_id
        self._hits = hits
        self._fail = fail
        self._available = available
        self.upserted: dict[str, DocumentChunk] = {}

    @property
    def provider_id(self) -> str:
        return self._id

    def capabilities(self) -> frozenset[ProviderCapability]:
        return frozenset({ProviderCapability.LEXICAL})

    def upsert(self, chunks: Sequence[DocumentChunk]) -> UpsertReport:
        new = sum(1 for c in chunks if c.chunk_id not in self.upserted)
        for c in chunks:
            self.upserted[c.chunk_id] = c
        return UpsertReport(inserted=new, updated=len(chunks) - new)

    def delete_document(self, doc_id: str, revision: str | None = None) -> int:
        return 0

    def delete_by_source_hash(self, source_hash: str) -> int:
        return 0

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[ProviderHit]:
        if self._fail:
            raise RuntimeError("fake backend crashed")
        return self._hits[:limit]

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            provider_id=self._id, available=self._available, reason=None if self._available else "fake down"
        )


def test_fake_provider_satisfies_protocol() -> None:
    assert isinstance(FakeProvider("a", []), SearchProvider)
    assert isinstance(FederatedDocumentIndex([]), DocumentIndex)


def test_tier_precedence_beats_provider_rank_and_score() -> None:
    a = [hit("a", "lex", 1, MatchTier.LEXICAL, score=999.0)]
    b = [hit("b", "part", 1, MatchTier.PARTIAL_IDENTIFIER), hit("b", "exact", 2, MatchTier.EXACT_IDENTIFIER, score=0.1)]
    out = fuse_hits({"a": a, "b": b}, 10)
    assert [r.chunk_id for r in out] == ["exact", "part", "lex"]
    assert [r.rank for r in out] == [1, 2, 3]


def test_rrf_inside_a_tier_with_two_providers() -> None:
    a = [hit("a", "c1", 1, MatchTier.LEXICAL, 50.0), hit("a", "c2", 2, MatchTier.LEXICAL, 40.0)]
    b = [hit("b", "c2", 1, MatchTier.LEXICAL, 0.9), hit("b", "c3", 2, MatchTier.LEXICAL, 0.8)]
    out = fuse_hits({"a": a, "b": b}, 10)
    assert [r.chunk_id for r in out] == ["c2", "c1", "c3"]
    c2 = out[0]
    assert c2.fusion_score is not None
    assert abs(c2.fusion_score - (1 / (RRF_K + 2) + 1 / (RRF_K + 1))) < 1e-12


def test_single_provider_keeps_its_order() -> None:
    a = [hit("a", "z", 1, MatchTier.LEXICAL, 1.0), hit("a", "y", 2, MatchTier.LEXICAL, 5.0)]
    out = fuse_hits({"a": a}, 10)
    assert [r.chunk_id for r in out] == ["z", "y"]
    assert all(r.fusion_score is None for r in out)


def test_same_chunk_deduplicated_highest_tier_kept() -> None:
    a = [hit("a", "c", 1, MatchTier.LEXICAL)]
    b = [hit("b", "c", 3, MatchTier.NORMALIZED_IDENTIFIER)]
    out = fuse_hits({"a": a, "b": b}, 10)
    assert len(out) == 1
    assert out[0].match_tier is MatchTier.NORMALIZED_IDENTIFIER
    assert [f.provider_id for f in out[0].found_by] == ["a", "b"]


def test_semantic_shares_lexical_tier() -> None:
    a = [hit("a", "lex", 1, MatchTier.LEXICAL)]
    b = [hit("b", "sem", 1, MatchTier.SEMANTIC)]
    out = fuse_hits({"a": a, "b": b}, 10)
    assert {r.chunk_id for r in out} == {"lex", "sem"}
    assert out[0].fusion_score == out[1].fusion_score


def test_definition_priority_is_marked_heuristic() -> None:
    a = [
        hit("a", "mention", 1, MatchTier.EXACT_IDENTIFIER),
        hit("a", "defn", 2, MatchTier.EXACT_IDENTIFIER, defines=True),
    ]
    out = fuse_hits({"a": a}, 10)
    assert [r.chunk_id for r in out] == ["defn", "mention"]
    assert out[0].ranking_confidence is Confidence.HEURISTIC
    assert out[0].ranking_notes and out[1].ranking_notes == []


def test_definition_already_first_is_not_heuristic() -> None:
    a = [hit("a", "defn", 1, MatchTier.EXACT_IDENTIFIER, defines=True), hit("a", "m", 2, MatchTier.EXACT_IDENTIFIER)]
    out = fuse_hits({"a": a}, 10)
    assert out[0].ranking_confidence is Confidence.EXACT


def test_limit_applies_after_fusion() -> None:
    a = [hit("a", f"c{i}", i, MatchTier.LEXICAL) for i in range(1, 6)]
    assert len(fuse_hits({"a": a}, 2)) == 2


def test_source_confidence_shown_and_does_not_rank() -> None:
    out = fuse_hits({"a": [hit("a", "c", 1, MatchTier.LEXICAL)]}, 10)
    assert out[0].source_confidence is Confidence.CITED


def test_failing_provider_gives_partial_with_warning() -> None:
    good = FakeProvider("good", [hit("good", "c", 1, MatchTier.LEXICAL)])
    bad = FakeProvider("bad", [], fail=True)
    env = FederatedDocumentIndex([good, bad], Profile.COMPACT).search("q", SearchFilters(), 5)
    assert env.status is ResultStatus.PARTIAL
    assert [r.chunk_id for r in env.items] == ["c"]
    assert env.warnings[0].component == "bad"
    assert env.warnings[0].code is ErrorCode.PROVIDER_FAILED
    assert env.provenance


def test_unhealthy_provider_is_skipped_with_warning() -> None:
    good = FakeProvider("good", [hit("good", "c", 1, MatchTier.LEXICAL)])
    down = FakeProvider("down", [], available=False)
    env = FederatedDocumentIndex([good, down]).search("q", SearchFilters(), 5)
    assert env.status is ResultStatus.PARTIAL
    assert "fake down" in env.warnings[0].message


def test_all_providers_failing_is_search_unavailable() -> None:
    env = FederatedDocumentIndex([FakeProvider("a", [], fail=True), FakeProvider("b", [], available=False)]).search(
        "q", SearchFilters(), 5
    )
    assert env.status is ResultStatus.ERROR
    assert env.error is not None and env.error.code is ErrorCode.SEARCH_UNAVAILABLE


def test_all_ok_is_status_ok() -> None:
    env = FederatedDocumentIndex([FakeProvider("a", [hit("a", "c", 1, MatchTier.LEXICAL)])]).search(
        "q", SearchFilters(), 5
    )
    assert env.status is ResultStatus.OK and env.warnings == []


P = MatchTier.PARTIAL_IDENTIFIER


def test_reverse_partial_ranks_below_forward_partial_even_with_better_rank() -> None:
    a = [
        hit("a", "rev", 1, P, kind=MatchKind.PARTIAL_REVERSE),
        hit("a", "idx", 2, P, kind=MatchKind.INDEX_UNVERIFIED),
        hit("a", "fwd", 3, P, kind=MatchKind.PARTIAL_FORWARD),
    ]
    b = [hit("b", "rev2", 1, P, kind=MatchKind.PARTIAL_REVERSE)]
    out = fuse_hits({"a": a, "b": b}, 10)
    assert [r.chunk_id for r in out] == ["fwd", "rev", "rev2", "idx"]
    assert all(r.match_tier is P for r in out)


def test_reverse_partial_still_ranks_above_lexical() -> None:
    out = fuse_hits(
        {"a": [hit("a", "lex", 1, MatchTier.LEXICAL), hit("a", "rev", 2, P, kind=MatchKind.PARTIAL_REVERSE)]}, 10
    )
    assert [r.chunk_id for r in out] == ["rev", "lex"]


def test_match_kind_must_belong_to_tier() -> None:
    with pytest.raises(ValidationError, match="does not belong"):
        hit("a", "c", 1, MatchTier.NORMALIZED_IDENTIFIER, kind=MatchKind.PARTIAL_REVERSE)


def test_index_unverified_result_carries_warning_without_degrading_status() -> None:
    provider = FakeProvider("a", [hit("a", "idx", 1, P, kind=MatchKind.INDEX_UNVERIFIED)])
    env = FederatedDocumentIndex([provider]).search("ECAP[1]", SearchFilters(), 5)
    assert env.status is ResultStatus.OK
    assert env.items[0].match_kind is MatchKind.INDEX_UNVERIFIED
    assert env.items[0].match_warning == INDEX_UNVERIFIED_WARNING
    assert [(w.code, w.component) for w in env.warnings] == [(ErrorCode.INDEX_MAPPING_UNVERIFIED, "idx")]
