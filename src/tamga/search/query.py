"""Split a user query into identifier candidates and plain words.

Layer: search. The query is never passed to a search engine as syntax: identifiers are matched
through the identifier tables and words are quoted one by one for the full-text engine.

* **strong** identifier: shape alone makes it a name (contains ``_ . -> ::`` or a bracket index,
  mixes letters and digits with upper-case letters, or is a placeholder name under the package's
  rules). Searched only in the identifier layers, never in full text, so a name that no document
  contains yields no hits instead of near-misses.
* **weak** identifier: an all-upper-case word (``ADC``) or a word that is a known identifier key in
  the index (``fkafecon``). Searched in the identifier layers *and* in full text.
* **word**: everything else, searched in full text only (stop words dropped).

A query without strong identifiers and with two or more non-stop-word terms is *natural language*
(:func:`is_natural_language`); the provider then treats weak terms as words unless the index defines them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from tamga.core.identifiers import IdentifierRules
from tamga.sources.documents.text import looks_like_identifier

_TERM = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:(?:\.|->|::)[A-Za-z_][A-Za-z0-9_]*)*(?:\[\d+\])?|\w+", re.UNICODE)
STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
        "should",
        "must",
        "into",
        "about",
    }
)


class TermKind(StrEnum):
    """Role of a query term."""

    STRONG = "strong"
    WEAK = "weak"
    WORD = "word"


@dataclass(frozen=True)
class QueryTerm:
    """One query term and its role."""

    text: str
    kind: TermKind


def split_query(query: str, rules: IdentifierRules) -> list[QueryTerm]:
    """Classify every term of ``query`` (de-duplicated, in order)."""
    out: list[QueryTerm] = []
    seen: set[str] = set()
    for m in _TERM.finditer(query):
        text = m.group(0)
        if text in seen:
            continue
        seen.add(text)
        # In a query any inner separator marks a name, whatever the case (``fake.ctrl0``, ``fake_ctrl0``).
        separated = any(sep in text.strip("_") for sep in ("_", ".", "->", "::")) and text[0].isalpha()
        if separated or looks_like_identifier(text, rules):
            out.append(QueryTerm(text, TermKind.STRONG))
        elif len(text) >= 2 and text.isalpha() and text.isupper():
            out.append(QueryTerm(text, TermKind.WEAK))
        else:
            out.append(QueryTerm(text, TermKind.WORD))
    return out


def is_natural_language(terms: list[QueryTerm]) -> bool:
    """True for a phrase: no strong identifier and at least two non-stop-word terms."""
    if any(t.kind is TermKind.STRONG for t in terms):
        return False
    return sum(1 for t in terms if t.text.lower() not in STOP_WORDS) >= 2


def fts_words(terms: list[QueryTerm]) -> str | None:
    """Quoted, OR-joined full-text expression of weak terms and words; ``None`` when empty."""
    words: list[str] = []
    for t in terms:
        if t.kind is TermKind.STRONG:
            continue
        for w in re.findall(r"\w+", t.text, re.UNICODE):
            lw = w.lower()
            if lw not in STOP_WORDS and lw not in words:
                words.append(lw)
    if not words:
        return None
    return " OR ".join('"' + w.replace('"', '""') + '"' for w in words)
