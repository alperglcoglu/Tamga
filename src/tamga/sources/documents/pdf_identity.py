"""Recognize a PDF's document kind, document id and revision from metadata and first pages.

Layer: sources/documents. Used by ``platform init`` to propose the ``kind``, ``doc_id`` and
``revision`` of a PDF source. Every proposal says whether it is certain: a value read from an
explicit label (``Document Number: X``, ``Rev. B``) or from a single, unambiguous kind phrase in
the title is certain; anything else (a part number guessed from the title, a kind phrase that
competes with another one, the file name) is not, and init asks the user (or records the
assumption with ``--non-interactive``). A kind already recorded in ``platform.yaml`` reaches the
parser through ``ParseContext.source_kind`` and is never re-guessed.

Kind phrases (first match per phrase group):

| Kind | Phrases |
|---|---|
| errata | ``errata``, ``silicon anomal``, ``anomaly list`` |
| app note | ``application note``, ``AN-<n>`` |
| reference manual | ``reference manual`` (incl. *technical reference manual*) |
| user guide | ``user guide``, ``user's guide``, ``UG-<n>`` |
| datasheet | ``data sheet``, ``datasheet`` |
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tamga.core.enums import SourceKind
from tamga.sources.documents.pdf_backend import PdfDocumentHandle

_FIRST_PAGES = 2
_MARGIN_LINES = 4

_KIND_PATTERNS: list[tuple[SourceKind, str, re.Pattern[str]]] = [
    (SourceKind.PDF_ERRATA, "errata", re.compile(r"\berrata\b|silicon anomal|anomaly list", re.I)),
    (SourceKind.PDF_APP_NOTE, "app note", re.compile(r"application note|\bAN-\d+\b", re.I)),
    (SourceKind.PDF_REFERENCE_MANUAL, "reference manual", re.compile(r"reference manual", re.I)),
    (SourceKind.PDF_USER_GUIDE, "user guide", re.compile(r"user'?s? guide|\bUG-\d+\b", re.I)),
    (SourceKind.PDF_DATASHEET, "datasheet", re.compile(r"\bdata\s?sheet\b", re.I)),
]

_DOC_NUMBER_LABEL = re.compile(
    r"(?:literature|document|doc\.?)\s*(?:number|no\.?|#)\s*:?\s*([A-Z0-9][A-Z0-9_-]{3,})", re.I
)
_STYLE_ID = re.compile(r"\b((?:AN|UG|RM|DS|UM|ES|PM|TN|SPNU|SPRU|SLAU|SPMS)-?\d{3,6}[A-Z]?)\b")
_PART_NUMBER = re.compile(r"\b([A-Z]{2,6}-?\d{2,6}[A-Z0-9-]*)\b")
_REVISION = re.compile(r"\bRev(?:ision)?\.?\s*:?\s*([A-Z0-9]{1,3})\b")


@dataclass(frozen=True)
class Proposal:
    """A proposed value and whether it is certain; ``evidence`` says where it came from."""

    value: str | None
    certain: bool
    evidence: str


@dataclass(frozen=True)
class PdfIdentity:
    """Kind, document id and revision proposals for one PDF."""

    kind: SourceKind
    kind_label: str
    kind_certain: bool
    kind_evidence: str
    doc_id: Proposal
    revision: Proposal
    title: str | None
    notes: list[str] = field(default_factory=list)


def _kind(title_text: str, body_text: str) -> tuple[SourceKind, str, bool, str]:
    in_title = [(k, label) for k, label, rx in _KIND_PATTERNS if rx.search(title_text)]
    if len(in_title) == 1:
        k, label = in_title[0]
        return k, label, True, f"title/metadata names a {label}"
    found: list[tuple[int, SourceKind, str]] = []
    for k, label, rx in _KIND_PATTERNS:
        m = rx.search(body_text)
        if m is not None:
            found.append((m.start(), k, label))
    if in_title:
        k, label = in_title[0]
        return k, label, False, f"title names several kinds; picked {label}"
    if not found:
        return SourceKind.PDF_OTHER, "", False, "no kind phrase found"
    found.sort()
    _, k, label = found[0]
    certain = len({f[1] for f in found}) == 1 and len(found) == 1
    return k, label, certain, f"first pages mention a {label}" + ("" if certain else " (among other kinds)")


def _doc_id(title: str | None, text: str, fallback: str) -> Proposal:
    m = _DOC_NUMBER_LABEL.search(text)
    if m is not None:
        return Proposal(m.group(1).upper(), True, "explicit document number label")
    m = _STYLE_ID.search(text)
    if m is not None:
        return Proposal(m.group(1), True, "document number pattern on the first pages")
    if title:
        m = _PART_NUMBER.search(title)
        if m is not None:
            return Proposal(m.group(1), False, "part number in the document title")
    m = _PART_NUMBER.search(text)
    if m is not None:
        return Proposal(m.group(1), False, "first part number on the first pages")
    return Proposal(fallback, False, "file name")


def _revision(text: str) -> Proposal:
    m = _REVISION.search(text)
    if m is not None:
        return Proposal(m.group(1), True, f"'{m.group(0)}' on the first pages")
    return Proposal(None, False, "no revision label found")


def identify(handle: PdfDocumentHandle, fallback_id: str) -> PdfIdentity:
    """Propose kind, document id and revision for an open PDF."""
    md = handle.metadata()
    title = md.title
    title_text = " ".join(x for x in (md.title, md.subject, md.keywords) if x)
    pages = [handle.page_text(i) for i in range(1, min(_FIRST_PAGES, handle.page_count) + 1)]
    body = "\n".join(pages)
    first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    kind, label, kind_certain, evidence = _kind(title_text or first_line, body)
    # Ids and revisions are read only from metadata and page headers/footers, so references in
    # running text ("see AN-1234", "changes from Rev. A") are not taken for the document's own.
    margins = "\n".join(_margin_lines(p) for p in pages)
    return PdfIdentity(
        kind=kind,
        kind_label=label,
        kind_certain=kind_certain,
        kind_evidence=evidence,
        doc_id=_doc_id(title or first_line, f"{title_text}\n{margins}", fallback_id),
        revision=_revision(f"{title_text}\n{margins}"),
        title=title or first_line or None,
    )


def _margin_lines(page_text: str, count: int = _MARGIN_LINES) -> str:
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    if len(lines) <= 2 * count:
        return "\n".join(lines)
    return "\n".join(lines[:count] + lines[-count:])
