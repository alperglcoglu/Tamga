"""Search across the indexed platform packages and add the caller-facing extras.

Layer: application. One FTS5 provider per package (provider id ``fts5:<package>``) is fused by
:class:`~tamga.core.search_fusion.FederatedDocumentIndex`; nothing here ranks results itself. On
top of the fused envelope this module adds:

* a ``CAPABILITY_MISSING`` warning when a provider runs without the trigram layer;
* a ``SOURCE_CONFLICT`` warning when a document has several indexed revisions and no
  ``supersedes`` link decides the latest (every such revision is searched);
* ``device_notes`` on each result: statements in a multi-device document (``doc_id`` ``X1/X2``)
  that restrict the chunk's content to one device; one for another device than the package's adds a
  ``DEVICE_SPECIFIC`` warning (a warning code: the status stays ``ok``);
* *closest candidates* when an identifier query has no result: identity-free partial matches
  first (Core lookup policy), then similar spellings. They are suggestions, never results.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from tamga.core.enums import Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning, ResultEnvelope
from tamga.core.errors import ErrorCode, ToolError, WarningCode
from tamga.core.identifiers import AliasTable, normalize
from tamga.core.lookup_policy import resolve_register_name
from tamga.core.search import DeviceApplicability, SearchFilters, SearchResult
from tamga.core.search_fusion import FederatedDocumentIndex
from tamga.platform.build import Package, open_provider
from tamga.platform.device_notes import DeviceNote, notes_for
from tamga.search.fts5 import Fts5SearchProvider
from tamga.search.query import TermKind, split_query

MAX_CANDIDATES = 5


@dataclass(frozen=True)
class Candidate:
    """A suggested identifier and why it was suggested."""

    name: str
    reason: str


@dataclass
class SearchOutcome:
    """Fused envelope plus excerpts and suggestions."""

    envelope: ResultEnvelope[SearchResult]
    excerpts: dict[str, str] = field(default_factory=dict)
    closest: list[Candidate] = field(default_factory=list)


def _closest(
    query: str, providers: list[tuple[Package, Fts5SearchProvider]], filters: SearchFilters
) -> list[Candidate]:
    out: list[Candidate] = []
    for pkg, provider in providers:
        rules = pkg.manifest.package.identifier_rules()
        known = provider.known_identifiers(filters)
        res = resolve_register_name(query, known, rules, AliasTable(()), MAX_CANDIDATES)
        out += [Candidate(m.name, m.match.kind.value) for m in res.closest]
        keys = {normalize(k, rules.placeholder_tokens).key: k for k in known}
        qkey = normalize(query, rules.placeholder_tokens).key
        for key in difflib.get_close_matches(qkey, list(keys), n=MAX_CANDIDATES, cutoff=0.75):
            out.append(Candidate(keys[key], "similar_spelling"))
    seen: dict[str, Candidate] = {}
    for c in out:
        seen.setdefault(c.name, c)
    return list(seen.values())[:MAX_CANDIDATES]


def search_packages(
    packages: list[Package],
    query: str,
    filters: SearchFilters,
    limit: int,
    profile: Profile = Profile.STANDARD,
) -> SearchOutcome:
    """Search ``packages`` (respecting ``filters.package_id``) and fuse the results."""
    # A package without documents has nothing to index; it is not a failing provider.
    selected = [
        p
        for p in packages
        if (filters.package_id is None or p.id == filters.package_id) and any(s.kind.is_pdf for s in p.manifest.sources)
    ]
    providers = [(p, open_provider(p, create=False, provider_id=f"fts5:{p.id}")) for p in selected]
    if not providers:
        error = ToolError.of(ErrorCode.SEARCH_UNAVAILABLE, "no indexed platform package matches the request")
        return SearchOutcome(ResultEnvelope[SearchResult].failure(error, profile))
    try:
        envelope = FederatedDocumentIndex([prov for _, prov in providers], profile).search(query, filters, limit)
        if envelope.status is ResultStatus.ERROR:
            return SearchOutcome(envelope)
        extra: list[EnvelopeWarning] = []
        for pkg, prov in providers:
            health = prov.health()
            if not health.available:
                continue
            for w in health.warnings:
                extra.append(EnvelopeWarning(code=ErrorCode.CAPABILITY_MISSING, message=w, component=prov.provider_id))
            for doc_id, heads in sorted(prov.revisions.ambiguous(prov.revisions_by_document(filters)).items()):
                if filters.revision is None:
                    extra.append(
                        EnvelopeWarning(
                            code=ErrorCode.SOURCE_CONFLICT,
                            message=(
                                f"{doc_id} has revisions {', '.join(heads)} and no 'supersedes' link decides the "
                                f"latest; results from every one are shown (package {pkg.id})"
                            ),
                            component=prov.provider_id,
                        )
                    )
        if extra:
            envelope = envelope.model_copy(update={"warnings": [*envelope.warnings, *extra]})
        excerpts: dict[str, str] = {}
        by_id = {prov.provider_id: (pkg, prov) for pkg, prov in providers}
        items: list[SearchResult] = []
        device_warnings: list[EnvelopeWarning] = []
        for item in envelope.items:
            found: list[DeviceNote] = []
            for attribution in item.found_by:
                pkg, prov = by_id[attribution.provider_id]
                text = prov.chunk_text(item.chunk_id)
                if text is not None:
                    excerpts[item.chunk_id] = text
                    found = notes_for(pkg, item.provenance, text)
                    break
            applicability = [
                DeviceApplicability(
                    device=n.device, applies_to_package=n.applies_to_package, heuristic=n.heuristic, excerpt=n.excerpt
                )
                for n in found
            ]
            items.append(item.model_copy(update={"device_notes": applicability}) if applicability else item)
            device_warnings += [
                EnvelopeWarning(
                    code=WarningCode.DEVICE_SPECIFIC,
                    message=f"content for {n.device} only, not this package's device: …{n.excerpt[-200:]}",
                    component=item.chunk_id,
                )
                for n in applicability
                if not n.applies_to_package
            ]
        if device_warnings or items != envelope.items:
            envelope = envelope.model_copy(update={"items": items, "warnings": [*envelope.warnings, *device_warnings]})
        closest: list[Candidate] = []
        has_identifier = any(
            t.kind is not TermKind.WORD for t in split_query(query, selected[0].manifest.package.identifier_rules())
        )
        if not envelope.items and has_identifier:
            closest = _closest(query, [(p, prov) for p, prov in providers if prov.health().available], filters)
        return SearchOutcome(envelope, excerpts, closest)
    finally:
        for _, prov in providers:
            prov.close()
