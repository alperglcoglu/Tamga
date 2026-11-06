"""Identifier normalization and match-tier classification.

Layer: core (shared by register lookup and document search). Core knows no naming
convention of any vendor: vendor prefixes and placeholder letters come only from the
platform package (``PackageInfo.identifier_rules()``) as an :class:`IdentifierRules`.
Without rules, nothing is stripped and nothing is a placeholder. Rules:

| # | Rule | Example | Result |
|---|------|---------|--------|
| 1 | Separators ``_ . -> ::`` and whitespace unify; case folds to upper | ``GPIOA_MODER``, ``GPIOA.MODER``, ``gpioa->MODER``, ``gpioa_moder`` | same key ``GPIOA_MODER`` (tier normalized; exact only for identical text) |
| 2 | Vendor prefixes declared by the *package* are stripped | package declares ``VNDR_``: ``VNDR_CTRL0`` vs ``CTRL0`` | normalized, never exact; Core embeds no prefix list |
| 3 | Array/instance indices are never dropped | ``ECAP1`` vs ``ECAP`` | no match at any tier |
| 4 | Placeholder names match as patterns (letters declared by the package) | package declares ``x``: ``GPIOx_MODER`` vs ``GPIOA_MODER`` | normalized (pattern) |
| 5 | Contiguous token sub-sequence | ``MODER`` vs ``GPIOA_MODER`` | partial |

A placeholder is a run of lower-case letters from the package's ``placeholder_tokens``
inside an otherwise upper-case token (``GPIOx``, ``TIMx_CCRy``). All-lower-case tokens
(``gpioa``) are plain names, not placeholders.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from tamga.core.enums import MatchTier

_SEPARATORS = re.compile(r"->|::|[._\s\[\]]+")
_PLACEHOLDER_REGEX = "[A-Z0-9]+"


@dataclass(frozen=True)
class IdentifierRules:
    """Naming conventions of one platform package; never hard-coded in Core.

    Build it from the package manifest with ``PackageInfo.identifier_rules()``. The empty
    default means: no prefix is stripped and no letter is a placeholder.
    """

    vendor_prefixes: tuple[str, ...] = ()
    placeholder_tokens: tuple[str, ...] = ()


NO_RULES = IdentifierRules()


@dataclass(frozen=True)
class NormalizedIdentifier:
    """Normalized form of an identifier."""

    raw: str
    tokens: tuple[str, ...]
    """Upper-case tokens; placeholder runs are rendered as ``{x}``."""
    pattern: re.Pattern[str] | None
    """Full-match regex over normalized keys when the identifier contains placeholders."""

    @property
    def key(self) -> str:
        """Canonical key, e.g. ``GPIOA_MODER`` or ``GPIO{x}_MODER``."""
        return "_".join(self.tokens)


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
    """Normalize ``raw`` (rule 1 and rule 4); prefixes are handled by :func:`strip_prefix`."""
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


def _variants(ident: NormalizedIdentifier, prefixes: Sequence[str]) -> list[NormalizedIdentifier]:
    stripped = strip_prefix(ident, prefixes)
    return [ident] if stripped is None else [ident, stripped]


def _is_subsequence(needle: tuple[str, ...], hay: tuple[str, ...]) -> bool:
    n = len(needle)
    return 0 < n < len(hay) and any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def match_tier(query: str, candidate: str, rules: IdentifierRules = NO_RULES) -> MatchTier | None:
    """Classify how ``candidate`` matches ``query`` under a package's ``rules``.

    Returns ``None`` when it does not match. ``rules`` should come from
    ``PackageInfo.identifier_rules()``; the default applies no vendor convention.
    """
    if query.strip() == candidate.strip():
        return MatchTier.EXACT_IDENTIFIER
    q_all = _variants(normalize(query, rules.placeholder_tokens), rules.vendor_prefixes)
    c_all = _variants(normalize(candidate, rules.placeholder_tokens), rules.vendor_prefixes)
    for q in q_all:
        for c in c_all:
            if q.tokens == c.tokens:
                return MatchTier.NORMALIZED_IDENTIFIER
            if q.pattern is not None and c.pattern is None and q.pattern.fullmatch(c.key):
                return MatchTier.NORMALIZED_IDENTIFIER
            if c.pattern is not None and q.pattern is None and c.pattern.fullmatch(q.key):
                return MatchTier.NORMALIZED_IDENTIFIER
    for q in q_all:
        for c in c_all:
            if _is_subsequence(q.tokens, c.tokens):
                return MatchTier.PARTIAL_IDENTIFIER
    return None
