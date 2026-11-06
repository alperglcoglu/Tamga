"""Document kind / id / revision recognition and its certainty flags."""

from __future__ import annotations

from pathlib import Path

import pytest

from tamga.core.enums import SourceKind
from tamga.sources.documents.pdf_identity import identify
from tamga.sources.documents.pdfium_backend import PdfiumBackend
from tests.pdf_synth import SyntheticPdf, write_pdf


def ident(tmp_path: Path, pages: list[list[str]], title: str | None = None):  # type: ignore[no-untyped-def]
    pdf = write_pdf(tmp_path / "d.pdf", SyntheticPdf(pages=pages, metadata={"/Title": title} if title else {}))
    h = PdfiumBackend().open(pdf)
    try:
        return identify(h, "d")
    finally:
        h.close()


@pytest.mark.parametrize(
    ("title", "kind", "label"),
    [
        ("FAKE-X1 Data Sheet", SourceKind.PDF_DATASHEET, "datasheet"),
        ("FAKE-X1 Technical Reference Manual", SourceKind.PDF_REFERENCE_MANUAL, "reference manual"),
        ("FAKE-X1 Silicon Errata", SourceKind.PDF_ERRATA, "errata"),
        ("Using the FAKE-X1 (Application Note)", SourceKind.PDF_APP_NOTE, "app note"),
        ("FAKE-X1 Evaluation Board User Guide", SourceKind.PDF_USER_GUIDE, "user guide"),
    ],
)
def test_kind_from_title_is_certain(tmp_path: Path, title: str, kind: SourceKind, label: str) -> None:
    r = ident(tmp_path, [["body"]], title)
    assert (r.kind, r.kind_label, r.kind_certain) == (kind, label, True)


def test_kind_from_body_with_competing_phrases_is_uncertain(tmp_path: Path) -> None:
    r = ident(tmp_path, [["FAKE-X1", "This data sheet refers to application note FAKE-AN-1."]])
    assert r.kind is SourceKind.PDF_DATASHEET and not r.kind_certain


def test_no_kind_phrase(tmp_path: Path) -> None:
    r = ident(tmp_path, [["just some text"]])
    assert r.kind is SourceKind.PDF_OTHER and not r.kind_certain


def test_explicit_document_number_and_revision(tmp_path: Path) -> None:
    r = ident(tmp_path, [["FAKE-X1 Data Sheet", "Document Number: FAKE-DS-0099", "body", "Rev. C | Page 1 of 4"]])
    assert (r.doc_id.value, r.doc_id.certain) == ("FAKE-DS-0099", True)
    assert (r.revision.value, r.revision.certain) == ("C", True)


def test_part_number_guess_is_uncertain_and_body_references_ignored(tmp_path: Path) -> None:
    body = ["FKX9000 Data Sheet", *(f"line {i}" for i in range(12)), "Changes from Rev. A: see AN-1234.", *("x",) * 6]
    r = ident(tmp_path, [body])
    assert (r.doc_id.value, r.doc_id.certain) == ("FKX9000", False)
    assert (r.revision.value, r.revision.certain) == (None, False)


def test_file_name_fallback(tmp_path: Path) -> None:
    r = ident(tmp_path, [["lower case only text"]])
    assert (r.doc_id.value, r.doc_id.certain, r.doc_id.evidence) == ("d", False, "file name")
