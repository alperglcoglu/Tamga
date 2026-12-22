"""Input and output models of the nine Tamga tools.

Layer: tools. Every output item subclasses :class:`~tamga.core.envelope.ProvenancedItem`
and is returned inside a :class:`~tamga.core.envelope.ResultEnvelope`, so no tool can
return unsourced data. Related: :mod:`tamga.tools.server` (MCPServer tool signatures).
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.device import AccessModel, BusProtocol, DeviceKind, RegisterAddressing
from tamga.core.enums import Confidence, MatchKind, MatchTier, Profile, SourceKind
from tamga.core.envelope import ProvenancedItem, ResultEnvelope
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.lookup_policy import NameMatch
from tamga.core.platform_package import CoverageSummary, SourceEntry
from tamga.core.provenance import Sourced, ToolRunProvenance
from tamga.core.registers import RegisterConflict, RegisterDefinition
from tamga.core.search import SearchFilters, SearchResult
from tamga.core.tool_names import ToolName


class ToolInput(TamgaModel):
    """Base class of tool inputs; ``profile`` overrides the project default."""

    profile: Profile | None = None


# --- platform_info -----------------------------------------------------------------


class PlatformInfoInput(ToolInput):
    """List loaded packages/devices, or describe one."""

    package: str | None = None
    device: str | None = None


class PlatformInfoItem(ProvenancedItem):
    """Summary of one device of one package."""

    package_id: str
    package_version: str
    device_id: str
    kind: DeviceKind
    access_model: AccessModel
    blocks: list[str] = Field(default_factory=list)
    source_count: int = Field(ge=0)
    coverage: CoverageSummary
    bus_protocol: BusProtocol | None = Field(
        default=None, description="spi/i2c bus facts, each sourced (standard and full profiles)."
    )
    register_addressing: RegisterAddressing | None = Field(default=None, description="Full profile only.")
    missing_facts: list[str] = Field(
        default_factory=list,
        description="Bus/addressing facts no source states (look them up with doc_search; never guess).",
    )
    sources: list[SourceEntry] = Field(default_factory=list, description="Full profile only.")


# --- register_lookup ---------------------------------------------------------------


class RegisterLookupInput(ToolInput):
    """Look up a register (and optionally fields) by name."""

    name: str = Field(min_length=1)
    package: str | None = None
    device: str | None = None
    block: str | None = None
    include_fields: bool = True


class RegisterLookupItem(ProvenancedItem):
    """One matching register definition, with how it matched and any conflicts."""

    match_tier: MatchTier
    match_kind: MatchKind
    match_warning: str | None = Field(default=None, description="e.g. 'index mapping not verified'.")
    definition: RegisterDefinition
    conflicts: list[RegisterConflict] = Field(default_factory=list)
    access_model: Sourced[AccessModel] = Field(description="How the device's registers are reached.")
    data_width: Sourced[int] | None = Field(
        default=None,
        description=(
            "Width used for access: the register's own (definition provenance) or the device's "
            "register_addressing (its provenance). None means no source states it; the envelope then "
            "carries a FACT_MISSING warning and no access code is generated for this register."
        ),
    )


def register_not_found_error(name: str, closest: Sequence[NameMatch] = ()) -> ToolError:
    """Error returned when no structural source defines ``name``; points to doc_search.

    ``closest`` are partial matches from :func:`tamga.core.lookup_policy.resolve_register_name`.
    They are listed in ``details["closest_candidates"]`` only; they are other registers, never
    the answer, and no item is returned for them.
    """
    candidates = [{"name": c.name, "match_kind": c.match.kind.value} for c in closest]
    hint = (
        f"Call {ToolName.DOC_SEARCH.value}(query={name!r}) to locate it in the documents; "
        "cite the result and do not guess the address or bit positions."
    )
    if candidates:
        hint += " Closest known names are different registers; ask the user before using one."
    return ToolError.of(
        ErrorCode.REGISTER_NOT_FOUND,
        f"register {name!r} not found in any structural source",
        hint=hint,
        suggested_tool=ToolName.DOC_SEARCH.value,
        suggested_query=name,
        closest_candidates=candidates,
    )


# --- register_generate_header ------------------------------------------------------


class HeaderMode(StrEnum):
    """Kind of access code to generate."""

    AUTO = "auto"
    """Choose from the device's access model."""
    MEMORY_MAPPED = "memory_mapped"
    """``volatile`` access macros on absolute addresses."""
    BUS_PORT = "bus_port"
    """Accessor functions calling the configured transaction-level port API (spi/i2c)."""


class RegisterGenerateHeaderInput(ToolInput):
    """Generate a C header for selected registers/blocks of one device."""

    package: str
    device: str
    registers: list[str] = Field(default_factory=list)
    blocks: list[str] = Field(default_factory=list)
    mode: HeaderMode = HeaderMode.AUTO
    header_name: str = Field(pattern=r"^[A-Za-z0-9_]+\.h$")

    @model_validator(mode="after")
    def _selection(self) -> RegisterGenerateHeaderInput:
        if not self.registers and not self.blocks:
            raise ValueError("select at least one register or block")
        return self


class GeneratedHeaderItem(ProvenancedItem):
    """Generated header; provenance is ``derived`` from the register sources it used."""

    header_name: str
    mode: HeaderMode
    content: str
    registers: list[str]
    assumes_hal: bool = Field(default=False, description="Always false: no HAL is assumed.")


# --- doc_search --------------------------------------------------------------------


class DocSearchInput(ToolInput):
    """Search the package documents."""

    query: str = Field(min_length=1)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    limit: int | None = Field(default=None, ge=1, le=200)
    cursor: str | None = None


class DocSearchItem(SearchResult):
    """A search result plus the chunk text; shortening the text never changes the page locators."""

    text: str | None = Field(default=None, description="Chunk text (shortened in the compact profile).")
    text_truncated: bool = Field(
        default=False, description="True when ``text`` was shortened; ask again with profile=full for all of it."
    )


# --- compile_check -----------------------------------------------------------------


class SourceFile(TamgaModel):
    """An in-memory C source file to compile."""

    path: str = Field(min_length=1, description="Name used in diagnostics, e.g. 'drv/exic.c'.")
    content: str


class CompileCheckInput(ToolInput):
    """Compile the same sources with one or more configured toolchains."""

    files: list[SourceFile] = Field(min_length=1)
    toolchains: list[str] = Field(default_factory=list, description="Toolchain ids; empty = all.")
    extra_flags: list[str] = Field(default_factory=list)
    syntax_only: bool = True


class DiagnosticSeverity(StrEnum):
    """Compiler diagnostic severity."""

    ERROR = "error"
    WARNING = "warning"
    NOTE = "note"


class Diagnostic(TamgaModel):
    """One compiler diagnostic."""

    severity: DiagnosticSeverity
    file: str
    line: int | None = None
    column: int | None = None
    message: str
    flag: str | None = Field(default=None, description="e.g. '-Wconversion'.")


class ToolchainCompileResult(ProvenancedItem):
    """Result for one toolchain; provenance is the exact compiler run with its real version.

    A version outside the configured range does not stop compilation (policy ``warn``): the
    result is still produced, ``version_in_range`` is false and the envelope is ``partial``
    with a ``TOOLCHAIN_VERSION_MISMATCH`` warning. Blocking (policy ``block``) is the job of the
    critical ``before_compile`` hook (Phase 4).
    """

    toolchain_id: str
    success: bool
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    duration_ms: int = Field(ge=0)
    expected_version: str | None = Field(default=None, description="Configured version range, if any.")
    version_in_range: bool | None = Field(default=None, description="None when no range is configured.")
    provenance: ToolRunProvenance

    @model_validator(mode="after")
    def _version_facts(self) -> ToolchainCompileResult:
        if (self.expected_version is None) != (self.version_in_range is None):
            raise ValueError("expected_version and version_in_range must be given together")
        if self.expected_version is not None and self.provenance.version is None:
            raise ValueError("the real compiler version must be recorded in the tool-run provenance")
        return self


# --- static_analyze ----------------------------------------------------------------


class StaticAnalyzeInput(ToolInput):
    """Run configured analyzers; results are rule-check findings, not compliance claims."""

    files: list[SourceFile] = Field(min_length=1)
    analyzers: list[str] = Field(default_factory=list, description="Analyzer kinds; empty = enabled.")
    rule_sets: list[str] = Field(default_factory=list)


class AnalyzerFinding(ProvenancedItem):
    """One finding of one analyzer run."""

    analyzer: str
    rule_id: str
    severity: str
    file: str
    line: int | None = None
    message: str
    suppressed: bool = False
    suppression_reason: str | None = None


# --- memory_profile ----------------------------------------------------------------


class MemoryProfileInput(ToolInput):
    """Report flash/RAM usage of a linked ELF (optionally with the map file)."""

    elf_path: str
    map_path: str | None = None
    package: str | None = None
    device: str | None = None
    top_symbols: int = Field(default=20, ge=0, le=1000)


class MemoryRegionUsage(ProvenancedItem):
    """Usage of one memory region; ``exact`` from ELF, ``estimate`` when inferred."""

    region: str
    used_bytes: int = Field(ge=0)
    size_bytes: int | None = Field(default=None, ge=0)
    confidence: Confidence


# --- protocol_decode ---------------------------------------------------------------


class BusKind(StrEnum):
    """Buses whose captures can be decoded."""

    SPI = "spi"
    I2C = "i2c"


class BusTransaction(TamgaModel):
    """One captured transaction (hex bytes, e.g. MOSI and MISO for SPI)."""

    mosi: str = Field(default="", pattern=r"^([0-9A-Fa-f]{2})*$")
    miso: str = Field(default="", pattern=r"^([0-9A-Fa-f]{2})*$")


class ProtocolDecodeInput(ToolInput):
    """Decode a bus capture against a device's bus protocol and register map."""

    package: str
    device: str
    bus: BusKind
    transactions: list[BusTransaction] = Field(min_length=1)


class DecodedTransaction(ProvenancedItem):
    """Interpretation of one transaction; provenance is derived from the protocol facts."""

    index: int = Field(ge=0)
    command: str | None = None
    register_name: str | None = None
    address: int | None = None
    value: int | None = None
    notes: list[str] = Field(default_factory=list)


# --- model_footprint ---------------------------------------------------------------


class ModelFramework(StrEnum):
    """Model formats whose footprint can be estimated."""

    TFLITE = "tflite"
    ONNX = "onnx"


class ModelFootprintInput(ToolInput):
    """Estimate flash/RAM/ops of a TinyML model for a target."""

    model_path: str
    framework: ModelFramework
    toolchain: str | None = None
    package: str | None = None
    device: str | None = None


class ModelFootprintItem(ProvenancedItem):
    """Footprint estimate (confidence ``estimate`` unless measured from a linked image)."""

    flash_bytes: int | None = Field(default=None, ge=0)
    ram_bytes: int | None = Field(default=None, ge=0)
    macs: int | None = Field(default=None, ge=0)
    unsupported_ops: list[str] = Field(default_factory=list)
    confidence: Confidence


# --- envelopes ---------------------------------------------------------------------

PlatformInfoOutput = ResultEnvelope[PlatformInfoItem]
RegisterLookupOutput = ResultEnvelope[RegisterLookupItem]
RegisterGenerateHeaderOutput = ResultEnvelope[GeneratedHeaderItem]
DocSearchOutput = ResultEnvelope[DocSearchItem]
CompileCheckOutput = ResultEnvelope[ToolchainCompileResult]
StaticAnalyzeOutput = ResultEnvelope[AnalyzerFinding]
MemoryProfileOutput = ResultEnvelope[MemoryRegionUsage]
ProtocolDecodeOutput = ResultEnvelope[DecodedTransaction]
ModelFootprintOutput = ResultEnvelope[ModelFootprintItem]

DOC_SEARCH_KINDS: frozenset[SourceKind] = frozenset(k for k in SourceKind if k.is_pdf)
"""Document kinds doc_search covers."""
