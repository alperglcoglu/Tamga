"""PdfBackend contract: the only way document parsers read PDF files.

Layer: sources/documents. A backend exposes exactly four capabilities: per-page text,
document metadata, the outline (bookmarks) and PDF page labels (printed page numbers).

Backend comparison (choice: **pypdfium2 primary, pypdf as fallback backend**):

| Capability | pypdfium2 5.14.0 (Apache-2.0 / BSD-3) | pypdf 6.x (BSD-3) | PyMuPDF (AGPL-3.0, alternative only) |
|---|---|---|---|
| Per-page text | Yes, PDFium text engine; good layout fidelity and speed | Yes, pure Python; weaker on complex layouts/tables | Yes, very good |
| Metadata | Yes: ``PdfDocument.get_metadata_dict(skip_empty=...)`` (verified) | Yes: ``PdfReader.metadata`` (verified) | Yes |
| Outline | Yes: ``PdfDocument.get_toc()`` yields ``PdfBookmark`` (``level``, ``get_title()``, ``get_dest().get_index()``) (verified) | Yes: nested ``PdfReader.outline`` + ``get_destination_page_number`` (verified) | Yes |
| Page labels | Yes: ``PdfDocument.get_page_label(index)``, empty string when undefined (verified) | Yes: ``PdfReader.page_labels`` (verified; synthesizes decimals without ``/PageLabels``, so the backend checks the catalog) | Yes |

The phase-1 TODO(verify) items are closed by ``tests/test_pdf_backends.py``, which checks both
backends against a generated PDF with roman/decimal page labels, a nested outline and metadata.
pypdfium2 is pinned (``==5.14.0``) because ``get_toc()``'s return type and the label API changed
between releases. PyMuPDF stays an optional backend because of its AGPL license.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field

from tamga.core.base import TamgaModel


class PdfMetadata(TamgaModel):
    """Document information dictionary entries (all optional)."""

    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    creation_date: str | None = None
    page_count: int = Field(ge=0)


class OutlineEntry(TamgaModel):
    """One bookmark: title, nesting level (0 = top) and 1-based target PDF page."""

    title: str
    level: int = Field(ge=0)
    pdf_page: int | None = Field(default=None, ge=1)


@runtime_checkable
class PdfDocumentHandle(Protocol):
    """An open PDF document."""

    @property
    def page_count(self) -> int:
        """Number of pages."""
        ...

    def page_text(self, pdf_page: int) -> str:
        """Text of a 1-based PDF page."""
        ...

    def metadata(self) -> PdfMetadata:
        """Document metadata."""
        ...

    def outline(self) -> list[OutlineEntry]:
        """Flattened outline in document order."""
        ...

    def page_labels(self) -> list[str | None]:
        """Printed label per PDF page (index 0 = page 1); ``None`` when undefined."""
        ...

    def close(self) -> None:
        """Release resources."""
        ...


@runtime_checkable
class PdfBackend(Protocol):
    """Factory for :class:`PdfDocumentHandle` objects."""

    backend_id: str
    license: str

    def open(self, path: Path) -> PdfDocumentHandle:
        """Open ``path`` for reading."""
        ...
