"""Parser contracts for both sides of the data flow.

Layer: core. :class:`RegisterSourceParser` turns structural files (SVD, C header,
register_json, vendor XML) into register definitions; :class:`DocumentParser` turns
documents (PDF) into chunks. They never call each other: a document parser only receives
the register side's names as a read-only :class:`IdentifierVocabulary`. Implementations
live under ``tamga.sources`` or in third-party packages and are found via
:mod:`tamga.core.registry`; adding one never changes Core.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.device import CommandCode, DeviceBlock
from tamga.core.documents import DocumentChunk, PageMappingReport
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.identifiers import IdentifierAlias
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, LineRange, Provenance
from tamga.core.registers import IdentifierVocabulary, RegisterDefinition


class ParseContext(TamgaModel):
    """Package/device a file is parsed for, plus its recorded hash."""

    package_id: str
    device_id: str | None = None
    source_hash: str
    relative_path: str = Field(description="Path relative to the package root, used in provenance.")
    doc_id: str | None = None
    revision: str | None = None
    source_kind: SourceKind | None = Field(
        default=None, description="Kind recorded in platform.yaml; a parser uses it instead of guessing."
    )


class UnrecognizedContent(TamgaModel):
    """A part of a file the parser could not interpret (reported, never guessed)."""

    lines: LineRange | None = None
    excerpt: str = Field(max_length=500)
    reason: str


def _from_source(p: Provenance) -> bool:
    if isinstance(p, DocumentProvenance):
        return True
    if isinstance(p, DerivedProvenance):
        return all(_from_source(b) for b in p.based_on)
    return False


class PrefixCandidate(TamgaModel):
    """A naming prefix the source uses (e.g. ``REG_<BLOCK>_``).

    Only a proposal: it never enters identifier normalization by itself. ``platform init``
    shows it to the user and writes it to ``package.vendor_prefixes`` only when confirmed.
    """

    prefix: str
    provenance: Provenance

    @model_validator(mode="after")
    def _shape(self) -> PrefixCandidate:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", self.prefix):
            raise ValueError(f"invalid prefix {self.prefix!r}")
        return self


class RegisterParseResult(TamgaModel):
    """Output of a register source parser.

    Besides registers a structural source may state facts that are not registers: the device's
    blocks, bus command codes (e.g. SPI command bytes), identifier aliases it defines (SVD dim
    expansion) and naming prefixes. Every one of them carries provenance rooted in the source
    itself (document provenance, or derived only from document provenance).
    """

    registers: list[RegisterDefinition] = Field(default_factory=list)
    unrecognized: list[UnrecognizedContent] = Field(default_factory=list)
    detected_sub_format: SourceSubFormat | None = None
    blocks: list[DeviceBlock] = Field(default_factory=list)
    command_codes: list[CommandCode] = Field(default_factory=list)
    aliases: list[IdentifierAlias] = Field(default_factory=list)
    prefix_candidates: list[PrefixCandidate] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sourced(self) -> RegisterParseResult:
        provs: list[tuple[str, Provenance]] = [
            *((f"block {b.name}", b.provenance) for b in self.blocks),
            *((f"command code {c.name}", c.value.provenance) for c in self.command_codes),
            *((f"alias {a.alias}", a.provenance) for a in self.aliases),
            *((f"prefix {p.prefix}", p.provenance) for p in self.prefix_candidates),
        ]
        for what, prov in provs:
            if not _from_source(prov):
                raise ValueError(f"{what} must carry provenance from the parsed source")
        names = [b.name for b in self.blocks]
        if len(names) != len(set(names)):
            raise ValueError("block names must be unique")
        return self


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
