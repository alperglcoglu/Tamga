"""Document chunk model and page-mapping report (document side of the data flow).

Layer: core. Document parsers split PDFs into :class:`DocumentChunk` objects that the
document index stores. ``chunk_id`` is deterministic: derived from the source hash and
the chunk position, so re-indexing the same file yields the same ids (idempotent upsert).
"""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.enums import SourceKind
from tamga.core.provenance import DocumentProvenance, PdfPageRange, PrintedPageRange


def make_chunk_id(source_hash: str, pdf_pages: PdfPageRange, ordinal: int) -> str:
    """Deterministic chunk id from the document hash and the chunk position."""
    raw = f"{source_hash}:{pdf_pages.start}-{pdf_pages.end}:{ordinal}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class DocumentChunk(TamgaModel):
    """A searchable piece of a document with all locators needed to cite it."""

    chunk_id: str
    package_id: str
    device_id: str | None = None
    doc_id: str = Field(min_length=1)
    doc_kind: SourceKind
    revision: str | None = None
    source_file: str
    source_hash: str
    ordinal: int = Field(ge=0, description="Position of the chunk inside the document.")
    pdf_pages: PdfPageRange
    printed_pages: PrintedPageRange | None = None
    section_number: str | None = None
    section_title: str | None = None
    tables: list[str] = Field(default_factory=list)
    figures: list[str] = Field(default_factory=list)
    text: str
    identifiers: list[str] = Field(default_factory=list, description="Known identifiers found in text.")
    defined_identifiers: list[str] = Field(
        default_factory=list, description="Identifiers this chunk appears to define (heuristic)."
    )

    @model_validator(mode="after")
    def _valid(self) -> DocumentChunk:
        if not self.doc_kind.is_pdf:
            raise ValueError("document chunks come from PDF document kinds only")
        if self.chunk_id != make_chunk_id(self.source_hash, self.pdf_pages, self.ordinal):
            raise ValueError("chunk_id must be make_chunk_id(source_hash, pdf_pages, ordinal)")
        return self

    def provenance(self) -> DocumentProvenance:
        """Citation for this chunk."""
        return DocumentProvenance(
            source_kind=self.doc_kind,
            file=self.source_file,
            source_hash=self.source_hash,
            doc_id=self.doc_id,
            revision=self.revision,
            pdf_pages=self.pdf_pages,
            printed_pages=self.printed_pages,
            section=self.section_number,
            table=self.tables[0] if self.tables else None,
            figure=self.figures[0] if self.figures else None,
        )


class PageLabelMethod(StrEnum):
    """How printed page labels were obtained."""

    PDF_PAGE_LABELS = "pdf_page_labels"
    FOOTER_TEXT = "footer_text"
    NONE = "none"


class PageMapping(TamgaModel):
    """Physical PDF page → printed label."""

    pdf_page: int = Field(ge=1)
    printed_label: str | None = None


class PageMappingReport(TamgaModel):
    """Result of mapping PDF pages to printed labels for one document."""

    method: PageLabelMethod
    pages: list[PageMapping] = Field(default_factory=list)
    unmapped_pdf_pages: list[int] = Field(default_factory=list)
