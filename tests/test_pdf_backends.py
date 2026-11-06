"""PdfBackend implementations against a generated PDF (closes the phase-1 TODO(verify) items).

Verified for the pinned pypdfium2 and for pypdf: page text, metadata, outline with target pages
and nesting level, ``/PageLabels`` (including roman numerals) and the no-label case.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tamga.sources.documents.pdf_backend import OutlineEntry, PdfBackend, PdfDocumentHandle
from tamga.sources.documents.pdfium_backend import PdfiumBackend
from tamga.sources.documents.pypdf_backend import PypdfBackend
from tests.pdf_synth import Bookmark, LabelRange, SyntheticPdf, write_pdf

BACKENDS = [PdfiumBackend(), PypdfBackend()]


@pytest.fixture(scope="module")
def labelled(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_pdf(
        tmp_path_factory.mktemp("pdf") / "labelled.pdf",
        SyntheticPdf(
            pages=[["Cover FAKE"], ["1 Intro", "FAKE_REG0 text"], ["2 Regs", "Table 3. FAKE_REG0 Register"]],
            labels=[LabelRange(0, 0, "/r", 1), LabelRange(1, 2, "/D", 5)],
            outline=[Bookmark("1 Intro", 1, (Bookmark("1.1 Sub", 1),)), Bookmark("2 Regs", 2)],
            metadata={"/Title": "FAKE Title", "/Subject": "FAKE subject", "/Keywords": "fake, test"},
        ),
    )


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_pdf(tmp_path_factory.mktemp("pdf") / "plain.pdf", SyntheticPdf(pages=[["a"], ["b"]]))


@pytest.mark.parametrize("backend", BACKENDS, ids=lambda b: b.backend_id)
def test_backend_reads_everything(backend: PdfBackend, labelled: Path) -> None:
    assert isinstance(backend, PdfBackend)
    h = backend.open(labelled)
    try:
        assert isinstance(h, PdfDocumentHandle)
        assert h.page_count == 3
        assert "FAKE_REG0 text" in h.page_text(2)
        assert h.page_labels() == ["i", "5", "6"]
        assert h.outline() == [
            OutlineEntry(title="1 Intro", level=0, pdf_page=2),
            OutlineEntry(title="1.1 Sub", level=1, pdf_page=2),
            OutlineEntry(title="2 Regs", level=0, pdf_page=3),
        ]
        md = h.metadata()
        assert (md.title, md.subject, md.keywords, md.page_count) == ("FAKE Title", "FAKE subject", "fake, test", 3)
    finally:
        h.close()


@pytest.mark.parametrize("backend", BACKENDS, ids=lambda b: b.backend_id)
def test_backend_without_labels_or_outline(backend: PdfBackend, plain: Path) -> None:
    h = backend.open(plain)
    try:
        assert h.page_labels() == [None, None]  # never invented decimal labels
        assert h.outline() == []
        assert h.metadata().title is None
    finally:
        h.close()


def test_pdfium_text_uses_newlines(labelled: Path) -> None:
    h = PdfiumBackend().open(labelled)
    try:
        assert h.page_text(2) == "1 Intro\nFAKE_REG0 text"
    finally:
        h.close()
