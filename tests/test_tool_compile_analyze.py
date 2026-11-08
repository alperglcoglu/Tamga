"""compile_check and static_analyze on the deliberately broken C files in ``tests/fixtures/c``.

Layer: tests. Runs the real compilers/analyzers when installed (``gcc``, ``arm-none-eabi-gcc``, ``cppcheck``,
``clang-tidy``); the missing-tool behaviour is tested with an injected PATH lookup, never by uninstalling.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from tamga.core.tool_names import ToolName
from tamga.tools.compile import suppression_findings
from tamga.tools.context import load_context
from tamga.tools.models import SourceFile
from tests import tool_project as tp
from tests.test_tool_registers import call

C = Path(__file__).parent / "fixtures" / "c"
HAVE_GCC = shutil.which("gcc") is not None
HAVE_ARM = shutil.which("arm-none-eabi-gcc") is not None
HAVE_CPPCHECK = shutil.which("cppcheck") is not None
HAVE_TIDY = shutil.which("clang-tidy") is not None


def src(name: str) -> dict[str, str]:
    return {"path": name, "content": (C / name).read_text(encoding="utf-8")}


@pytest.fixture
def ctx(tmp_path: Path) -> Any:
    return tp.spi_and_mcu_context(tmp_path)


@pytest.mark.skipif(not (HAVE_GCC and HAVE_ARM), reason="needs gcc and arm-none-eabi-gcc")
def test_syntax_error_fails_on_every_toolchain_with_location(ctx: Any) -> None:
    out = call(ctx, ToolName.COMPILE_CHECK, files=[src("syntax_error.c")])
    assert out["status"] == "ok"
    for item in out["items"]:
        assert item["success"] is False
        errors = [d for d in item["diagnostics"] if d["severity"] == "error"]
        assert errors and (errors[0]["file"], errors[0]["line"]) == ("syntax_error.c", 6)
        assert errors[0]["column"] == 1 and "expected" in errors[0]["message"]
        assert item["provenance"]["origin"] == "tool_run" and item["provenance"]["command_line"][-1].endswith(
            "syntax_error.c"
        )


@pytest.mark.skipif(not (HAVE_GCC and HAVE_ARM), reason="needs gcc and arm-none-eabi-gcc")
def test_implicit_conversion_warning_with_flag(ctx: Any) -> None:
    out = call(ctx, ToolName.COMPILE_CHECK, files=[src("implicit_conversion.c")], extra_flags=["-Wconversion"])
    for item in out["items"]:
        assert item["success"] is True
        warns = [d for d in item["diagnostics"] if d["severity"] == "warning"]
        assert [(w["file"], w["line"], w["column"], w["flag"]) for w in warns] == [
            ("implicit_conversion.c", 7, 19, "-Wconversion")
        ]


@pytest.mark.skipif(not HAVE_GCC, reason="needs gcc")
def test_compact_profile_lists_errors_only(ctx: Any) -> None:
    out = call(
        ctx,
        ToolName.COMPILE_CHECK,
        files=[src("implicit_conversion.c")],
        toolchains=["host"],
        extra_flags=["-Wconversion"],
        profile="compact",
    )
    assert out["items"][0]["diagnostics"] == [] and isinstance(out["items"][0]["provenance"], str)


@pytest.mark.skipif(not HAVE_GCC, reason="needs gcc")
def test_suppressions_are_findings(ctx: Any) -> None:
    out = call(ctx, ToolName.COMPILE_CHECK, files=[src("suppression.c")], toolchains=["host"], extra_flags=["-w"])
    sup = [(d["line"], d["message"]) for d in out["items"][0]["diagnostics"] if d["flag"] == "suppression"]
    assert (5, "suppression: #pragma diagnostic ignored -Wconversion") in sup
    assert (17, "suppression: inline cppcheck-suppress unassignedVariable") in sup
    assert (18, "suppression: inline NOLINT") in sup
    assert (20, "suppression: #pragma diag_suppress 552") in sup
    assert (None, "suppression: compiler flag -w") in sup


def test_suppression_scan_is_deterministic() -> None:
    files = [SourceFile(path="a.c", content="int x; // NOLINT(bugprone-x)\n")]
    found = suppression_findings(files, ["-Wno-unused"])
    assert [(d.line, d.message) for d in found] == [
        (1, "suppression: inline NOLINT (bugprone-x)"),
        (None, "suppression: compiler flag -Wno-unused"),
    ]


def test_missing_toolchain_is_reported(tmp_path: Path) -> None:
    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    cfg = tp.project(tmp_path, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}])
    ctx = load_context(cfg, which=lambda exe: None, run=lambda cmd, t: "", session_dir=tmp_path / "s")
    out = call(ctx, ToolName.COMPILE_CHECK, files=[src("implicit_conversion.c")])
    assert out["status"] == "error" and out["error"]["code"] == "TOOLCHAIN_MISSING"
    info = call(ctx, ToolName.PLATFORM_INFO)
    assert info["status"] == "partial"
    assert any(w["code"] == "TOOLCHAIN_MISSING" and "compile_check" in w["message"] for w in info["warnings"])


@pytest.mark.skipif(not HAVE_GCC, reason="needs gcc")
def test_version_outside_range_still_compiles_partial(tmp_path: Path) -> None:
    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    cfg = tp.project(
        tmp_path,
        [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}],
        toolchains=[{"id": "host", "kind": "gcc", "role": "host", "version": ">=99"}],
    )
    ctx = load_context(cfg, session_dir=tmp_path / "s")
    out = call(ctx, ToolName.COMPILE_CHECK, files=[src("implicit_conversion.c")])
    assert out["status"] == "partial" and out["items"][0]["success"] is True
    assert out["items"][0]["version_in_range"] is False and out["items"][0]["provenance"]["version"]
    assert [w["code"] for w in out["warnings"]] == ["TOOLCHAIN_VERSION_MISMATCH"]


def test_paths_must_stay_inside_the_work_dir(ctx: Any) -> None:
    out = call(ctx, ToolName.COMPILE_CHECK, files=[{"path": "../x.c", "content": "int x;"}])
    assert out["status"] == "error" and out["error"]["code"] == "INVALID_ARGUMENT"


@pytest.mark.skipif(not HAVE_GCC, reason="needs gcc")
def test_compile_commands_entry_is_used(tmp_path: Path) -> None:
    import json

    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    (tmp_path / "cc_inc").mkdir()
    (tmp_path / "cc_inc" / "fk_cfg.h").write_text("#define FK_CFG 1\n")
    entry = {
        "directory": str(tmp_path),
        "file": "drv.c",
        "arguments": ["cc", "-Icc_inc", "-DFK_FROM_CC=1", "-c", "drv.c"],
    }
    (tmp_path / "compile_commands.json").write_text(json.dumps([entry]))
    cfg = tp.project(
        tmp_path,
        [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}],
        build={"compile_commands": "compile_commands.json"},
    )
    ctx = load_context(cfg, session_dir=tmp_path / "s")
    code = '#include "fk_cfg.h"\n#if !FK_FROM_CC\n#error no define\n#endif\nint fk = FK_CFG;\n'
    out = call(ctx, ToolName.COMPILE_CHECK, files=[{"path": "drv.c", "content": code}], toolchains=["host"])
    item = out["items"][0]
    assert item["success"] is True, item["diagnostics"]
    assert f"-I{tmp_path / 'cc_inc'}" in item["provenance"]["command_line"]


# --- static_analyze -----------------------------------------------------------------------------
def test_rule_checks_find_malloc_and_free_not_comments(ctx: Any) -> None:
    out = call(ctx, ToolName.STATIC_ANALYZE, files=[src("uses_malloc.c")], analyzers=[])
    rules = [(f["rule_id"], f["line"]) for f in out["items"] if f["analyzer"].endswith("-rules")]
    assert ("forbid_dynamic_alloc", 8) in rules and ("forbid_dynamic_alloc", 13) in rules
    assert len([r for r in rules if r[0] == "forbid_dynamic_alloc"]) == 2  # the comment on line 13 is not a call


def test_recursion_and_function_length(ctx: Any) -> None:
    code = "int fk_r(int n);\nint fk_r(int n)\n{\n    return n ? fk_r(n - 1) : 0;\n}\n"
    long_fn = "void fk_long(void);\nvoid fk_long(void)\n{\n" + "    ;\n" * 45 + "}\n"
    out = call(
        ctx,
        ToolName.STATIC_ANALYZE,
        files=[{"path": "r.c", "content": code}, {"path": "l.c", "content": long_fn}],
        analyzers=[],
    )
    ids = {(f["rule_id"], f["file"]) for f in out["items"]}
    assert ("forbid_recursion", "r.c") in ids and ("max_function_lines", "l.c") in ids
    assert ("forbid_recursion", "l.c") not in ids


@pytest.mark.skipif(not HAVE_CPPCHECK, reason="needs cppcheck")
def test_cppcheck_with_misra_warns_about_missing_rule_texts(ctx: Any) -> None:
    out = call(ctx, ToolName.STATIC_ANALYZE, files=[src("uses_malloc.c")], analyzers=["cppcheck"])
    assert any(w["code"] == "CAPABILITY_MISSING" and "rule texts" in w["message"] for w in out["warnings"])
    assert any(f["analyzer"] == "cppcheck" and f["rule_id"].startswith("misra-c2012-") for f in out["items"])
    cpp = next(f for f in out["items"] if f["analyzer"] == "cppcheck")
    assert cpp["provenance"]["tool"] == "cppcheck" and "--addon=misra" in cpp["provenance"]["command_line"]


@pytest.mark.skipif(not HAVE_CPPCHECK, reason="needs cppcheck")
def test_inline_suppression_is_reported_and_marked(ctx: Any) -> None:
    out = call(ctx, ToolName.STATIC_ANALYZE, files=[src("suppression.c")], analyzers=["cppcheck"], profile="full")
    marker = [f for f in out["items"] if f["rule_id"] == "suppression" and f["line"] == 17]
    assert marker and "unassignedVariable" in marker[0]["message"]
    assert "justification" in marker[0]["message"]  # require_justification: true and no reason given
    std = call(ctx, ToolName.STATIC_ANALYZE, files=[src("suppression.c")], analyzers=["cppcheck"])
    assert all(not f["suppressed"] for f in std["items"])


@pytest.mark.skipif(not HAVE_TIDY, reason="needs clang-tidy")
def test_clang_tidy_nolint_is_a_finding(ctx: Any) -> None:
    out = call(ctx, ToolName.STATIC_ANALYZE, files=[src("suppression.c")], analyzers=["clang_tidy"], profile="full")
    nolint = [f for f in out["items"] if f["analyzer"] == "clang_tidy" and f["rule_id"] == "suppression"]
    assert nolint and nolint[0]["line"] == 18 and nolint[0]["suppressed"] is True


def test_missing_analyzer_is_a_warning_rule_checks_still_run(tmp_path: Path) -> None:
    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    cfg = tp.project(tmp_path, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}])
    ctx = load_context(cfg, which=lambda exe: None, run=lambda cmd, t: "", session_dir=tmp_path / "s")
    out = call(ctx, ToolName.STATIC_ANALYZE, files=[src("uses_malloc.c")])
    assert out["status"] == "partial"
    assert {w["code"] for w in out["warnings"]} == {"ANALYZER_MISSING"}
    assert any(f["rule_id"] == "forbid_dynamic_alloc" for f in out["items"])
