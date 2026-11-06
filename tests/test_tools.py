"""Tests of tool models and MCPServer tool signatures (bodies are not implemented in Phase 1)."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from tamga.core.errors import ErrorCode
from tamga.core.tool_names import ToolName
from tamga.tools import server
from tamga.tools.models import (
    CompileCheckInput,
    RegisterGenerateHeaderInput,
    RegisterLookupInput,
    register_not_found_error,
)


def test_every_tool_is_registered_with_its_contract_name() -> None:
    mcp = server.build_server()
    tools = asyncio.run(mcp.list_tools())
    assert sorted(t.name for t in tools) == sorted(n.value for n in ToolName)
    assert all(t.description for t in tools)


def test_tool_bodies_are_not_implemented_yet() -> None:
    with pytest.raises(NotImplementedError):
        server.register_lookup(RegisterLookupInput(name="FAKE_REG"))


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
