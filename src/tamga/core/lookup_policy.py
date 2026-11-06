"""Register name resolution policy: which matches are results and which are only candidates.

Layer: core (register side; used by ``register_lookup`` from Phase 3). A register lookup
must never answer with a *different* register. Therefore:

* **Results** are identity matches only: ``exact``, ``normalized``, ``prefix_stripped``
  (package-declared prefix), ``pattern`` (package-declared placeholder) and ``alias``
  (source-defined, with provenance).
* **Partial matches** (``partial_forward``, ``partial_reverse``, ``index_unverified``) name a
  different identifier. They are never results; when there is no identity match they appear
  only as ``closest`` candidates next to ``REGISTER_NOT_FOUND``.

Candidates are ordered by kind (forward > reverse > unverified index), then by name, so the
order is deterministic and independent of any provider score.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from tamga.core.enums import MATCH_KIND_SUBRANK, MATCH_TIER_RANK, MatchKind
from tamga.core.identifiers import NO_ALIASES, NO_RULES, AliasTable, IdentifierMatch, IdentifierRules, match_identifier

RESULT_KINDS: frozenset[MatchKind] = frozenset(
    {MatchKind.EXACT, MatchKind.NORMALIZED, MatchKind.PREFIX_STRIPPED, MatchKind.PATTERN, MatchKind.ALIAS}
)
"""Kinds that identify the queried register itself."""

DEFAULT_MAX_CANDIDATES = 5


@dataclass(frozen=True)
class NameMatch:
    """A known name and how it matched the query."""

    name: str
    match: IdentifierMatch

    def sort_key(self) -> tuple[int, int, str]:
        """Best first: tier, then kind sub-rank, then name."""
        m = self.match
        return (-MATCH_TIER_RANK[m.tier], -MATCH_KIND_SUBRANK[m.kind], self.name)


@dataclass(frozen=True)
class LookupResolution:
    """Outcome of resolving a query against the known register names."""

    query: str
    results: list[NameMatch] = field(default_factory=list)
    closest: list[NameMatch] = field(default_factory=list)
    """Only filled when ``results`` is empty; never to be presented as the register."""

    @property
    def found(self) -> bool:
        """True when at least one identity match exists."""
        return bool(self.results)


def resolve_register_name(
    query: str,
    names: Iterable[str],
    rules: IdentifierRules = NO_RULES,
    aliases: AliasTable = NO_ALIASES,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> LookupResolution:
    """Split matches of ``query`` over ``names`` into results and closest candidates."""
    results: list[NameMatch] = []
    partial: list[NameMatch] = []
    for name in sorted(set(names)):
        m = match_identifier(query, name, rules, aliases)
        if m is None:
            continue
        (results if m.kind in RESULT_KINDS else partial).append(NameMatch(name, m))
    results.sort(key=NameMatch.sort_key)
    if results:
        return LookupResolution(query=query, results=results)
    partial.sort(key=NameMatch.sort_key)
    return LookupResolution(query=query, closest=partial[:max_candidates])
