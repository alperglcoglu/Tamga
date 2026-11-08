"""Synthetic PDF writer for tests: text pages, page labels, outline and metadata.

Layer: tests. Builds small, real PDF files with pypdf objects (Helvetica text, one line per
text operator) so the PDF parser and backends are tested on genuine PDF structure. Every name
in the generated documents is obviously fake.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

PAGE_W = 612
PAGE_H = 792


@dataclass(frozen=True)
class LabelRange:
    """A ``/PageLabels`` range: zero-based first/last page, style (``/D``, ``/r``...), start."""

    first: int
    last: int
    style: str = "/D"
    start: int = 1
    prefix: str | None = None


@dataclass(frozen=True)
class Bookmark:
    """An outline item pointing at a zero-based page; ``children`` nest under it."""

    title: str
    page: int
    children: tuple[Bookmark, ...] = ()


@dataclass
class SyntheticPdf:
    """Description of a PDF to write."""

    pages: list[list[str]]
    labels: list[LabelRange] = field(default_factory=list)
    outline: list[Bookmark] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)


def _escape(line: str) -> str:
    return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _content(lines: Sequence[str]) -> bytes:
    ops = ["BT", "/F1 9 Tf", "11 TL", f"40 {PAGE_H - 50} Td"]
    for line in lines:
        ops.append(f"({_escape(line)}) Tj T*")
    ops.append("ET")
    return "\n".join(ops).encode("cp1252")


def write_pdf(path: Path, spec: SyntheticPdf) -> Path:
    """Write ``spec`` to ``path`` and return the path."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    font_ref = writer._add_object(font)
    for lines in spec.pages:
        page = writer.add_blank_page(PAGE_W, PAGE_H)
        stream = DecodedStreamObject()
        stream.set_data(_content(lines))
        page[NameObject("/Contents")] = writer._add_object(stream)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
    for lr in spec.labels:
        writer.set_page_label(lr.first, lr.last, style=lr.style, prefix=lr.prefix, start=lr.start)  # type: ignore[arg-type]

    def add(items: Sequence[Bookmark], parent: object = None) -> None:
        for bm in items:
            ref = writer.add_outline_item(bm.title, bm.page, parent=parent)  # type: ignore[arg-type]
            add(bm.children, ref)

    add(spec.outline)
    if spec.metadata:
        writer.add_metadata(spec.metadata)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        writer.write(fh)
    return path
