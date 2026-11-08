"""Latest-revision resolution from the explicit ``supersedes`` links of ``platform.yaml``.

Layer: search. A revision is *superseded* when another source of the same ``doc_id`` lists it in
``supersedes``. Searches without a revision filter hide superseded revisions. The revision string
itself is never compared. A document whose indexed revisions have more than one un-superseded
revision (no links declared for them) is *ambiguous*: every such revision stays visible and the
caller warns about it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from tamga.core.platform_package import PlatformManifest


@dataclass(frozen=True)
class RevisionIndex:
    """``(doc_id, revision)`` pairs that some other source supersedes."""

    superseded: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def from_links(cls, links: Iterable[tuple[str, str, Iterable[str]]]) -> RevisionIndex:
        """Build from ``(doc_id, revision, supersedes)`` triples."""
        return cls(frozenset((doc_id, old) for doc_id, _rev, olds in links for old in olds))

    @classmethod
    def from_manifests(cls, manifests: Iterable[PlatformManifest]) -> RevisionIndex:
        """Build from the sources of one or more manifests."""
        return cls.from_links(
            (s.doc_id, s.revision, s.supersedes)
            for m in manifests
            for s in m.sources
            if s.doc_id is not None and s.revision is not None
        )

    def is_superseded(self, doc_id: str, revision: str | None) -> bool:
        """True when ``revision`` of ``doc_id`` is replaced by a newer one."""
        return revision is not None and (doc_id, revision) in self.superseded

    def ambiguous(self, revisions_by_doc: dict[str, set[str | None]]) -> dict[str, list[str]]:
        """Documents whose visible revisions have more than one head (no supersedes link decides)."""
        out: dict[str, list[str]] = {}
        for doc_id, revs in revisions_by_doc.items():
            heads = sorted(r for r in revs if r is not None and not self.is_superseded(doc_id, r))
            if len(heads) > 1:
                out[doc_id] = heads
        return out
