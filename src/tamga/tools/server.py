"""MCP server (MCP Python SDK v2 ``MCPServer``): tool signatures and registration.

Layer: tools (thin MCP adapter; transport stdio first, Streamable HTTP in Phase 9). Tool
bodies arrive in Phase 3+. Each
function documents *when* the agent should call it. In Phase 1 every body raises
``NotImplementedError``; :func:`build_server` only registers the signatures.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer

from tamga.constants import PACKAGE_VERSION, PRODUCT_NAME, SLOGAN
from tamga.core.tool_names import ToolName
from tamga.tools.models import (
    CompileCheckInput,
    CompileCheckOutput,
    DocSearchInput,
    DocSearchOutput,
    MemoryProfileInput,
    MemoryProfileOutput,
    ModelFootprintInput,
    ModelFootprintOutput,
    PlatformInfoInput,
    PlatformInfoOutput,
    ProtocolDecodeInput,
    ProtocolDecodeOutput,
    RegisterGenerateHeaderInput,
    RegisterGenerateHeaderOutput,
    RegisterLookupInput,
    RegisterLookupOutput,
    StaticAnalyzeInput,
    StaticAnalyzeOutput,
)

_PHASE_MSG = "planned for a later phase"


def platform_info(params: PlatformInfoInput) -> PlatformInfoOutput:
    """Describe the loaded platform packages and devices.

    Call first in a session, or whenever you need to know which devices, blocks, access
    model (memory_mapped / spi / i2c) and source coverage are available before looking up
    registers or generating code.
    """
    raise NotImplementedError(_PHASE_MSG)


def register_lookup(params: RegisterLookupInput) -> RegisterLookupOutput:
    """Return a register's address, width, access, reset value and fields from structural sources.

    Call whenever you need any register fact; never write an address or bit position from
    memory. If the register is not found the error hint tells you to call doc_search.
    Conflicting sources are returned side by side and must be shown to the user.
    """
    raise NotImplementedError(_PHASE_MSG)


def register_generate_header(params: RegisterGenerateHeaderInput) -> RegisterGenerateHeaderOutput:
    """Generate C register access code for selected registers/blocks of one device.

    Call instead of hand-writing register definitions. memory_mapped devices get volatile
    access macros; spi/i2c devices get accessor functions that call the project's
    transaction-level port API (one port call per register access, status propagated).
    No HAL is assumed.
    """
    raise NotImplementedError(_PHASE_MSG)


def doc_search(params: DocSearchInput) -> DocSearchOutput:
    """Search datasheets, reference manuals, errata and app notes; results cite pages.

    Call for behaviour, timing, sequences, errata and anything not in structural sources,
    or when register_lookup reports REGISTER_NOT_FOUND. Quote the returned citation.
    """
    raise NotImplementedError(_PHASE_MSG)


def compile_check(params: CompileCheckInput) -> CompileCheckOutput:
    """Compile C sources with one or more configured toolchains; results per toolchain.

    Call after generating or editing C code and before presenting it as working. A compiler
    whose version is outside the configured range still compiles: the envelope is ``partial``
    with a version warning and the real version is in each result's tool-run provenance.
    """
    raise NotImplementedError(_PHASE_MSG)


def static_analyze(params: StaticAnalyzeInput) -> StaticAnalyzeOutput:
    """Run the configured static analyzers and return rule-check findings.

    Call after compile_check succeeds. Findings are not a compliance certification.
    """
    raise NotImplementedError(_PHASE_MSG)


def memory_profile(params: MemoryProfileInput) -> MemoryProfileOutput:
    """Report flash/RAM usage per region and top symbols of a linked ELF.

    Call when the user asks about memory use or before claiming that code fits a device.
    """
    raise NotImplementedError(_PHASE_MSG)


def protocol_decode(params: ProtocolDecodeInput) -> ProtocolDecodeOutput:
    """Decode captured SPI/I2C transactions into register reads/writes.

    Call when the user provides a logic-analyzer capture to debug driver traffic.
    """
    raise NotImplementedError(_PHASE_MSG)


def model_footprint(params: ModelFootprintInput) -> ModelFootprintOutput:
    """Estimate flash/RAM/MACs of a TinyML model for a target device.

    Call before choosing or deploying a model on a constrained device; values are estimates.
    """
    raise NotImplementedError(_PHASE_MSG)


TOOL_FUNCTIONS: dict[ToolName, Callable[..., Any]] = {
    ToolName.PLATFORM_INFO: platform_info,
    ToolName.REGISTER_LOOKUP: register_lookup,
    ToolName.REGISTER_GENERATE_HEADER: register_generate_header,
    ToolName.DOC_SEARCH: doc_search,
    ToolName.COMPILE_CHECK: compile_check,
    ToolName.STATIC_ANALYZE: static_analyze,
    ToolName.MEMORY_PROFILE: memory_profile,
    ToolName.PROTOCOL_DECODE: protocol_decode,
    ToolName.MODEL_FOOTPRINT: model_footprint,
}


def build_server() -> MCPServer:
    """Create the ``MCPServer`` and register every tool signature."""
    server = MCPServer(name=PRODUCT_NAME, version=PACKAGE_VERSION, instructions=f"{PRODUCT_NAME} — {SLOGAN}")
    for name, fn in TOOL_FUNCTIONS.items():
        server.tool(name=name.value)(fn)
    return server
