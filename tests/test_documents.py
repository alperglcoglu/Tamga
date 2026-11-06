"""Tests of DocumentChunk: deterministic ids, PDF-only kinds and citation provenance."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tamga.core.documents import DocumentChunk, make_chunk_id
from tamga.core.enums import SourceKind
from tamga.core.provenance import PdfPageRange, format_provenance

HASH = "f" * 64


def _chunk(**overrides: Any) -> DocumentChunk:
    pages = PdfPageRange(start=4, end=5)
    data: dict[str, Any] = {
        "chunk_id": make_chunk_id(HASH, pages, 0),
        "package_id": "fake_ic",
        "doc_id": "FAKE-IC",
        "doc_kind": SourceKind.PDF_DATASHEET,
        "revision": "Z",
        "source_file": "docs/fake_ic.pdf",
        "source_hash": HASH,
        "ordinal": 0,
        "pdf_pages": pages,
        "printed_pages": {"start": "2", "end": "3"},
        "tables": ["9"],
        "text": "FAKE_CTRL enables the fake block.",
    }
    data.update(overrides)
    return DocumentChunk.model_validate(data)


def test_chunk_id_is_deterministic() -> None:
    pages = PdfPageRange(start=4, end=5)
    assert make_chunk_id(HASH, pages, 0) == make_chunk_id(HASH, pages, 0)
    assert make_chunk_id(HASH, pages, 0) != make_chunk_id(HASH, pages, 1)
    assert make_chunk_id(HASH, pages, 0) != make_chunk_id("e" * 64, pages, 0)


def test_chunk_id_must_match_position() -> None:
    with pytest.raises(ValidationError, match="chunk_id"):
        _chunk(chunk_id="arbitrary")


def test_chunks_only_from_pdf_kinds() -> None:
    with pytest.raises(ValidationError):
        _chunk(doc_kind=SourceKind.C_HEADER)


def test_chunk_provenance_cites_printed_page_and_table() -> None:
    assert format_provenance(_chunk().provenance()) == "[FAKE-IC datasheet Rev. Z, s. 2–3, Tablo 9]"
