"""PDF text clean-up and identifier extraction.

Layer: sources/documents. Used by the PDF document parser only.

* :func:`normalize_text` repairs extraction artefacts: typographic ligatures (``ﬁ`` → ``fi``),
  soft hyphens (a word they break at a line end is rejoined), zero-width characters,
  non-breaking spaces/hyphens and full-width underscores.
* :func:`join_split_identifiers` rejoins identifiers broken at a line end: a line ending in
  ``_`` continues on the next line (``FAKE_CTRL_`` + ``STATUS`` → ``FAKE_CTRL_STATUS``); a line
  ending in ``-`` is rejoined without the hyphen when the joined word is a known identifier or
  both halves look like upper-case identifier fragments (prose hyphenation is left alone).
* :func:`extract_identifiers` finds register, block, field, function and macro names: every
  known name of the package vocabulary (exact, normalized or vendor-prefix-stripped spelling) and
  every token that looks like an identifier on its own (contains ``_``, mixes upper-case letters
  and digits, or is a placeholder name such as ``GPIOx_MODER`` under the package's rules).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from tamga.core.identifiers import IdentifierRules, normalize, strip_prefix

_CHAR_MAP = {
    "ﬀ": "ff",
    "ﬁ": "fi",
    "ﬂ": "fl",
    "ﬃ": "ffi",
    "ﬄ": "ffl",
    "ﬅ": "st",
    "ﬆ": "st",
    "­": "",  # soft hyphen
    "​": "",  # zero-width space
    "‌": "",
    "‍": "",
    "﻿": "",
    " ": " ",  # no-break space
    " ": " ",
    " ": " ",
    "‑": "-",  # non-breaking hyphen
    "＿": "_",  # full-width low line
    "‐": "-",
    "\ufffe": "",  # PDFium marks a soft line-break hyphen with U+FFFE
}
_TRANS = str.maketrans(_CHAR_MAP)
_SOFT_BREAK = re.compile("[\u00ad\ufffe][ \t]*\n[ \t]*")

IDENT_TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*(?:\[\d+\])?(?![A-Za-z0-9_\[])")
_UNDERSCORE_BREAK = re.compile(r"([A-Za-z0-9]_)[ \t]*\n[ \t]*(?=[A-Za-z0-9])")
_HYPHEN_BREAK = re.compile(r"([A-Za-z0-9_]+)-[ \t]*\n[ \t]*([A-Za-z0-9_]+)")
_UPPER_FRAGMENT = re.compile(r"^[A-Z0-9_]+$")


def normalize_text(text: str) -> str:
    """Replace ligatures and invisible/look-alike characters; keep line structure.

    A soft hyphen at a line end (U+00AD, or U+FFFE as PDFium emits it) marks a word broken by
    hyphenation, so the word is rejoined there (``elec<soft hyphen>\\ntrodes`` → ``electrodes``).
    """
    text = _SOFT_BREAK.sub("", text)
    return text.translate(_TRANS)


@dataclass(frozen=True)
class Vocabulary:
    """Known identifiers indexed by every spelling key they can be matched under."""

    rules: IdentifierRules
    keys: frozenset[str]

    @classmethod
    def build(cls, names: Iterable[str], rules: IdentifierRules) -> Vocabulary:
        """Index ``names`` by normalized key and by vendor-prefix-stripped key."""
        keys: set[str] = set()
        for name in names:
            keys.update(spelling_keys(name, rules))
        return cls(rules=rules, keys=frozenset(keys))

    def knows(self, token: str) -> bool:
        """True when ``token`` is a spelling of a known identifier."""
        return any(k in self.keys for k in spelling_keys(token, self.rules))


def spelling_keys(name: str, rules: IdentifierRules) -> set[str]:
    """Normalized key and, if a package prefix applies, the stripped key."""
    n = normalize(name, rules.placeholder_tokens)
    keys = {n.key}
    stripped = strip_prefix(n, rules.vendor_prefixes)
    if stripped is not None:
        keys.add(stripped.key)
    return keys


def join_split_identifiers(text: str, vocabulary: Vocabulary) -> str:
    """Rejoin identifiers broken at a line end (see module docstring)."""
    text = _UNDERSCORE_BREAK.sub(r"\1", text)

    def hyphen(m: re.Match[str]) -> str:
        left, right = m.group(1), m.group(2)
        joined = left + right
        if vocabulary.knows(joined) or (_UPPER_FRAGMENT.match(left) and _UPPER_FRAGMENT.match(right)):
            return joined
        return m.group(0)

    return _HYPHEN_BREAK.sub(hyphen, text)


def _is_placeholder_name(token: str, rules: IdentifierRules) -> bool:
    if not rules.placeholder_tokens:
        return False
    return normalize(token, rules.placeholder_tokens).pattern is not None


def looks_like_identifier(token: str, rules: IdentifierRules) -> bool:
    """True for tokens that are identifiers by their shape alone."""
    if len(token) < 2:
        return False
    letters = [c for c in token if c.isalpha()]
    if not letters:
        return False
    has_upper = any(c.isupper() for c in letters)
    if "_" in token.strip("_") and has_upper:
        return True
    if "[" in token and has_upper:
        return True
    if any(c.isdigit() for c in token) and all(c.isupper() for c in letters):
        return True
    return _is_placeholder_name(token, rules)


def extract_identifiers(text: str, vocabulary: Vocabulary) -> list[str]:
    """Identifiers in ``text`` in first-occurrence order (original spelling, de-duplicated)."""
    seen: dict[str, None] = {}
    for m in IDENT_TOKEN.finditer(text):
        token = m.group(0)
        if token in seen:
            continue
        # Known names count only in upper-case spelling: prose words ("status") are not names.
        known = token.upper() == token and vocabulary.knows(token)
        if known or looks_like_identifier(token, vocabulary.rules):
            seen[token] = None
    return list(seen)


def count_occurrences(text: str, token: str) -> int:
    """Occurrences of ``token`` as a whole identifier in ``text``."""
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])"
    return len(re.findall(pattern, text))
