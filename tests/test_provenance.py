"""Tests of the provenance model: origins, separate locators and one-line format."""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from tamga.core.enums import Confidence, SourceKind
from tamga.core.provenance import (
    DerivedProvenance,
    DocumentProvenance,
    LineRange,
    PdfPageRange,
    PrintedPageRange,
    Provenance,
    ToolRunProvenance,
    confidence_of,
    format_provenance,
)
from tests.factories import header_prov, pdf_prov, user_prov

ADAPTER: TypeAdapter[Provenance] = TypeAdapter(Provenance)


def test_derived_requires_basis() -> None:
    with pytest.raises(ValidationError):
        DerivedProvenance(rule="mask from position", based_on=[])


def test_locators_are_separate_fields() -> None:
    p = DocumentProvenance(
        source_kind=SourceKind.PDF_REFERENCE_MANUAL,
        file="docs/fake_rm.pdf",
        pdf_pages=PdfPageRange(start=10, end=12),
        printed_pages=PrintedPageRange(start="8", end="10"),
    )
    assert p.pdf_pages is not None and p.pdf_pages.start == 10
    assert p.printed_pages is not None and p.printed_pages.start == "8"
    assert p.lines is None
    h = header_prov(line=42)
    assert h.lines == LineRange(start=42, end=42)
    assert h.pdf_pages is None and h.printed_pages is None


def test_line_locator_rejected_for_pdf_and_pages_rejected_for_header() -> None:
    with pytest.raises(ValidationError):
        DocumentProvenance(source_kind=SourceKind.PDF_DATASHEET, file="d.pdf", lines=LineRange(start=1, end=1))
    with pytest.raises(ValidationError):
        DocumentProvenance(source_kind=SourceKind.C_HEADER, file="h.h", pdf_pages=PdfPageRange(start=1, end=1))


def test_svd_path_only_for_svd() -> None:
    svd = DocumentProvenance(source_kind=SourceKind.SVD, file="svd/fake.svd", svd_path="BLK/REG/FIELD")
    assert format_provenance(svd) == "[fake.svd: BLK/REG/FIELD]"
    with pytest.raises(ValidationError):
        DocumentProvenance(source_kind=SourceKind.C_HEADER, file="h.h", svd_path="X")


def test_ranges_must_be_ordered() -> None:
    with pytest.raises(ValidationError):
        PdfPageRange(start=5, end=4)


def test_one_line_format_document_header() -> None:
    assert format_provenance(header_prov(line=1234, file="headers/fake_ic.h")) == "[fake_ic.h:1234]"


def test_one_line_format_document_pdf() -> None:
    p = DocumentProvenance(
        source_kind=SourceKind.PDF_DATASHEET,
        file="docs/fake.pdf",
        doc_id="FAKE-IC",
        revision="Z",
        pdf_pages=PdfPageRange(start=60, end=62),
        printed_pages=PrintedPageRange(start="56", end="58"),
        table="30",
    )
    assert format_provenance(p) == "[FAKE-IC datasheet Rev. Z, s. 56–58, Tablo 30]"


def test_one_line_format_pdf_without_printed_labels_says_pdf_page() -> None:
    p = DocumentProvenance(
        source_kind=SourceKind.PDF_ERRATA, file="e.pdf", doc_id="FAKE-ER", pdf_pages=PdfPageRange(start=2, end=2)
    )
    assert format_provenance(p) == "[FAKE-ER errata, PDF s. 2]"


def test_one_line_format_user_input() -> None:
    assert format_provenance(user_prov()) == "[kullanıcı girdisi: platform init]"


def test_one_line_format_derived() -> None:
    d = DerivedProvenance(rule="combine", based_on=[header_prov(1234), header_prov(1240)])
    assert format_provenance(d) == "[türetilmiş: fake_ic.h:1234 + fake_ic.h:1240]"


def test_one_line_format_tool_run() -> None:
    t = ToolRunProvenance(tool="gcc", version="0.0.0-fake", command_line=["gcc", "-fsyntax-only", "x.c"])
    assert format_provenance(t) == "[araç: gcc 0.0.0-fake: gcc -fsyntax-only x.c]"


def test_discriminated_union_roundtrip_keeps_origins_apart() -> None:
    items: list[Provenance] = [
        header_prov(),
        pdf_prov(),
        user_prov(),
        DerivedProvenance(rule="r", based_on=[header_prov()]),
        ToolRunProvenance(tool="t", command_line=["t"]),
    ]
    for p in items:
        again = ADAPTER.validate_python(ADAPTER.dump_python(p, mode="json"))
        assert type(again) is type(p)
        assert again == p


def test_origin_fields_do_not_mix() -> None:
    with pytest.raises(ValidationError):
        ADAPTER.validate_python(
            {"origin": "user_input", "context": "x", "given_at": "2026-01-01T00:00:00Z", "file": "h.h"}
        )


def test_confidence_mapping() -> None:
    assert confidence_of(header_prov()) is Confidence.EXACT
    assert confidence_of(pdf_prov()) is Confidence.CITED
    assert confidence_of(user_prov()) is Confidence.USER_ASSERTED
    assert confidence_of(DerivedProvenance(rule="r", based_on=[header_prov(), pdf_prov()])) is Confidence.CITED
