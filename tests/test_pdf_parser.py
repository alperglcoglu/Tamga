"""PDF DocumentParser: page mapping, sections, captions, chunks, identifiers, determinism."""

from __future__ import annotations

from pathlib import Path

import pytest

from tamga.core.documents import PageLabelMethod, make_chunk_id
from tamga.core.enums import SourceKind
from tamga.core.identifiers import IdentifierRules
from tamga.core.parsers import DocumentParser, ParseContext
from tamga.core.registers import IdentifierVocabulary
from tamga.sources.documents.pdf_parser import PdfDocumentParser
from tamga.sources.documents.pypdf_backend import PypdfBackend
from tests import fake_package
from tests.pdf_synth import SyntheticPdf, write_pdf

VOCAB = IdentifierVocabulary(
    package_id="fake",
    names=frozenset({"FKAFECON", "FKADCCON", "FKSEQ_TRIGSEL", "FKGPIO", "FKLPDAC0", "FKLPDAC1", "FKLPDAC"}),
    rules=IdentifierRules(vendor_prefixes=("REG_FKAFE_",)),
)


def ctx(rel: str, doc_id: str = "FAKE-DS-0042", revision: str | None = "B") -> ParseContext:
    return ParseContext(
        package_id="fake",
        device_id="FAKE-AFE1",
        source_hash="ab" * 32,
        relative_path=rel,
        doc_id=doc_id,
        revision=revision,
    )


@pytest.fixture(scope="module")
def rev_b(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_pdf(tmp_path_factory.mktemp("ds") / "ds.pdf", fake_package.rev_b_pdf())


def test_parser_protocol_and_signature_detection(tmp_path: Path, rev_b: Path) -> None:
    parser = PdfDocumentParser()
    assert isinstance(parser, DocumentParser)
    assert parser.can_parse(rev_b) == pytest.approx(0.95)
    disguised = tmp_path / "datasheet.txt"
    disguised.write_bytes(rev_b.read_bytes())
    assert parser.can_parse(disguised) == pytest.approx(0.95)  # content, not extension
    fake_pdf = tmp_path / "not_really.pdf"
    fake_pdf.write_text("plain text", encoding="utf-8")
    assert parser.can_parse(fake_pdf) == 0.0


def test_page_labels_sections_tables_and_chunks(rev_b: Path) -> None:
    result = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    assert result.page_mapping.method is PageLabelMethod.PDF_PAGE_LABELS
    assert [m.printed_label for m in result.page_mapping.pages][:3] == ["i", "1", "2"]
    assert result.page_mapping.unmapped_pdf_pages == []
    by_page = {c.pdf_pages.start: c for c in result.chunks}
    details = by_page[8]
    assert details.printed_pages is not None and details.printed_pages.start == "7"
    assert (details.section_number, details.section_title) == ("6.2", "Register Details")
    assert details.tables == ["11"]
    assert "FKAFECON" in details.defined_identifiers
    assert by_page[2].section_number == "1" and by_page[2].tables == []
    assert by_page[1].section_number is None  # title page precedes the first bookmark
    # every chunk keeps an exact page range and a deterministic id
    for c in result.chunks:
        assert c.chunk_id == make_chunk_id(c.source_hash, c.pdf_pages, c.ordinal)
        assert c.doc_kind is SourceKind.PDF_DATASHEET
    assert [c.ordinal for c in result.chunks] == list(range(len(result.chunks)))


def test_section_split_inside_a_page(rev_b: Path) -> None:
    result = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    on_page_7 = [c for c in result.chunks if c.pdf_pages.start == 7]
    assert [c.section_number for c in on_page_7] == ["6", "6.1"]
    assert on_page_7[1].tables == ["10"]


def test_identifiers_joined_prefixed_and_defined(rev_b: Path) -> None:
    result = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    by_page = {c.pdf_pages.start: c for c in result.chunks}
    assert "FKSEQ_TRIGSEL" in by_page[8].identifiers  # broken at the line end, rejoined
    assert "FKSEQ_TRIGSEL" in by_page[8].text
    assert "REG_FKAFE_FKADCCON" in by_page[3].identifiers
    assert by_page[9].defined_identifiers == ["FKADCCON", "FKSEQ_TRIGSEL"]
    assert by_page[4].defined_identifiers == ["FKGPIO"]  # named in the section title
    assert "FKGPIO" not in by_page[2].defined_identifiers  # only mentioned there


def test_reparse_is_identical(rev_b: Path) -> None:
    a = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    b = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    assert a == b


def test_footer_page_numbers(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "a.pdf", fake_package.rev_a_pdf())
    result = PdfDocumentParser().parse(pdf, VOCAB, ctx("docs/a.pdf", revision="A"))
    assert result.page_mapping.method is PageLabelMethod.FOOTER_TEXT
    assert [m.printed_label for m in result.page_mapping.pages] == ["1", "2", "3"]
    assert result.warnings == []


def test_no_printed_pages_is_reported_and_headings_give_sections(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "an.pdf", fake_package.app_note_pdf())
    result = PdfDocumentParser().parse(pdf, VOCAB, ctx("docs/an.pdf", doc_id="FAKE-AN-0007", revision="0"))
    assert result.page_mapping.method is PageLabelMethod.NONE
    assert result.page_mapping.unmapped_pdf_pages == [1, 2]
    assert any("only PDF page numbers" in w for w in result.warnings)
    assert all(c.printed_pages is None for c in result.chunks)
    assert [c.section_number for c in result.chunks] == [None, "1", "2"]
    assert result.chunks[0].doc_kind is SourceKind.PDF_APP_NOTE


def test_pypdf_backend_gives_the_same_structure(rev_b: Path) -> None:
    a = PdfDocumentParser().parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    b = PdfDocumentParser(backend=PypdfBackend()).parse(rev_b, VOCAB, ctx("docs/ds.pdf"))
    assert [(c.pdf_pages, c.printed_pages, c.section_number, c.tables) for c in a.chunks] == [
        (c.pdf_pages, c.printed_pages, c.section_number, c.tables) for c in b.chunks
    ]


def test_long_piece_is_split_and_tiny_piece_merged(tmp_path: Path) -> None:
    long_lines = [f"Line {i} about FKAFECON configuration and other fake details." for i in range(80)]
    pdf = write_pdf(
        tmp_path / "long.pdf",
        SyntheticPdf(pages=[["1 Intro", *long_lines], ["short"], ["more intro text " * 10], ["2 Next", "x" * 300]]),
    )
    result = PdfDocumentParser(max_chunk_chars=1500).parse(pdf, VOCAB, ctx("docs/long.pdf"))
    intro = [c for c in result.chunks if c.section_number == "1"]
    page_one = [c for c in intro if c.pdf_pages.start == c.pdf_pages.end == 1]
    assert len(page_one) >= 3 and all(len(c.text) <= 1500 for c in page_one)
    merged = intro[-1]  # the 5-character page 2 joined the next piece of the same section
    assert (merged.pdf_pages.start, merged.pdf_pages.end) == (2, 3)
    assert merged.text.startswith("short\nmore intro text")
    assert result.chunks[-1].section_number == "2" and result.chunks[-1].pdf_pages.start == 4


def test_vendor_footer_without_the_word_page(tmp_path: Path) -> None:
    """Footer style of some vendor data sheets: ``example.com Rev. G | 12 of 142`` (no 'Page')."""
    pages = [["FAKE Data Sheet", "cover"]] + [
        ["Data Sheet FAKE-X", "SECTION", f"example.com Rev. G | {n} of 4", "body " * 40] for n in (2, 3, 4)
    ]
    result = PdfDocumentParser().parse(write_pdf(tmp_path / "f.pdf", SyntheticPdf(pages=pages)), VOCAB, ctx("f.pdf"))
    assert result.page_mapping.method is PageLabelMethod.FOOTER_TEXT
    assert [m.printed_label for m in result.page_mapping.pages] == [None, "2", "3", "4"]
    assert result.page_mapping.unmapped_pdf_pages == [1]


def test_section_title_defines_only_known_names(tmp_path: Path) -> None:
    """A part number in a section title is not a definition; a known block name is."""
    from tests.pdf_synth import Bookmark

    pdf = write_pdf(
        tmp_path / "t.pdf",
        SyntheticPdf(
            pages=[["Using FKGPIO with the FKX9000 sensor", "FKGPIO and FKX9000 are wired together. " * 5]],
            outline=[Bookmark("Using FKGPIO with the FKX9000 sensor", 0)],
        ),
    )
    chunk = PdfDocumentParser().parse(pdf, VOCAB, ctx("t.pdf")).chunks[0]
    assert {"FKGPIO", "FKX9000"} <= set(chunk.identifiers)
    assert chunk.defined_identifiers == ["FKGPIO"]
