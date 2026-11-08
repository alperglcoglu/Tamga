"""Tests of tool models and MCPServer tool signatures (bodies are not implemented in Phase 1)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from tamga.core.enums import Confidence, Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode
from tamga.core.tool_names import ToolName
from tamga.tools import server
from tamga.tools.models import (
    CompileCheckInput,
    CompileCheckOutput,
    RegisterGenerateHeaderInput,
    RegisterLookupInput,
    ToolchainCompileResult,
    register_not_found_error,
)
from tests.factories import header_prov


def test_every_tool_is_registered_with_its_contract_name() -> None:
    mcp = server.build_server()
    tools = asyncio.run(mcp.list_tools())
    assert sorted(t.name for t in tools) == sorted(n.value for n in ToolName)
    assert all(t.description for t in tools)


def test_only_later_phase_tools_are_not_implemented(tmp_path: Path) -> None:
    from tamga.tools.context import load_context
    from tamga.tools.models import MemoryProfileInput, ModelFootprintInput, ProtocolDecodeInput
    from tests.factories import FakeTools, search_ok, write_project

    tools = FakeTools()
    ctx = load_context(write_project(tmp_path), which=tools.which, run=tools.run, search_providers=search_ok)
    later = [
        (ToolName.MEMORY_PROFILE, MemoryProfileInput(elf_path="fw.elf")),
        (
            ToolName.PROTOCOL_DECODE,
            ProtocolDecodeInput.model_validate({"package": "p", "device": "d", "bus": "spi", "transactions": [{}]}),
        ),
        (
            ToolName.MODEL_FOOTPRINT,
            ModelFootprintInput.model_validate({"model_path": "m.tflite", "framework": "tflite"}),
        ),
    ]
    for name, params in later:
        res = server.run_tool(ctx, name, params)
        assert res.structured_content is not None and res.structured_content["error"]["code"] == "NOT_IMPLEMENTED"
    res = server.run_tool(ctx, ToolName.REGISTER_LOOKUP, RegisterLookupInput(name="FAKE_REG"))
    assert res.structured_content is not None
    assert res.structured_content["error"]["code"] == "REGISTER_NOT_FOUND"  # implemented: a real answer


def test_register_not_found_points_to_doc_search() -> None:
    err = register_not_found_error("FAKE_REG")
    assert err.code is ErrorCode.REGISTER_NOT_FOUND
    assert ToolName.DOC_SEARCH.value in err.hint
    assert err.details["suggested_tool"] == ToolName.DOC_SEARCH.value


def test_generate_header_needs_a_selection() -> None:
    with pytest.raises(ValidationError):
        RegisterGenerateHeaderInput(package="p", device="d", header_name="fake.h")
    RegisterGenerateHeaderInput(package="p", device="d", header_name="fake.h", blocks=["B"])


def test_compile_check_accepts_several_toolchains() -> None:
    inp = CompileCheckInput.model_validate(
        {"files": [{"path": "a.c", "content": "int x;"}], "toolchains": ["host", "target"]}
    )
    assert inp.toolchains == ["host", "target"]


def _compile_result(**overrides: object) -> ToolchainCompileResult:
    data: dict[str, object] = {
        "toolchain_id": "host",
        "success": True,
        "duration_ms": 5,
        "provenance": {"origin": "tool_run", "tool": "gcc", "version": "0.0.0-fake", "command_line": ["gcc", "a.c"]},
    }
    data.update(overrides)
    return ToolchainCompileResult.model_validate(data)


def test_version_mismatch_is_reported_partial_with_real_version() -> None:
    item = _compile_result(expected_version=">=99", version_in_range=False)
    env = CompileCheckOutput(
        status=ResultStatus.PARTIAL,
        confidence=Confidence.EXACT,
        profile=Profile.STANDARD,
        items=[item],
        provenance=[item.provenance],
        warnings=[
            EnvelopeWarning(
                code=ErrorCode.TOOLCHAIN_VERSION_MISMATCH, message="0.0.0-fake not in >=99", component="host"
            )
        ],
    )
    assert env.items[0].provenance.version == "0.0.0-fake"
    assert env.items[0].success is True


def test_compile_result_requires_tool_run_provenance_and_version() -> None:
    with pytest.raises(ValidationError):
        _compile_result(provenance=header_prov())
    with pytest.raises(ValidationError, match="real compiler version"):
        _compile_result(
            expected_version=">=1",
            version_in_range=True,
            provenance={"origin": "tool_run", "tool": "gcc", "command_line": ["gcc"]},
        )
    with pytest.raises(ValidationError, match="together"):
        _compile_result(expected_version=">=1")
