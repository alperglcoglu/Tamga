"""PdfBackend contract: the only way document parsers read PDF files.

Layer: sources/documents. A backend exposes exactly four capabilities: per-page text,
document metadata, the outline (bookmarks) and PDF page labels (printed page numbers).

Backend comparison (choice for Phase 2: **pypdfium2 primary, pypdf for page labels**):

| Capability | pypdfium2 (Apache-2.0 / BSD-3) | pypdf (BSD-3) | PyMuPDF (AGPL-3.0, alternative only) |
|---|---|---|---|
| Per-page text | Yes, PDFium text engine; good layout fidelity and speed | Yes, pure Python; weaker on complex layouts/tables | Yes, very good |
| Metadata | Yes (``PdfDocument.get_metadata_dict``) TODO(verify) | Yes (``PdfReader.metadata``) | Yes |
| Outline | Yes (``PdfDocument.get_toc``) TODO(verify) | Yes (``PdfReader.outline``) | Yes |
| Page labels | Uncertain whether exposed in the high-level API TODO(verify) | Yes (``PdfReader.page_labels``) TODO(verify) | Yes |

Rationale: both permissive libraries are commercially safe; pypdfium2 gives the best text
quality, pypdf reliably reads ``/PageLabels``. A composite backend may combine them.
PyMuPDF stays an optional backend because of its AGPL license.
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
