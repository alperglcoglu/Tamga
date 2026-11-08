"""CLI contract tests: nested command names, exit codes through the ExitCode enum."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tamga.cli import app
from tamga.constants import CONFIG_FILENAME
from tamga.core import config_loader
from tamga.core.exit_codes import ExitCode
from tamga.core.search import ProviderHealth
from tests.factories import project_config, search_ok, search_with, write_project

runner = CliRunner()


@pytest.fixture(autouse=True)
def _capable_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_loader, "discover_search_providers", search_ok)


def _host_toolchain() -> list[dict[str, str]]:
    # The Python interpreter stands in for a compiler: it exists and answers --version.
    return [{"id": "host", "kind": "gcc", "role": "host", "path": sys.executable}]


def test_exit_code_values_match_contract() -> None:
    assert {c.name: int(c) for c in ExitCode} == {
        "OK": 0,
        "INVALID_INPUT": 2,
        "EXTERNAL_TOOL_MISSING": 3,
        "REQUIRED_INFO_UNRECOGNIZED": 4,
        "CONFORMANCE_FAILED": 5,
        "INDEXING_FAILED": 6,
        "SEARCH_UNAVAILABLE": 7,
        "NOT_IMPLEMENTED": 9,
    }


def test_check_config_ok(tmp_path: Path) -> None:
    cfg = write_project(tmp_path, project_config(toolchains=_host_toolchain()))
    result = runner.invoke(app, ["check-config", str(cfg)])
    assert result.exit_code == ExitCode.OK, result.output
    assert "config OK" in result.output


def test_check_config_invalid(tmp_path: Path) -> None:
    cfg = write_project(tmp_path, project_config(profile="loud", toolchains=_host_toolchain()))
    result = runner.invoke(app, ["check-config", str(cfg)])
    assert result.exit_code == ExitCode.INVALID_INPUT
    assert "CONFIG_INVALID" in result.output and "profile" in result.output


def test_check_config_missing_file(tmp_path: Path) -> None:
    result = runner.invoke(app, ["check-config", str(tmp_path / CONFIG_FILENAME)])
    assert result.exit_code == ExitCode.INVALID_INPUT
    assert "not found" in result.output


def test_check_config_missing_tool(tmp_path: Path) -> None:
    tc = [{"id": "t", "kind": "gcc", "role": "target", "path": str(tmp_path / "no-such-cc")}]
    cfg = write_project(tmp_path, project_config(toolchains=tc))
    result = runner.invoke(app, ["check-config", str(cfg)])
    assert result.exit_code == ExitCode.EXTERNAL_TOOL_MISSING
    assert "TOOLCHAIN_MISSING" in result.output


def test_check_config_without_fts5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    health = ProviderHealth(provider_id="fts5", available=False, reason="no such module: fts5")
    monkeypatch.setattr(config_loader, "discover_search_providers", search_with(health))
    cfg = write_project(tmp_path, project_config(toolchains=_host_toolchain()))
    result = runner.invoke(app, ["check-config", str(cfg)])
    assert result.exit_code == ExitCode.EXTERNAL_TOOL_MISSING
    assert "CAPABILITY_MISSING" in result.output


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["platform", "init", "somewhere"], ExitCode.INVALID_INPUT, "not a directory"),
        (["platform", "init", "somewhere", "--non-interactive"], ExitCode.INVALID_INPUT, "not a directory"),
        (["platform", "check", "somewhere"], ExitCode.CONFORMANCE_FAILED, "PACKAGE_INVALID"),
        (["platform", "reindex", "somewhere"], ExitCode.INDEXING_FAILED, "PACKAGE_INVALID"),
        (["search", "FAKE_REG"], ExitCode.SEARCH_UNAVAILABLE, "SEARCH_UNAVAILABLE"),
        (
            [
                "search",
                "FAKE_REG",
                "--package",
                "p",
                "--doc-type",
                "pdf_datasheet",
                "--doc-id",
                "d",
                "--revision",
                "Z",
                "--section",
                "1",
                "--source",
                "f.pdf",
                "--json",
            ],
            ExitCode.SEARCH_UNAVAILABLE,
            "SEARCH_UNAVAILABLE",
        ),
    ],
)
def test_phase2_commands_report_real_errors(
    args: list[str], code: ExitCode, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # no package folder and no config here
    result = runner.invoke(app, args)
    assert result.exit_code == code, result.output
    assert message in result.output


def test_contract_error_codes_are_not_used_for_unimplemented_commands() -> None:
    import ast

    import tamga.cli as cli_module

    tree = ast.parse(Path(cli_module.__file__).read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_not_implemented"]
    assert len(calls) == 0  # since phase 3 no command is a skeleton (`serve` runs the MCP server)
    helper = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_not_implemented")
    assert [a.arg for a in helper.args.args] == ["command", "phase"], "_not_implemented must not take an exit code"


def test_platform_list_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["platform", "list"])
    assert result.exit_code == ExitCode.OK


def test_platform_list_with_config(tmp_path: Path) -> None:
    cfg = write_project(tmp_path, project_config(toolchains=_host_toolchain()))
    result = runner.invoke(app, ["platform", "list", "--config", str(cfg)])
    assert result.exit_code == ExitCode.OK
    assert "fake_ic" in result.output


def _record_server_runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from mcp.server.mcpserver import MCPServer

    runs: list[str] = []
    monkeypatch.setattr(MCPServer, "run", lambda self, transport="stdio", **kw: runs.append(transport))
    return runs


def test_serve_validates_config_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = _record_server_runs(monkeypatch)
    bad = write_project(tmp_path, project_config(profile="loud"))
    assert runner.invoke(app, ["serve", "--config", str(bad)]).exit_code == ExitCode.INVALID_INPUT
    assert runs == []
    good = write_project(tmp_path, project_config(toolchains=_host_toolchain()))
    result = runner.invoke(app, ["serve", "--config", str(good)])
    assert result.exit_code == ExitCode.OK, result.output
    assert runs == ["stdio"]
    assert result.stdout == ""  # stdout is the MCP channel: nothing else is written there


def test_serve_starts_despite_missing_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = _record_server_runs(monkeypatch)
    tc = [{"id": "t", "kind": "gcc", "role": "target", "path": str(tmp_path / "no-such-cc")}]
    cfg = write_project(tmp_path, project_config(toolchains=tc))
    result = runner.invoke(app, ["serve", "--config", str(cfg)])
    assert result.exit_code == ExitCode.OK and runs == ["stdio"]
    assert "TOOLCHAIN_MISSING" in result.stderr and "compile_check" in result.stderr
    assert result.stdout == ""
    # a required toolchain that is missing is still an error for check-config
    assert runner.invoke(app, ["check-config", str(cfg)]).exit_code == ExitCode.EXTERNAL_TOOL_MISSING


@pytest.mark.parametrize("dashed", ["platform-init", "platform-check", "platform-reindex", "platform-list"])
def test_dashed_single_word_commands_do_not_exist(dashed: str) -> None:
    assert runner.invoke(app, [dashed, "x"]).exit_code != ExitCode.OK


@pytest.mark.parametrize("args", [["--help"], ["platform", "--help"], ["check-config", "--help"], ["search", "--help"]])
def test_help(args: list[str]) -> None:
    assert runner.invoke(app, args).exit_code == ExitCode.OK


def test_cli_source_uses_exit_code_enum_only() -> None:
    import ast

    import tamga.cli as cli_module

    tree = ast.parse(Path(cli_module.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "Exit":
            for kw in node.keywords:
                assert not isinstance(kw.value, ast.Constant), "typer.Exit must use ExitCode"
