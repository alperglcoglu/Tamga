"""Search contracts: SearchProvider, ProviderHit, filters and the DocumentIndex interface.

Layer: core (document side). :class:`DocumentIndex` is the only search interface Core,
tools and agents see. Nothing provider-specific (tables, tokenizers, query syntax, score
scales) appears here. Concrete providers (a full-text engine, embeddings later) live in
``tamga.search`` and are discovered through :mod:`tamga.core.registry`.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.documents import DocumentChunk
from tamga.core.enums import MATCH_KIND_TIER, Confidence, MatchKind, MatchTier, SourceKind
from tamga.core.envelope import ProvenancedItem, ResultEnvelope
from tamga.core.provenance import DocumentProvenance


class ProviderCapability(StrEnum):
    """What a provider can do."""

    LEXICAL = "lexical"
    IDENTIFIER = "identifier"
    SEMANTIC = "semantic"
    PHRASE = "phrase"
    PREFIX = "prefix"


class SearchFilters(TamgaModel):
    """Filters accepted by every provider.

    ``revision=None`` means the latest revision of each document, i.e. the one no other source
    in ``platform.yaml`` lists in its ``supersedes`` (resolution implemented in Phase 2).
    """

    package_id: str | None = None
    device_id: str | None = None
    doc_kind: SourceKind | None = None
    doc_id: str | None = None
    revision: str | None = None
    section: str | None = None
    source_file: str | None = None
    source_confidence: Confidence | None = Field(
        default=None, description="Filter only; source confidence never affects ranking."
    )


class ProviderHit(TamgaModel):
    """One hit as reported by one provider; score is meaningful only within that provider."""

    provider_id: str
    provider_score: float
    provider_rank: int = Field(ge=1)
    match_tier: MatchTier
    match_kind: MatchKind | None = Field(
        default=None, description="Why an identifier matched (orders hits inside a tier); None for text hits."
    )
    chunk_id: str
    provenance: DocumentProvenance
    defines_identifier: bool = Field(
        default=False, description="Provider believes the chunk defines the queried identifier."
    )

    @model_validator(mode="after")
    def _kind_in_tier(self) -> ProviderHit:
        if self.match_kind is not None and MATCH_KIND_TIER[self.match_kind] is not self.match_tier:
            raise ValueError(f"match_kind {self.match_kind.value} does not belong to tier {self.match_tier.value}")
        return self


class ProviderHealth(TamgaModel):
    """Availability of a provider and, if unavailable, why."""

    provider_id: str
    available: bool
    reason: str | None = None
    warnings: list[str] = Field(
        default_factory=list, description="Degradations of an available provider (e.g. a disabled search layer)."
    )


class UpsertReport(TamgaModel):
    """Outcome of an idempotent upsert."""

    inserted: int = Field(ge=0)
    updated: int = Field(ge=0)


@runtime_checkable
class SearchProvider(Protocol):
    """A search backend. ``upsert`` is idempotent on ``chunk_id``."""

    @property
    def provider_id(self) -> str:
        """Stable provider id (also its entry point name)."""
        ...

    def capabilities(self) -> frozenset[ProviderCapability]:
        """Capabilities this provider offers."""
        ...

    def upsert(self, chunks: Sequence[DocumentChunk]) -> UpsertReport:
        """Insert or update chunks; an existing ``chunk_id`` is updated, never duplicated."""
        ...

    def delete_document(self, doc_id: str, revision: str | None = None) -> int:
        """Remove chunks of a document (all revisions when ``revision`` is None); returns count."""
        ...

    def delete_by_source_hash(self, source_hash: str) -> int:
        """Remove chunks produced from a file with this hash; returns count."""
        ...

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[ProviderHit]:
        """Return hits ordered by ``provider_rank`` (1 = best)."""
        ...

    def health(self) -> ProviderHealth:
        """Report availability."""
        ...


class RankingNote(StrEnum):
    """Heuristic ranking adjustments applied to a fused result."""

    DEFINITION_PRIORITY = "definition_priority"


class ProviderAttribution(TamgaModel):
    """Which provider found a fused result, at what rank and tier."""

    provider_id: str
    provider_rank: int
    provider_score: float
    match_tier: MatchTier
    match_kind: MatchKind | None = None


class DeviceApplicability(TamgaModel):
    """A statement in a multi-device document restricting a chunk's content to one device."""

    device: str = Field(min_length=1)
    applies_to_package: bool = Field(description="True when ``device`` is one of the searched package's devices.")
    heuristic: bool = Field(description="True when inferred from the sentence, not an explicit 'only'.")
    excerpt: str = Field(min_length=1)


class SearchResult(ProvenancedItem):
    """A fused, de-duplicated search result."""

    chunk_id: str
    rank: int = Field(ge=1)
    match_tier: MatchTier
    match_kind: MatchKind | None = None
    match_warning: str | None = Field(
        default=None, description="e.g. 'index mapping not verified' for kind index_unverified."
    )
    found_by: list[ProviderAttribution] = Field(min_length=1)
    fusion_score: float | None = Field(
        default=None,
        description="RRF score within the tier; None when a single provider ranked it.",
    )
    source_confidence: Confidence
    ranking_notes: list[RankingNote] = Field(default_factory=list)
    device_notes: list[DeviceApplicability] = Field(
        default_factory=list,
        description="Device restrictions in the chunk; one for another device also adds a DEVICE_SPECIFIC warning.",
    )
    ranking_confidence: Confidence = Field(
        default=Confidence.EXACT,
        description="'heuristic' when a heuristic (e.g. definition priority) changed the order.",
    )
    provenance: DocumentProvenance


@runtime_checkable
class DocumentIndex(Protocol):
    """The external search interface; hides providers and fusion."""

    def search(self, query: str, filters: SearchFilters, limit: int) -> ResultEnvelope[SearchResult]:
        """Search all providers and fuse; ``partial`` when one fails, error when all fail."""
        ...

    def upsert(self, chunks: Sequence[DocumentChunk]) -> None:
        """Forward chunks to every provider (idempotent)."""
        ...

    def delete_document(self, doc_id: str, revision: str | None = None) -> None:
        """Remove a document from every provider."""
        ...

    def delete_by_source_hash(self, source_hash: str) -> None:
        """Remove chunks of a replaced file from every provider."""
        ...

    def health(self) -> list[ProviderHealth]:
        """Health of every provider."""
        ...
