"""PDF DocumentParser: page mapping, sections, captions, chunks and identifiers.

Layer: sources/documents. Reads PDFs only through a :class:`PdfBackend` (pypdfium2 by default,
pypdf when PDFium is unavailable). Steps:

1. **Text**: per page, cleaned by :func:`~tamga.sources.documents.text.normalize_text` and with
   identifiers broken at line ends rejoined.
2. **Page mapping**: printed page per PDF page from the PDF's ``/PageLabels``; without labels
   from a page number in the header/footer lines (``12``, ``Page 12``, ``Page 12 of 140``,
   ``Rev. C | Page 12 of 140``, ``Rev. G | 12 of 142``, roman numerals). Pages without a printed number keep only their
   PDF page number and are reported.
3. **Sections**: from the outline (bookmarks); without an outline from numbered heading lines
   (``3.2 Register Map``) whose numbers increase through the document.
4. **Chunks**: text between section starts, cut at page boundaries, so every chunk has one
   section and an exact PDF page range. A very short piece is merged into the next piece of the
   same section (the page range grows); an over-long piece is split at blank lines.
5. **Captions**: ``Table n``/``Figure n`` at a line start are recorded on the chunk.
6. **Identifiers**: names from the package vocabulary, identifier-shaped tokens and upper-case
   names in defining contexts (``Name: X``, ``Table n. X Register``); a chunk
   *defines* an identifier when a known name appears in its section title, any name in a ``Table``/``Figure``
   caption that talks about a register/bit field, in a ``Name: X`` line or in a heading line such
   as ``... Register—X`` / ``X Register``. This is a heuristic and is reported as such by search.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from tamga.core.documents import (
    DocumentChunk,
    PageLabelMethod,
    PageMapping,
    PageMappingReport,
    make_chunk_id,
)
from tamga.core.enums import SourceKind
from tamga.core.parsers import DocumentParseResult, ParseContext
from tamga.core.provenance import PdfPageRange, PrintedPageRange
from tamga.core.registers import IdentifierVocabulary
from tamga.core.structured_log import log_source_access
from tamga.sources.documents.pdf_backend import OutlineEntry, PdfBackend, PdfDocumentHandle
from tamga.sources.documents.pdf_identity import identify
from tamga.sources.documents.text import (
    Vocabulary,
    extract_identifiers,
    join_split_identifiers,
    normalize_text,
)

PDF_KINDS: frozenset[SourceKind] = frozenset(k for k in SourceKind if k.is_pdf)

_SECTION_NUMBER = re.compile(r"^(?P<num>(?:\d+|[A-Z])(?:\.\d+)*)\.?\s+(?P<title>\S.*)$")
_HEADING_LINE = re.compile(r"^(?P<num>\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+(?P<title>[A-Z][^.]{2,78})$")
_CAPTION = re.compile(r"^\s*(?P<what>Table|Figure)\s+(?P<num>\d+(?:[-.]\d+)*)\b[.:]?\s*(?P<title>.*)$", re.I)
_DEFINING_CAPTION = re.compile(r"register|bit\s*(?:field|description|map)", re.I)
_NAME_LINE = re.compile(r"\bName:\s*(?P<name>[A-Za-z_][A-Za-z0-9_\[\]]*)")
_CAPTION_NAME = re.compile(r"\b(?P<name>[A-Z][A-Z0-9_]{2,})\s+Register\b")
_PAGE_PATTERNS = (
    re.compile(r"^(?:page\s+)?(?P<n>\d{1,4})(?:\s+of\s+\d{1,4})?$", re.I),
    re.compile(r"\bpage\s+(?P<n>\d{1,4})(?:\s+of\s+\d{1,4})?\b", re.I),
    re.compile(r"^(?P<n>[ivxlc]{1,7})$"),
    # "analog.com Rev. G | 12 of 142": a "<n> of <total>" run ending a margin line
    re.compile(r"(?:^|[|\s])(?P<n>\d{1,4})\s+of\s+\d{1,4}\s*$"),
)
_MARGIN_LINES = 3


@dataclass(frozen=True)
class _Section:
    number: str | None
    title: str
    pdf_page: int
    line: int


@dataclass
class _Piece:
    section: _Section | None
    first_page: int
    last_page: int
    text: str
    extra: list[str] = field(default_factory=list)


def _clean_title(title: str) -> str:
    return " ".join(title.split())


def _split_number(title: str) -> tuple[str | None, str]:
    m = _SECTION_NUMBER.match(_clean_title(title))
    if m is None:
        return None, _clean_title(title)
    return m.group("num"), m.group("title").strip()


def _find_line(lines: list[str], title: str) -> int:
    want = _clean_title(title).lower()
    for i, line in enumerate(lines):
        if _clean_title(line).lower() == want:
            return i
    for i, line in enumerate(lines):
        if want and want in _clean_title(line).lower():
            return i
    return 0


def _sections_from_outline(outline: list[OutlineEntry], pages: list[list[str]]) -> list[_Section]:
    out: list[_Section] = []
    for e in outline:
        if e.pdf_page is None or e.pdf_page > len(pages):
            continue
        num, title = _split_number(e.title)
        out.append(_Section(num, title, e.pdf_page, _find_line(pages[e.pdf_page - 1], e.title)))
    out.sort(key=lambda s: (s.pdf_page, s.line))
    return out


def _number_key(num: str) -> tuple[int, ...]:
    return tuple(int(p) for p in num.split("."))


def _sections_from_headings(pages: list[list[str]]) -> list[_Section]:
    out: list[_Section] = []
    last: tuple[int, ...] = ()
    for p, lines in enumerate(pages, start=1):
        for i, line in enumerate(lines):
            m = _HEADING_LINE.match(line.strip())
            if m is None:
                continue
            key = _number_key(m.group("num"))
            top_ok = not last or key[0] in (last[0], last[0] + 1)
            if key > last and top_ok:
                out.append(_Section(m.group("num"), m.group("title").strip(), p, i))
                last = key
    return out


def _page_number_candidates(lines: list[str]) -> list[str]:
    stripped = [ln.strip() for ln in lines if ln.strip()]
    margin = stripped[-_MARGIN_LINES:][::-1] + stripped[:_MARGIN_LINES]
    found: list[str] = []
    for line in margin:
        for rx in _PAGE_PATTERNS:
            m = rx.search(line)
            if m is not None:
                found.append(m.group("n"))
                break
    return found


def _footer_labels(pages: list[list[str]]) -> list[str | None]:
    candidates = [_page_number_candidates(lines) for lines in pages]
    offsets = Counter(int(c) - p for p, cs in enumerate(candidates, start=1) for c in cs if c.isdigit())
    best_offset = offsets.most_common(1)[0][0] if offsets else None
    labels: list[str | None] = []
    for p, cs in enumerate(candidates, start=1):
        numeric = [c for c in cs if c.isdigit()]
        if best_offset is not None and any(int(c) - p == best_offset for c in numeric):
            labels.append(str(p + best_offset))
        elif cs and not numeric:
            labels.append(cs[0])
        else:
            labels.append(None)
    return labels


def _page_mapping(handle: PdfDocumentHandle, pages: list[list[str]]) -> PageMappingReport:
    labels = handle.page_labels()
    method = PageLabelMethod.PDF_PAGE_LABELS
    if not any(labels):
        labels = _footer_labels(pages)
        method = PageLabelMethod.FOOTER_TEXT if any(labels) else PageLabelMethod.NONE
    return PageMappingReport(
        method=method,
        pages=[PageMapping(pdf_page=i, printed_label=lab) for i, lab in enumerate(labels, start=1)],
        unmapped_pdf_pages=[i for i, lab in enumerate(labels, start=1) if not lab],
    )


def _pieces(pages: list[list[str]], sections: list[_Section]) -> list[_Piece]:
    starts: dict[int, list[_Section]] = {}
    for s in sections:
        starts.setdefault(s.pdf_page, []).append(s)
    pieces: list[_Piece] = []
    current: _Section | None = None
    for p, lines in enumerate(pages, start=1):
        cut = [0, *[s.line for s in starts.get(p, [])], len(lines)]
        owners = [current, *starts.get(p, [])]
        for idx, owner in enumerate(owners):
            text = "\n".join(lines[cut[idx] : cut[idx + 1]]).strip()
            if text:
                pieces.append(_Piece(owner, p, p, text))
        current = owners[-1]
    return pieces


def _merge_and_split(pieces: list[_Piece], min_chars: int, max_chars: int) -> list[_Piece]:
    merged: list[_Piece] = []
    pending: _Piece | None = None
    for piece in pieces:
        if pending is not None and pending.section is piece.section:
            piece = _Piece(piece.section, pending.first_page, piece.last_page, pending.text + "\n" + piece.text)
        elif pending is not None:
            merged.append(pending)
        pending = None
        if len(piece.text) < min_chars:
            pending = piece
        else:
            merged.append(piece)
    if pending is not None:
        merged.append(pending)
    out: list[_Piece] = []
    for piece in merged:
        if len(piece.text) <= max_chars:
            out.append(piece)
            continue
        buf = ""
        for para in re.split(r"\n\s*\n|\n", piece.text):
            if buf and len(buf) + len(para) + 1 > max_chars:
                out.append(_Piece(piece.section, piece.first_page, piece.last_page, buf))
                buf = ""
            buf = f"{buf}\n{para}" if buf else para
        if buf:
            out.append(_Piece(piece.section, piece.first_page, piece.last_page, buf))
    return out


def _captions(text: str) -> tuple[list[str], list[str], list[str]]:
    tables: list[str] = []
    figures: list[str] = []
    caption_lines: list[str] = []
    for line in text.splitlines():
        m = _CAPTION.match(line)
        if m is None or not m.group("title").strip():
            continue
        (tables if m.group("what").lower() == "table" else figures).append(m.group("num"))
        caption_lines.append(line.strip())
    return list(dict.fromkeys(tables)), list(dict.fromkeys(figures)), caption_lines


def _defining_names(text: str, caption_lines: list[str]) -> list[str]:
    """Upper-case names in defining contexts (``Name: X``, ``Table n. X Register``), known or not."""
    names = [m.group("name") for m in _NAME_LINE.finditer(text)]
    for cap in caption_lines:
        if _DEFINING_CAPTION.search(cap):
            names += [m.group("name") for m in _CAPTION_NAME.finditer(cap)]
    return [n for n in dict.fromkeys(names) if n.upper() == n and any(c.isalpha() for c in n)]


def _defined(
    text: str, section_title: str | None, caption_lines: list[str], idents: list[str], vocab: Vocabulary
) -> list[str]:
    defined: list[str] = []
    defining_captions = [c for c in caption_lines if _DEFINING_CAPTION.search(c)]
    names = {m.group("name") for m in _NAME_LINE.finditer(text)}
    lines = [ln.strip() for ln in text.splitlines()]
    for ident in idents:
        word = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(ident) + r"(?![A-Za-z0-9_])")
        heading = re.compile(
            r"^" + re.escape(ident) + r"\s+Register\b|Register\s*[—–:-]\s*" + re.escape(ident) + r"$", re.I
        )
        if (
            # a section title defines only names the package already knows (e.g. a block); part
            # numbers or other words in a title ("... AD8233 FOR BIOIMPEDANCE") define nothing
            (section_title and word.search(section_title) and vocab.knows(ident))
            or any(word.search(c) for c in defining_captions)
            or ident in names
            or any(heading.search(ln) for ln in lines)
        ):
            defined.append(ident)
    return defined


class PdfDocumentParser:
    """Document parser for every PDF document kind."""

    parser_id = "pdf"
    source_kinds = PDF_KINDS

    def __init__(self, backend: PdfBackend | None = None, min_chunk_chars: int = 120, max_chunk_chars: int = 4000):
        self._backend = backend
        self._min = min_chunk_chars
        self._max = max_chunk_chars

    def _get_backend(self) -> PdfBackend:
        if self._backend is None:
            from tamga.sources.documents.pdfium_backend import PdfiumBackend

            self._backend = PdfiumBackend()
        return self._backend

    def can_parse(self, path: Path) -> float:
        """0.95 for a file starting with the PDF signature (the extension is not trusted)."""
        try:
            with path.open("rb") as fh:
                head = fh.read(1024)
        except OSError:
            return 0.0
        return 0.95 if b"%PDF-" in head else 0.0

    def parse(self, path: Path, identifiers: IdentifierVocabulary, context: ParseContext) -> DocumentParseResult:
        """Split ``path`` into cited chunks (see module docstring)."""
        names = set(identifiers.names)
        for a in identifiers.aliases:
            names.update((a.alias, a.canonical))
        vocab = Vocabulary.build(names, identifiers.rules)
        handle = self._get_backend().open(path)
        try:
            page_count = handle.page_count
            texts = [
                join_split_identifiers(normalize_text(handle.page_text(i)), vocab) for i in range(1, page_count + 1)
            ]
            pages = [t.split("\n") for t in texts]
            mapping = _page_mapping(handle, pages)
            outline = handle.outline()
            identity = identify(handle, Path(context.relative_path).stem)
        finally:
            handle.close()
        log_source_access(context.relative_path, pdf_pages=(1, page_count) if page_count else None)
        warnings: list[str] = []
        if mapping.method is PageLabelMethod.NONE:
            warnings.append("no printed page numbers found; only PDF page numbers are stored")
        elif mapping.unmapped_pdf_pages:
            warnings.append(f"no printed page number for PDF pages {mapping.unmapped_pdf_pages}")
        sections = _sections_from_outline(outline, pages) if outline else []
        if not sections:
            sections = _sections_from_headings(pages)
            if not sections:
                warnings.append("no outline and no numbered headings; chunks carry no section")
        labels = {m.pdf_page: m.printed_label for m in mapping.pages}
        doc_id = context.doc_id or identity.doc_id.value or Path(context.relative_path).stem
        # The kind recorded in platform.yaml wins; the document is only asked when none is given.
        doc_kind = context.source_kind if context.source_kind is not None else identity.kind
        if not doc_kind.is_pdf:
            raise ValueError(f"{context.relative_path}: source kind {doc_kind.value} is not a document kind")
        chunks: list[DocumentChunk] = []
        for ordinal, piece in enumerate(_merge_and_split(_pieces(pages, sections), self._min, self._max)):
            pdf_pages = PdfPageRange(start=piece.first_page, end=piece.last_page)
            first, last = labels.get(piece.first_page), labels.get(piece.last_page)
            tables, figures, caption_lines = _captions(piece.text)
            title = piece.section.title if piece.section else None
            idents = extract_identifiers(piece.text, vocab)
            idents += [n for n in _defining_names(piece.text, caption_lines) if n not in idents]
            if title:
                idents += [i for i in extract_identifiers(title, vocab) if i not in idents]
            chunks.append(
                DocumentChunk(
                    chunk_id=make_chunk_id(context.source_hash, pdf_pages, ordinal),
                    package_id=context.package_id,
                    device_id=context.device_id,
                    doc_id=doc_id,
                    doc_kind=doc_kind,
                    revision=context.revision,
                    source_file=context.relative_path,
                    source_hash=context.source_hash,
                    ordinal=ordinal,
                    pdf_pages=pdf_pages,
                    printed_pages=PrintedPageRange(start=first, end=last) if first and last else None,
                    section_number=piece.section.number if piece.section else None,
                    section_title=title,
                    tables=tables,
                    figures=figures,
                    text=piece.text,
                    identifiers=idents,
                    defined_identifiers=_defined(piece.text, title, caption_lines, idents, vocab),
                )
            )
        return DocumentParseResult(chunks=chunks, page_mapping=mapping, warnings=warnings)
