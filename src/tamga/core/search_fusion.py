"""Provider-independent result fusion and a federated DocumentIndex.

Layer: core (document side). Implements the DocumentIndex merge rules over any
:class:`~tamga.core.search.SearchProvider` objects handed in by the caller; it never
imports a concrete provider. Rules:

1. Order by match tier first (exact > normalized > partial > lexical = semantic). Inside a
   tier, the match kind orders sub-groups: forward partial > reverse partial > unverified
   bracket index (``MATCH_KIND_SUBRANK``).
2. Scores of different providers are never compared. Inside a tier, several providers are
   merged with Reciprocal Rank Fusion; a single provider keeps its own order.
3. The same chunk from several providers becomes one result with the highest tier and the
   list of providers that found it.
4. Source confidence never changes the order (it is shown and filterable).
5. A failing provider degrades the result to ``partial`` with a warning; if none works the
   envelope is an error with ``SEARCH_UNAVAILABLE``.
6. Moving a chunk that *defines* the identifier first inside its tier is a heuristic and is
   marked as such on the result.
7. A result of kind ``index_unverified`` carries the "index mapping not verified" warning, and
   the envelope gets an ``INDEX_MAPPING_UNVERIFIED`` warning naming the chunk.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from tamga.constants import PACKAGE_VERSION, PRODUCT_NAME
from tamga.core.documents import DocumentChunk
from tamga.core.enums import MATCH_KIND_SUBRANK, MATCH_TIER_RANK, Confidence, MatchKind, Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning, ResultEnvelope
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.identifiers import INDEX_UNVERIFIED_WARNING
from tamga.core.provenance import ToolRunProvenance, confidence_of
from tamga.core.search import (
    ProviderAttribution,
    ProviderHealth,
    ProviderHit,
    RankingNote,
    SearchFilters,
    SearchProvider,
    SearchResult,
)

RRF_K = 60
"""Standard Reciprocal Rank Fusion constant."""


@dataclass
class _Group:
    hits: list[ProviderHit] = field(default_factory=list)

    @property
    def best_hit(self) -> ProviderHit:
        return max(self.hits, key=lambda h: (*_order(h), -h.provider_rank))

    @property
    def order(self) -> tuple[int, int]:
        return _order(self.best_hit)

    @property
    def defines(self) -> bool:
        return any(h.defines_identifier for h in self.hits)


def _order(h: ProviderHit) -> tuple[int, int]:
    """(tier rank, sub-rank inside the tier); higher sorts first."""
    sub = MATCH_KIND_SUBRANK[h.match_kind] if h.match_kind is not None else 0
    return MATCH_TIER_RANK[h.match_tier], sub


def fuse_hits(hits_by_provider: dict[str, list[ProviderHit]], limit: int) -> list[SearchResult]:
    """Fuse provider hit lists into ranked, de-duplicated results (rules 1-4 and 6)."""
    groups: dict[str, _Group] = {}
    for hits in hits_by_provider.values():
        for h in hits:
            groups.setdefault(h.chunk_id, _Group()).hits.append(h)

    tiers: dict[tuple[int, int], list[str]] = {}
    for chunk_id, g in groups.items():
        tiers.setdefault(g.order, []).append(chunk_id)

    ordered: list[tuple[str, float | None, bool]] = []
    for tier_rank in sorted(tiers, reverse=True):
        members = tiers[tier_rank]
        providers = {h.provider_id for cid in members for h in groups[cid].hits}
        scored: list[tuple[str, float | None, float]] = []
        if len(providers) > 1:
            for cid in members:
                rrf = sum(1.0 / (RRF_K + h.provider_rank) for h in groups[cid].hits)
                scored.append((cid, rrf, -rrf))
        else:
            for cid in members:
                scored.append((cid, None, float(min(h.provider_rank for h in groups[cid].hits))))
        scored.sort(key=lambda t: (t[2], t[0]))
        base = [(cid, score) for cid, score, _ in scored]
        promoted = [x for x in base if groups[x[0]].defines]
        rest = [x for x in base if not groups[x[0]].defines]
        reordered = promoted + rest
        changed = [c for c, _ in reordered] != [c for c, _ in base]
        for cid, score in reordered:
            ordered.append((cid, score, changed and groups[cid].defines))

    results: list[SearchResult] = []
    for rank, (cid, score, heuristic) in enumerate(ordered[:limit], start=1):
        g = groups[cid]
        best = g.best_hit
        results.append(
            SearchResult(
                chunk_id=cid,
                rank=rank,
                match_tier=best.match_tier,
                match_kind=best.match_kind,
                match_warning=INDEX_UNVERIFIED_WARNING if best.match_kind is MatchKind.INDEX_UNVERIFIED else None,
                found_by=[
                    ProviderAttribution(
                        provider_id=h.provider_id,
                        provider_rank=h.provider_rank,
                        provider_score=h.provider_score,
                        match_tier=h.match_tier,
                        match_kind=h.match_kind,
                    )
                    for h in sorted(g.hits, key=lambda h: h.provider_id)
                ],
                fusion_score=score,
                source_confidence=confidence_of(best.provenance),
                ranking_notes=[RankingNote.DEFINITION_PRIORITY] if heuristic else [],
                ranking_confidence=Confidence.HEURISTIC if heuristic else Confidence.EXACT,
                provenance=best.provenance,
            )
        )
    return results


class FederatedDocumentIndex:
    """DocumentIndex over injected providers; implements the fusion and degradation rules."""

    def __init__(self, providers: Sequence[SearchProvider], profile: Profile = Profile.STANDARD) -> None:
        self._providers = list(providers)
        self._profile = profile

    def _run_provenance(self, query: str) -> ToolRunProvenance:
        return ToolRunProvenance(
            tool=f"{PRODUCT_NAME} document index",
            version=PACKAGE_VERSION,
            command_line=["search", query, *[p.provider_id for p in self._providers]],
        )

    def search(self, query: str, filters: SearchFilters, limit: int) -> ResultEnvelope[SearchResult]:
        """Query every provider, fuse the hits and report failed providers as warnings."""
        warnings: list[EnvelopeWarning] = []
        hits: dict[str, list[ProviderHit]] = {}
        for p in self._providers:
            health = p.health()
            if not health.available:
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.PROVIDER_FAILED,
                        message=f"provider unavailable: {health.reason or 'no reason given'}",
                        component=p.provider_id,
                    )
                )
                continue
            try:
                hits[p.provider_id] = p.search(query, filters, limit)
            except Exception as exc:
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.PROVIDER_FAILED,
                        message=f"provider failed: {exc}",
                        component=p.provider_id,
                    )
                )
        if not hits:
            return ResultEnvelope[SearchResult].failure(
                ToolError.of(
                    ErrorCode.SEARCH_UNAVAILABLE,
                    "no search provider is available",
                    failed=[w.component for w in warnings],
                ),
                self._profile,
            )
        results = fuse_hits(hits, limit)
        if filters.source_confidence is not None:
            results = [r for r in results if r.source_confidence is filters.source_confidence]
        for r in results:
            if r.match_kind is MatchKind.INDEX_UNVERIFIED:
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.INDEX_MAPPING_UNVERIFIED,
                        message=r.match_warning or INDEX_UNVERIFIED_WARNING,
                        component=r.chunk_id,
                    )
                )
        degraded = any(w.code is ErrorCode.PROVIDER_FAILED for w in warnings)
        return ResultEnvelope[SearchResult](
            status=ResultStatus.PARTIAL if degraded else ResultStatus.OK,
            confidence=Confidence.CITED,
            profile=self._profile,
            items=results,
            warnings=warnings,
            provenance=[self._run_provenance(query)],
        )

    def upsert(self, chunks: Sequence[DocumentChunk]) -> None:
        """Forward chunks to every provider."""
        for p in self._providers:
            p.upsert(chunks)

    def delete_document(self, doc_id: str, revision: str | None = None) -> None:
        """Remove a document from every provider."""
        for p in self._providers:
            p.delete_document(doc_id, revision)

    def delete_by_source_hash(self, source_hash: str) -> None:
        """Remove chunks of a replaced file from every provider."""
        for p in self._providers:
            p.delete_by_source_hash(source_hash)

    def health(self) -> list[ProviderHealth]:
        """Health of every provider."""
        return [p.health() for p in self._providers]
