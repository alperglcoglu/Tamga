"""PdfBackend implementation on pypdf (BSD-3), the fallback for labels and outline.

Layer: sources/documents. Verified API (pypdf 6.x, tests/test_pdf_backends.py):

* ``PdfReader.page_labels`` is a list with one string per page. When the catalog has no
  ``/PageLabels`` entry pypdf synthesizes decimal labels (``"1"``, ``"2"`` ...), so this backend
  reports ``None`` for every page in that case instead of passing invented labels on.
* ``PdfReader.outline`` is a nested list (a sub-list holds the children of the preceding item);
  ``PdfReader.get_destination_page_number(item)`` gives the zero-based target page.
* ``PdfReader.metadata`` exposes ``title``, ``author``, ``subject``, ``creator``, ``producer``
  and the raw ``/Keywords`` / ``/CreationDate`` entries.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pypdf import PdfReader

from tamga.sources.documents.pdf_backend import OutlineEntry, PdfMetadata


def _text(value: object) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


class PypdfDocumentHandle:
    """An open PDF read through pypdf."""

    def __init__(self, path: Path) -> None:
        self._reader = PdfReader(str(path))

    @property
    def page_count(self) -> int:
        """Number of pages."""
        return len(self._reader.pages)

    def page_text(self, pdf_page: int) -> str:
        """Text of a 1-based PDF page."""
        return self._reader.pages[pdf_page - 1].extract_text() or ""

    def metadata(self) -> PdfMetadata:
        """Document information dictionary."""
        md = self._reader.metadata
        if md is None:
            return PdfMetadata(page_count=self.page_count)
        return PdfMetadata(
            title=_text(md.title),
            author=_text(md.author),
            subject=_text(md.subject),
            keywords=_text(md.get("/Keywords")),
            creator=_text(md.creator),
            producer=_text(md.producer),
            creation_date=_text(md.get("/CreationDate")),
            page_count=self.page_count,
        )

    def outline(self) -> list[OutlineEntry]:
        """Flattened outline in document order."""
        entries: list[OutlineEntry] = []

        def walk(items: list[Any], level: int) -> None:
            for item in items:
                if isinstance(item, list):
                    walk(item, level + 1)
                    continue
                page = self._reader.get_destination_page_number(item)
                entries.append(
                    OutlineEntry(
                        title=str(item.title).strip(),
                        level=level,
                        pdf_page=page + 1 if page is not None and page >= 0 else None,
                    )
                )

        walk(list(self._reader.outline), 0)
        return entries

    def page_labels(self) -> list[str | None]:
        """``/PageLabels`` label per page; all ``None`` when the catalog defines none."""
        root: Any = self._reader.trailer["/Root"]
        if "/PageLabels" not in root:
            return [None] * self.page_count
        return [label or None for label in self._reader.page_labels]

    def close(self) -> None:
        """Close the underlying stream."""
        self._reader.close()


class PypdfBackend:
    """Pure-Python fallback backend."""

    backend_id = "pypdf"
    license = "BSD-3-Clause"

    def open(self, path: Path) -> PypdfDocumentHandle:
        """Open ``path``."""
        return PypdfDocumentHandle(path)
