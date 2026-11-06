"""Extra facts a register source can contribute besides registers (sources-level contract).

Layer: sources/registers. :class:`~tamga.core.parsers.RegisterParseResult` carries registers
and unrecognized content only. Some structural sources also state facts that ``platform init``
needs: the vendor prefixes their names use, the device's internal blocks, bus command codes
(e.g. SPI read/write command bytes defined in a vendor header) and identifier aliases defined by
the source (SVD ``dim`` expansion). A parser that knows such facts implements
:class:`HintingRegisterParser`; every fact keeps its document provenance (``exact``). The
contract lives here, not in Core, because only the package builder consumes it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field

from tamga.core.base import TamgaModel
from tamga.core.device import CommandCode, DeviceBlock
from tamga.core.identifiers import IdentifierAlias
from tamga.core.parsers import ParseContext, RegisterParseResult


class SourceHints(TamgaModel):
    """Facts beyond registers, each with document provenance."""

    vendor_prefixes: list[str] = Field(default_factory=list)
    blocks: list[DeviceBlock] = Field(default_factory=list)
    command_codes: list[CommandCode] = Field(default_factory=list)
    aliases: list[IdentifierAlias] = Field(default_factory=list)


@runtime_checkable
class HintingRegisterParser(Protocol):
    """A register source parser that also returns :class:`SourceHints` from the same parse."""

    def parse_with_hints(self, path: Path, context: ParseContext) -> tuple[RegisterParseResult, SourceHints]:
        """Parse ``path`` once and return registers plus hints."""
        ...
