"""MCP server (MCP Python SDK v2 ``MCPServer``, stdio): tool registration and dispatch.

Layer: tools (thin MCP adapter; Streamable HTTP in Phase 9). The functions below document *when* the
agent should call each tool; their docstrings become the MCP tool descriptions. :func:`build_server`
registers one wrapper per tool bound to a :class:`~tamga.tools.context.ToolContext`: it opens a call
scope (call id for the structured log), runs the tool body, and hands the envelope to
:func:`tamga.tools.output.finish` (size limit, paging, profile, session record). Tools of later phases
(``memory_profile``, ``protocol_decode``, ``model_footprint``) answer with a ``NOT_IMPLEMENTED`` error
envelope. Without a context (``build_server()``), every tool answers ``CONFIG_INVALID``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from pydantic import BaseModel

from tamga.constants import PACKAGE_VERSION, PRODUCT_NAME, SLOGAN
from tamga.core.enums import Profile
from tamga.core.envelope import ResultEnvelope
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.structured_log import call_scope
from tamga.core.tool_names import ToolName
from tamga.tools import analyze, codegen, compile, doc_tools, platform_tools, register_tools
from tamga.tools.context import ToolContext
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

_PHASE_MSG = "documentation stub: tools run through build_server(ctx)"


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


INPUT_MODELS: dict[ToolName, type[BaseModel]] = {
    ToolName.PLATFORM_INFO: PlatformInfoInput,
    ToolName.REGISTER_LOOKUP: RegisterLookupInput,
    ToolName.REGISTER_GENERATE_HEADER: RegisterGenerateHeaderInput,
    ToolName.DOC_SEARCH: DocSearchInput,
    ToolName.COMPILE_CHECK: CompileCheckInput,
    ToolName.STATIC_ANALYZE: StaticAnalyzeInput,
    ToolName.MEMORY_PROFILE: MemoryProfileInput,
    ToolName.PROTOCOL_DECODE: ProtocolDecodeInput,
    ToolName.MODEL_FOOTPRINT: ModelFootprintInput,
}
PLANNED_PHASE: dict[ToolName, int] = {
    ToolName.MEMORY_PROFILE: 6,
    ToolName.PROTOCOL_DECODE: 7,
    ToolName.MODEL_FOOTPRINT: 7,
}


def run_tool(ctx: ToolContext | None, name: ToolName, params: Any) -> CallToolResult:
    """Run one tool body inside a call scope and turn its envelope into the MCP result."""
    with call_scope():
        return _run(ctx, name, params)


def _run(ctx: ToolContext | None, name: ToolName, params: Any) -> CallToolResult:
    from tamga.tools.output import finish

    profile = getattr(params, "profile", None)
    arguments = params.model_dump(mode="json", exclude_defaults=True)
    if ctx is None:
        env: ResultEnvelope[Any] = ResultEnvelope[Any].failure(
            ToolError.of(ErrorCode.CONFIG_INVALID, "the server was started without a project config"),
            profile or Profile.STANDARD,
        )
        return _bare(env)
    profile = ctx.profile(profile)
    if name in PLANNED_PHASE:
        env = ResultEnvelope[Any].failure(
            ToolError.of(ErrorCode.NOT_IMPLEMENTED, f"{name.value} is planned for phase {PLANNED_PHASE[name]}"),
            profile,
        )
        return finish(ctx, name, arguments, env)
    try:
        if name is ToolName.PLATFORM_INFO:
            return finish(ctx, name, arguments, platform_tools.platform_info(ctx, params))
        if name is ToolName.REGISTER_LOOKUP:
            return finish(ctx, name, arguments, register_tools.register_lookup(ctx, params))
        if name is ToolName.REGISTER_GENERATE_HEADER:
            return finish(ctx, name, arguments, codegen.register_generate_header(ctx, params))
        if name is ToolName.DOC_SEARCH:
            env, offset = doc_tools.doc_search(ctx, params)
            return finish(ctx, name, arguments, env, offset=offset, pageable=True)
        if name is ToolName.COMPILE_CHECK:
            return finish(ctx, name, arguments, compile.compile_check(ctx, params))
        if name is ToolName.STATIC_ANALYZE:
            return finish(ctx, name, arguments, analyze.static_analyze(ctx, params))
    except ValueError as exc:
        env = ResultEnvelope[Any].failure(ToolError.of(ErrorCode.INVALID_ARGUMENT, str(exc)), profile)
        return finish(ctx, name, arguments, env)
    raise AssertionError(f"unhandled tool {name}")


def _bare(env: ResultEnvelope[Any]) -> CallToolResult:
    import json

    from mcp.types import TextContent

    from tamga.tools.output import render

    payload = render(env, env.profile)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
        is_error=True,
    )


def _wrapper(ctx: ToolContext | None, name: ToolName) -> Callable[..., CallToolResult]:
    model = INPUT_MODELS[name]

    def tool(params: Any) -> CallToolResult:
        return run_tool(ctx, name, params if isinstance(params, model) else model.model_validate(params))

    tool.__name__ = name.value
    tool.__doc__ = TOOL_FUNCTIONS[name].__doc__
    tool.__annotations__ = {"params": model, "return": CallToolResult}
    return tool


def build_server(ctx: ToolContext | None = None) -> MCPServer:
    """Create the ``MCPServer`` with every tool bound to ``ctx``."""
    server = MCPServer(name=PRODUCT_NAME, version=PACKAGE_VERSION, instructions=f"{PRODUCT_NAME} — {SLOGAN}")
    for name in TOOL_FUNCTIONS:
        server.tool(name=name.value, structured_output=False)(_wrapper(ctx, name))
    return server
