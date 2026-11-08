"""doc_search, platform_info, the MCP stdio server, serve, session records, paging and the size limit.

Layer: tests. The fake package (session fixture) gives a datasheet with page labels; the real AD5941 checks run
when its files are present. The stdio tests start ``serve`` in a subprocess and talk MCP over stdin/stdout.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tamga.constants import CONFIG_FILENAME
from tamga.core.tool_names import ToolName
from tamga.tools import models as m
from tamga.tools.context import ToolContext, load_context
from tamga.tools.server import run_tool
from tests import tool_project as tp
from tests.fake_package import DS_ID
from tests.test_tool_registers import DEMO_CONFIG, HAVE_AD5941, call


def fake_ctx(tmp_path: Path, fake_package_root: Path, **overrides: Any) -> ToolContext:
    cfg = tp.project(tmp_path, [{"path": str(fake_package_root), "device": "FAKE-AFE1"}], **overrides)
    return load_context(cfg, session_dir=tmp_path / "session")


# --- doc_search ---------------------------------------------------------------------------------
def test_doc_search_register_definition_page(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root)
    out = call(ctx, ToolName.DOC_SEARCH, query="FKAFECON")
    assert out["status"] == "ok" and out["confidence"] == "cited"
    first = out["items"][0]
    p = first["provenance"]
    assert (p["doc_id"], p["revision"], p["printed_pages"], p["section"], p["table"]) == (
        DS_ID,
        "B",
        {"start": "7", "end": "7"},
        "6.2",
        "11",
    )
    assert p["pdf_pages"] == {"start": 8, "end": 8}
    assert first["match_tier"] == "exact_identifier" and first["source_confidence"] == "cited"
    assert "FKAFECON" in first["text"]


def test_doc_search_profiles_shorten_text_but_never_pages(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root)
    compact = call(ctx, ToolName.DOC_SEARCH, query="sequencer clock", profile="compact")
    full = call(ctx, ToolName.DOC_SEARCH, query="sequencer clock", profile="full")
    c, f = compact["items"][0], full["items"][0]
    assert c["chunk_id"] == f["chunk_id"]
    assert len(c["text"]) <= 202 and c["text_truncated"] is True
    assert f["text_truncated"] is False and len(f["text"]) > len(c["text"])
    assert isinstance(c["provenance"], str) and "s. 4" in c["provenance"]
    assert f["provenance"]["printed_pages"] == {"start": "4", "end": "4"}


def test_doc_search_filters_and_paging(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root)
    an = call(ctx, ToolName.DOC_SEARCH, query="FKAFECON", filters={"doc_id": "FAKE-AN-0007"})
    assert {i["provenance"]["doc_id"] for i in an["items"]} == {"FAKE-AN-0007"}
    page1 = call(ctx, ToolName.DOC_SEARCH, query="FKAFECON", limit=2)
    assert page1["truncated"] is True and page1["next_cursor"] == "o:2"
    page2 = call(ctx, ToolName.DOC_SEARCH, query="FKAFECON", limit=2, cursor=page1["next_cursor"])
    assert not {i["chunk_id"] for i in page1["items"]} & {i["chunk_id"] for i in page2["items"]}
    assert [i["rank"] for i in page2["items"]] == [3, 4]


def test_doc_search_missing_identifier_lists_candidates_not_results(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root)
    out = call(ctx, ToolName.DOC_SEARCH, query="FKAFECOM")
    assert out["items"] == []
    assert any("closest identifiers (not results): FKAFECON" in w["message"] for w in out["warnings"])


def test_output_limit_cuts_with_cursor(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root, limits={"max_output_bytes": 4096})
    out = call(ctx, ToolName.DOC_SEARCH, query="FKAFECON", profile="full", limit=10)
    assert out["truncated"] is True and out["next_cursor"] is not None
    assert "OUTPUT_TOO_LARGE" in [w["code"] for w in out["warnings"]]
    assert len(json.dumps(out).encode()) <= 4096


@pytest.mark.skipif(not HAVE_AD5941, reason="AD5941 files not present")
def test_ad5941_doc_search_register_and_device_specific() -> None:
    ctx = load_context(DEMO_CONFIG)
    chip = call(ctx, ToolName.DOC_SEARCH, query="CHIPID")
    p = chip["items"][0]["provenance"]
    assert (p["pdf_pages"], p["printed_pages"], p["table"]) == (
        {"start": 28, "end": 28},
        {"start": "28", "end": "28"},
        "13",
    )
    ain6 = call(ctx, ToolName.DOC_SEARCH, query="AIN6")
    assert ain6["status"] == "ok"
    flagged = [w for w in ain6["warnings"] if w["code"] == "DEVICE_SPECIFIC"]
    assert flagged and {w["component"] for w in flagged} <= {i["chunk_id"] for i in ain6["items"]}


# --- platform_info ------------------------------------------------------------------------------
def test_platform_info_profiles(tmp_path: Path, fake_package_root: Path) -> None:
    ctx = fake_ctx(tmp_path, fake_package_root)
    std = call(ctx, ToolName.PLATFORM_INFO)
    item = std["items"][0]
    assert (item["package_id"], item["device_id"], item["kind"], item["access_model"]) == (
        "fake_afe",
        "FAKE-AFE1",
        "peripheral_ic",
        "spi",
    )
    assert item["bus_protocol"] is not None and "FKAFE" in item["blocks"]
    assert "bus_protocol.max_clock_hz" in item["missing_facts"]
    assert item["coverage"]["exact"] > 0 and item["sources"] == []
    full = call(ctx, ToolName.PLATFORM_INFO, profile="full")
    assert full["items"][0]["sources"] and full["items"][0]["register_addressing"] is not None
    compact = call(ctx, ToolName.PLATFORM_INFO, profile="compact")
    assert compact["items"][0]["blocks"] == [] and isinstance(compact["items"][0]["provenance"], str)
    missing = call(ctx, ToolName.PLATFORM_INFO, package="nope")
    assert missing["status"] == "error" and missing["error"]["code"] == "PACKAGE_NOT_FOUND"


def test_server_starts_without_packages_and_says_why(tmp_path: Path) -> None:
    cfg = tp.project(tmp_path, [{"path": "pkgs/absent", "device": "X"}])
    ctx = load_context(cfg, session_dir=tmp_path / "s")
    info = call(ctx, ToolName.PLATFORM_INFO)
    assert info["status"] == "error" and "PACKAGE_NOT_FOUND" in info["error"]["hint"]
    lookup = call(ctx, ToolName.REGISTER_LOOKUP, name="X")
    assert lookup["error"]["code"] == "PACKAGE_NOT_FOUND" and "pkgs/absent" in lookup["error"]["hint"]
    search = call(ctx, ToolName.DOC_SEARCH, query="X")
    assert search["error"]["code"] == "SEARCH_UNAVAILABLE"


# --- server plumbing ----------------------------------------------------------------------------
def test_later_phase_tools_answer_not_implemented(tmp_path: Path) -> None:
    ctx = tp.spi_and_mcu_context(tmp_path)
    res = run_tool(ctx, ToolName.MEMORY_PROFILE, m.MemoryProfileInput(elf_path="fw.elf"))
    assert res.is_error and res.structured_content is not None
    assert res.structured_content["error"]["code"] == "NOT_IMPLEMENTED"
    ok = run_tool(ctx, ToolName.PLATFORM_INFO, m.PlatformInfoInput())
    assert not ok.is_error


def test_every_call_is_recorded_in_the_session(tmp_path: Path) -> None:
    ctx = tp.spi_and_mcu_context(tmp_path)
    call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL", package="fake_spi")
    call(ctx, ToolName.REGISTER_LOOKUP, name="FKNONE", package="fake_spi")
    lines = [json.loads(x) for x in (tmp_path / "session" / "calls.jsonl").read_text().splitlines()]
    assert [(e["tool"], e["status"]) for e in lines] == [("register_lookup", "ok"), ("register_lookup", "error")]
    assert lines[0]["arguments"] == {"name": "FKCTRL", "package": "fake_spi"}
    assert lines[0]["item_provenance"][0].startswith("[fake_spi.json:")
    assert lines[1]["error"] == "REGISTER_NOT_FOUND" and lines[0]["call_id"]


def _serve(cfg: Path, session: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", "from tamga.cli import app; app()", "serve", "--config", str(cfg)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**__import__("os").environ, "TAMGA_SESSION_DIR": str(session)},
    )


def test_stdout_carries_only_mcp_messages_even_with_startup_problems(tmp_path: Path) -> None:
    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    cfg = tp.project(
        tmp_path,
        [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}, {"path": "pkgs/absent", "device": "X"}],
        toolchains=[{"id": "t", "kind": "gcc", "role": "target", "path": str(tmp_path / "no-cc")}],
    )
    proc = _serve(cfg, tmp_path / "s")
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    }
    out, err = proc.communicate(json.dumps(init).encode() + b"\n", timeout=60)
    stdout_lines = [ln for ln in out.decode().splitlines() if ln.strip()]
    assert stdout_lines, err.decode()
    for line in stdout_lines:
        assert json.loads(line)["jsonrpc"] == "2.0"
    assert json.loads(stdout_lines[0])["id"] == 1
    stderr = err.decode()
    assert "TOOLCHAIN_MISSING" in stderr and "PACKAGE_NOT_FOUND" in stderr


def test_mcp_client_over_stdio(tmp_path: Path) -> None:
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    ctx_dir = tmp_path
    tp.write_spi_package(ctx_dir / "pkgs" / "fake_spi")
    cfg = tp.project(ctx_dir, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}])

    async def scenario() -> tuple[list[str], dict[str, Any], dict[str, Any]]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from tamga.cli import app; app()", "serve", "--config", str(cfg)],
            env={**__import__("os").environ, "TAMGA_SESSION_DIR": str(tmp_path / "s")},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = [t.name for t in (await session.list_tools()).tools]
            info = await session.call_tool("platform_info", {"params": {}})
            lookup = await session.call_tool("register_lookup", {"params": {"name": "FKSTAT"}})
            assert info.structured_content is not None and lookup.structured_content is not None
            return tools, info.structured_content, lookup.structured_content

    tools, info, lookup = asyncio.run(scenario())
    assert sorted(tools) == sorted(n.value for n in ToolName)
    assert info["items"][0]["device_id"] == tp.SPI_DEVICE
    assert lookup["items"][0]["definition"]["address"]["value"] == 0x10
    assert (tmp_path / "s").is_dir() and any((tmp_path / "s").rglob("calls.jsonl"))


def test_serve_refuses_only_an_unusable_config(tmp_path: Path) -> None:
    bad = tmp_path / CONFIG_FILENAME
    bad.write_text(yaml.safe_dump({"profile": "loud"}))
    proc = _serve(bad, tmp_path / "s")
    out, err = proc.communicate(b"", timeout=60)
    assert proc.returncode == 2 and out == b""
    assert b"CONFIG_INVALID" in err
