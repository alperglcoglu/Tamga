"""Parser contracts for both sides of the data flow.

Layer: core. :class:`RegisterSourceParser` turns structural files (SVD, C header,
register_json, vendor XML) into register definitions; :class:`DocumentParser` turns
documents (PDF) into chunks. They never call each other: a document parser only receives
the register side's names as a read-only :class:`IdentifierVocabulary`. Implementations
live under ``tamga.sources`` or in third-party packages and are found via
:mod:`tamga.core.registry`; adding one never changes Core.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field

from tamga.core.base import TamgaModel
from tamga.core.documents import DocumentChunk, PageMappingReport
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.provenance import LineRange
from tamga.core.registers import IdentifierVocabulary, RegisterDefinition


class ParseContext(TamgaModel):
    """Package/device a file is parsed for, plus its recorded hash."""

    package_id: str
    device_id: str | None = None
    source_hash: str
    relative_path: str = Field(description="Path relative to the package root, used in provenance.")
    doc_id: str | None = None
    revision: str | None = None


class UnrecognizedContent(TamgaModel):
    """A part of a file the parser could not interpret (reported, never guessed)."""

    lines: LineRange | None = None
    excerpt: str = Field(max_length=500)
    reason: str


class RegisterParseResult(TamgaModel):
    """Output of a register source parser."""

    registers: list[RegisterDefinition] = Field(default_factory=list)
    unrecognized: list[UnrecognizedContent] = Field(default_factory=list)
    detected_sub_format: SourceSubFormat | None = None


class DocumentParseResult(TamgaModel):
    """Output of a document parser."""

    chunks: list[DocumentChunk] = Field(default_factory=list)
    page_mapping: PageMappingReport
    warnings: list[str] = Field(default_factory=list)


@runtime_checkable
class RegisterSourceParser(Protocol):
    """Parser for one structural register source format."""

    parser_id: str
    source_kinds: frozenset[SourceKind]

    def can_parse(self, path: Path) -> float:
        """Confidence in [0, 1] that this parser understands ``path``; 0 means no."""
        ...

    def parse(self, path: Path, context: ParseContext) -> RegisterParseResult:
        """Parse ``path``; every register carries document provenance."""
        ...


@runtime_checkable
class DocumentParser(Protocol):
    """Parser for one document format (e.g. PDF through a PdfBackend)."""

    parser_id: str
    source_kinds: frozenset[SourceKind]

    def can_parse(self, path: Path) -> float:
        """Confidence in [0, 1] that this parser understands ``path``; 0 means no."""
        ...

    def parse(self, path: Path, identifiers: IdentifierVocabulary, context: ParseContext) -> DocumentParseResult:
        """Split ``path`` into chunks, tagging known identifiers (read-only vocabulary)."""
        ...
