"""Identifier normalization and match classification (tier + kind).

Layer: core (shared by register lookup and document search). Core knows no naming
convention of any vendor: vendor prefixes and placeholder letters come only from the
platform package (``PackageInfo.identifier_rules()``) as an :class:`IdentifierRules`.
Without rules, nothing is stripped and nothing is a placeholder. Equivalences that a source
defines explicitly (e.g. SVD dim/dimIndex expansion) arrive as :class:`IdentifierAlias`
records with provenance. Rules:

| # | Rule | Example | Result (tier / kind) |
|---|------|---------|--------|
| 1 | Separators ``_ . -> ::`` and whitespace unify; case folds to upper | ``GPIOA_MODER``, ``GPIOA.MODER``, ``gpioa->MODER``, ``gpioa_moder`` | normalized / normalized (exact only for identical text) |
| 2 | Vendor prefixes declared by the *package* are stripped | package declares ``VNDR_``: ``VNDR_CTRL0`` vs ``CTRL0`` | normalized / prefix_stripped; Core embeds no prefix list |
| 3 | Array/instance indices are never dropped | ``ECAP1`` vs ``ECAP`` | no match at any tier |
| 4 | Placeholder names match as patterns (letters declared by the package) | package declares ``x``: ``GPIOx_MODER`` vs ``GPIOA_MODER`` | normalized / pattern |
| 5 | Query tokens form a contiguous run of the candidate | ``MODER`` vs ``GPIOA_MODER`` | partial / partial_forward |
| 6 | Candidate equals a contiguous run of the query's tokens (token boundaries only) | ``CR1`` vs ``TIM2_CR1``; ``CR`` vs ``TIM2_CR1`` does not match | partial / partial_reverse (below rule 5) |
| 7 | Bracket index vs numbered name is not equivalent by itself | ``ECAP[1]`` vs ``ECAP1`` (or ``ECAP0``, ``ECAP2``, ``ECAP_1``) | partial / index_unverified + warning |
| 8 | A source-defined alias makes them equivalent | SVD dim expansion records ``ECAP[1]`` = ``ECAP1`` | normalized / alias (with the alias provenance) |

Rule 7 accepts the same number and its neighbours (0- vs 1-based numbering), always with the
"index mapping not verified" warning, because the index base depends on the source.

A placeholder is a run of lower-case letters from the package's ``placeholder_tokens``
inside an otherwise upper-case token (``GPIOx``, ``TIMx_CCRy``). All-lower-case tokens
(``gpioa``) are plain names, not placeholders.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.enums import MATCH_KIND_TIER, MatchKind, MatchTier
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, Provenance

_SEPARATORS = re.compile(r"->|::|[._\s]+")
_PLACEHOLDER_REGEX = "[A-Z0-9]+"
_BRACKET_TOKEN = re.compile(r"^(?P<base>[^\[\]]+)\[(?P<index>\d+)\]$")

INDEX_UNVERIFIED_WARNING = "index mapping not verified: no source defines this bracket-index equivalence"


@dataclass(frozen=True)
class IdentifierRules:
    """Naming conventions of one platform package; never hard-coded in Core.

    Build it from the package manifest with ``PackageInfo.identifier_rules()``. The empty
    default means: no prefix is stripped and no letter is a placeholder.
    """

    vendor_prefixes: tuple[str, ...] = ()
    placeholder_tokens: tuple[str, ...] = ()


NO_RULES = IdentifierRules()


class AliasRule(StrEnum):
    """How a source defines an identifier equivalence."""

    SVD_DIM_EXPANSION = "svd_dim_expansion"
    """``dim``/``dimIndex`` expansion of an SVD array (e.g. ``X[%s]`` → ``X0``, ``X1``)."""
    SOURCE_DECLARED = "source_declared"
    """A structural source states the equivalence explicitly."""


def _rooted_in_documents(p: Provenance) -> bool:
    if isinstance(p, DocumentProvenance):
        return True
    if isinstance(p, DerivedProvenance):
        return all(_rooted_in_documents(b) for b in p.based_on)
    return False


class IdentifierAlias(TamgaModel):
    """An equivalence of two identifiers that a source defines; never inferred by Core."""

    alias: str = Field(min_length=1)
    canonical: str = Field(min_length=1)
    rule: AliasRule
    provenance: Provenance

    @model_validator(mode="after")
    def _sourced(self) -> IdentifierAlias:
        if not _rooted_in_documents(self.provenance):
            raise ValueError("an identifier alias must come from a source document (or be derived from one)")
        if self.alias.strip() == self.canonical.strip():
            raise ValueError("alias and canonical name must differ")
        return self


class AliasTable:
    """Lookup of source-defined aliases by normalized key (symmetric)."""

    def __init__(self, aliases: Sequence[IdentifierAlias] = (), rules: IdentifierRules = NO_RULES) -> None:
        self._pairs: dict[frozenset[str], IdentifierAlias] = {}
        for a in aliases:
            ka = normalize(a.alias, rules.placeholder_tokens).key
            kc = normalize(a.canonical, rules.placeholder_tokens).key
            self._pairs[frozenset({ka, kc})] = a

    def lookup(self, key_a: str, key_b: str) -> IdentifierAlias | None:
        """Alias linking two normalized keys, if a source defined one."""
        if key_a == key_b:
            return None
        return self._pairs.get(frozenset({key_a, key_b}))


NO_ALIASES = AliasTable()


@dataclass(frozen=True)
class NormalizedIdentifier:
    """Normalized form of an identifier."""

    raw: str
    tokens: tuple[str, ...]
    """Upper-case tokens; placeholder runs are rendered as ``{x}``; bracket indices are kept."""
    pattern: re.Pattern[str] | None
    """Full-match regex over normalized keys when the identifier contains placeholders."""

    @property
    def key(self) -> str:
        """Canonical key, e.g. ``GPIOA_MODER``, ``GPIO{x}_MODER`` or ``ECAP[1]``."""
        return "_".join(self.tokens)


@dataclass(frozen=True)
class IdentifierMatch:
    """Result of matching a candidate against a query."""

    kind: MatchKind
    alias: IdentifierAlias | None = None
    warning: str | None = None

    @property
    def tier(self) -> MatchTier:
        """Tier implied by the kind."""
        return MATCH_KIND_TIER[self.kind]


def _split(raw: str) -> list[str]:
    return [t for t in _SEPARATORS.split(raw.strip()) if t]


def _token_parts(token: str, placeholders: frozenset[str]) -> tuple[str, str] | None:
    """Return (display, regex) for a placeholder token, ``None`` for a plain token."""
    has_upper = any(c.isupper() for c in token)
    lowers = [c for c in token if c.islower()]
    if not has_upper or not lowers or not all(c in placeholders for c in lowers):
        return None
    display: list[str] = []
    regex: list[str] = []
    for chunk in re.findall(r"[a-z]+|[^a-z]+", token):
        if chunk.islower():
            display.append("{" + chunk + "}")
            regex.append(_PLACEHOLDER_REGEX)
        else:
            display.append(chunk.upper())
            regex.append(re.escape(chunk.upper()))
    return "".join(display), "".join(regex)


def normalize(raw: str, placeholder_tokens: Sequence[str] = ()) -> NormalizedIdentifier:
    """Normalize ``raw`` (rules 1 and 4); prefixes are handled by :func:`strip_prefix`."""
    placeholders = frozenset(placeholder_tokens)
    tokens: list[str] = []
    regex_parts: list[str] = []
    is_pattern = False
    for tok in _split(raw):
        parts = _token_parts(tok, placeholders)
        if parts is None:
            tokens.append(tok.upper())
            regex_parts.append(re.escape(tok.upper()))
        else:
            is_pattern = True
            tokens.append(parts[0])
            regex_parts.append(parts[1])
    pattern = re.compile("_".join(regex_parts)) if is_pattern else None
    return NormalizedIdentifier(raw=raw, tokens=tuple(tokens), pattern=pattern)


def strip_prefix(ident: NormalizedIdentifier, vendor_prefixes: Sequence[str]) -> NormalizedIdentifier | None:
    """Return ``ident`` without the longest matching package-declared prefix (rule 2)."""
    best: tuple[str, ...] | None = None
    for prefix in vendor_prefixes:
        ptoks = tuple(t.upper() for t in _split(prefix))
        matches = bool(ptoks) and len(ident.tokens) > len(ptoks) and ident.tokens[: len(ptoks)] == ptoks
        if matches and (best is None or len(ptoks) > len(best)):
            best = ptoks
    if best is None:
        return None
    rest = ident.tokens[len(best) :]
    pattern = None
    if ident.pattern is not None:
        pattern = re.compile(
            "_".join(_PLACEHOLDER_REGEX.join(re.escape(p) for p in re.split(r"\{[a-z]+\}", t)) for t in rest)
        )
    return NormalizedIdentifier(raw=ident.raw, tokens=rest, pattern=pattern)


def _variants(ident: NormalizedIdentifier, prefixes: Sequence[str]) -> list[tuple[NormalizedIdentifier, bool]]:
    """The identifier and, if a package prefix applies, its stripped form (flag = stripped)."""
    stripped = strip_prefix(ident, prefixes)
    return [(ident, False)] if stripped is None else [(ident, False), (stripped, True)]


def _is_run(needle: tuple[str, ...], hay: tuple[str, ...]) -> bool:
    """True when ``needle`` equals a contiguous, strictly shorter run of ``hay`` tokens."""
    n = len(needle)
    return 0 < n < len(hay) and any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def _index_regex(ident: NormalizedIdentifier) -> re.Pattern[str] | None:
    """Regex for numbered spellings of bracket-indexed tokens (rule 7), or ``None``."""
    parts: list[str] = []
    found = False
    for tok in ident.tokens:
        m = _BRACKET_TOKEN.match(tok)
        if m is None:
            parts.append(re.escape(tok))
            continue
        found = True
        n = int(m.group("index"))
        numbers = "|".join(str(k) for k in sorted({max(n - 1, 0), n, n + 1}))
        parts.append(f"{re.escape(m.group('base'))}_?(?:{numbers})")
    return re.compile("_".join(parts)) if found else None


def match_identifier(
    query: str,
    candidate: str,
    rules: IdentifierRules = NO_RULES,
    aliases: AliasTable = NO_ALIASES,
) -> IdentifierMatch | None:
    """Classify how ``candidate`` matches ``query`` under a package's ``rules`` and source aliases.

    Returns ``None`` when it does not match. ``rules`` should come from
    ``PackageInfo.identifier_rules()``; ``aliases`` from the register database.
    """
    if query.strip() == candidate.strip():
        return IdentifierMatch(MatchKind.EXACT)
    q_all = _variants(normalize(query, rules.placeholder_tokens), rules.vendor_prefixes)
    c_all = _variants(normalize(candidate, rules.placeholder_tokens), rules.vendor_prefixes)
    for q, q_stripped in q_all:
        for c, c_stripped in c_all:
            if q.tokens == c.tokens:
                return IdentifierMatch(MatchKind.PREFIX_STRIPPED if q_stripped or c_stripped else MatchKind.NORMALIZED)
    for q, _ in q_all:
        for c, _ in c_all:
            if q.pattern is not None and c.pattern is None and q.pattern.fullmatch(c.key):
                return IdentifierMatch(MatchKind.PATTERN)
            if c.pattern is not None and q.pattern is None and c.pattern.fullmatch(q.key):
                return IdentifierMatch(MatchKind.PATTERN)
    for q, _ in q_all:
        for c, _ in c_all:
            alias = aliases.lookup(q.key, c.key)
            if alias is not None:
                return IdentifierMatch(MatchKind.ALIAS, alias=alias)
    for q, _ in q_all:
        for c, _ in c_all:
            if _is_run(q.tokens, c.tokens):
                return IdentifierMatch(MatchKind.PARTIAL_FORWARD)
    for q, _ in q_all:
        for c, _ in c_all:
            if _is_run(c.tokens, q.tokens):
                return IdentifierMatch(MatchKind.PARTIAL_REVERSE)
    for q, _ in q_all:
        for c, _ in c_all:
            q_rx, c_rx = _index_regex(q), _index_regex(c)
            if (q_rx is not None and c_rx is None and q_rx.fullmatch(c.key)) or (
                c_rx is not None and q_rx is None and c_rx.fullmatch(q.key)
            ):
                return IdentifierMatch(MatchKind.INDEX_UNVERIFIED, warning=INDEX_UNVERIFIED_WARNING)
    return None


def match_tier(
    query: str, candidate: str, rules: IdentifierRules = NO_RULES, aliases: AliasTable = NO_ALIASES
) -> MatchTier | None:
    """Tier of :func:`match_identifier`, or ``None`` when it does not match."""
    m = match_identifier(query, candidate, rules, aliases)
    return None if m is None else m.tier
