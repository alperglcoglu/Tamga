"""PdfBackend implementation on pypdfium2 (pinned to 5.14.0; Apache-2.0 / BSD-3).

Layer: sources/documents. Verified API of the pinned release (tests/test_pdf_backends.py
checks every point against a generated PDF):

* ``PdfDocument.get_metadata_dict(skip_empty=False)`` returns ``{"Title": ..., ...}``.
* ``PdfDocument.get_toc()`` is a generator of ``PdfBookmark`` objects with ``.level``,
  ``.get_title()`` and ``.get_dest()``; ``PdfDest.get_index()`` is the zero-based target page
  (``None`` when the bookmark has no page destination).
* ``PdfDocument.get_page_label(index)`` returns the ``/PageLabels`` label of a zero-based page
  and an empty string when the document defines no label for it.

Text comes from ``PdfTextPage.get_text_range()``; line breaks (``\\r\\n``) become ``\\n``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from tamga.sources.documents.pdf_backend import OutlineEntry, PdfMetadata

_META_KEYS = {
    "title": "Title",
    "author": "Author",
    "subject": "Subject",
    "keywords": "Keywords",
    "creator": "Creator",
    "producer": "Producer",
    "creation_date": "CreationDate",
}


class PdfiumDocumentHandle:
    """An open PDF read through PDFium."""

    def __init__(self, path: Path) -> None:
        self._doc: Any = pdfium.PdfDocument(str(path))

    @property
    def page_count(self) -> int:
        """Number of pages."""
        return len(self._doc)

    def page_text(self, pdf_page: int) -> str:
        """Text of a 1-based PDF page with ``\\n`` line breaks."""
        page = self._doc[pdf_page - 1]
        try:
            textpage = page.get_textpage()
            try:
                text = str(textpage.get_text_range())
            finally:
                textpage.close()
        finally:
            page.close()
        return text.replace("\r\n", "\n").replace("\r", "\n")

    def metadata(self) -> PdfMetadata:
        """Document information dictionary."""
        raw: dict[str, str] = self._doc.get_metadata_dict(skip_empty=True)
        values = {field: (raw.get(key) or None) for field, key in _META_KEYS.items()}
        return PdfMetadata(page_count=self.page_count, **values)

    def outline(self) -> list[OutlineEntry]:
        """Flattened bookmarks in document order."""
        entries: list[OutlineEntry] = []
        for bm in self._doc.get_toc():
            dest = bm.get_dest()
            index = dest.get_index() if dest is not None else None
            entries.append(
                OutlineEntry(
                    title=str(bm.get_title()).strip(),
                    level=int(bm.level),
                    pdf_page=int(index) + 1 if index is not None and index >= 0 else None,
                )
            )
        return entries

    def page_labels(self) -> list[str | None]:
        """``/PageLabels`` label per page; ``None`` where the document defines none."""
        labels: list[str | None] = []
        for i in range(self.page_count):
            label = str(self._doc.get_page_label(i))
            labels.append(label or None)
        return labels

    def close(self) -> None:
        """Release the PDFium document."""
        self._doc.close()


class PdfiumBackend:
    """Primary backend: best text quality, page labels and outline from PDFium."""

    backend_id = "pypdfium2"
    license = "Apache-2.0 OR BSD-3-Clause"

    def open(self, path: Path) -> PdfiumDocumentHandle:
        """Open ``path``."""
        return PdfiumDocumentHandle(path)
