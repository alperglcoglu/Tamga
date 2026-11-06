"""Command-line interface (Typer) implementing the CLI contract table.

Layer: application entry point (depends on core and tools). ``check-config`` is fully
implemented in Phase 1; the other commands are registered skeletons that print a
not-implemented message and exit with the matching code from
:class:`~tamga.core.exit_codes.ExitCode`. All exits go through that enum.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, NoReturn

import typer

from tamga.constants import CLI_NAME, CONFIG_FILENAME, PRODUCT_NAME, SLOGAN
from tamga.core.config_loader import ConfigReport, Severity, check_config
from tamga.core.enums import SourceKind
from tamga.core.exit_codes import ExitCode

app = typer.Typer(
    name=CLI_NAME,
    help=f"{PRODUCT_NAME} — {SLOGAN}",
    no_args_is_help=True,
    add_completion=False,
)
platform_app = typer.Typer(help="Build, check and index platform packages.", no_args_is_help=True)
app.add_typer(platform_app, name="platform")


def _exit(code: ExitCode) -> NoReturn:
    raise typer.Exit(code=int(code))


def _not_implemented(command: str, phase: int, code: ExitCode) -> NoReturn:
    typer.echo(f"{CLI_NAME} {command}: not implemented yet (planned for phase {phase}).", err=True)
    _exit(code)


def _print_report(report: ConfigReport) -> None:
    for issue in report.issues:
        typer.echo(issue.render(), err=issue.severity is Severity.ERROR)
    if report.config is None:
        return
    for pkg in report.packages:
        typer.echo(
            f"package {pkg.manifest.package.id} {pkg.manifest.package.version}: device {pkg.device_id}"
            + (f", board {pkg.board_id}" if pkg.board_id else "")
        )
    for tool in report.tools:
        state = "ok" if tool.ok and tool.resolved else ("missing" if tool.resolved is None else "mismatch")
        typer.echo(f"tool {tool.name}: {state} ({tool.resolved or tool.executable}, version {tool.version or '?'})")
    if report.fts5 is not None:
        typer.echo(
            f"sqlite {report.fts5.sqlite_version}: fts5={'yes' if report.fts5.fts5 else 'no'}, "
            f"trigram={'yes' if report.fts5.trigram else 'no'}"
        )


@app.command("check-config")
def check_config_cmd(
    config: Annotated[Path, typer.Argument(help=f"Project config, usually {CONFIG_FILENAME}.")],
) -> None:
    """Validate a project config, its platform packages and the external tools it needs."""
    report = check_config(config)
    _print_report(report)
    code = report.exit_code
    typer.echo("config OK" if code is ExitCode.OK else f"config check failed (exit {int(code)})")
    _exit(code)


@platform_app.command("init")
def platform_init(
    folder: Annotated[Path, typer.Argument(help="Folder with the device documents.")],
    non_interactive: Annotated[bool, typer.Option("--non-interactive", help="Never ask questions.")] = False,
) -> None:
    """Build a platform package and its platform.yaml from a folder of documents."""
    _not_implemented("platform init", 2, ExitCode.REQUIRED_INFO_UNRECOGNIZED)


@platform_app.command("check")
def platform_check(
    folder: Annotated[Path, typer.Argument(help="Platform package folder.")],
) -> None:
    """Check a platform package for conformance."""
    _not_implemented("platform check", 2, ExitCode.CONFORMANCE_FAILED)


@platform_app.command("reindex")
def platform_reindex(
    folder: Annotated[Path, typer.Argument(help="Platform package folder.")],
) -> None:
    """Rebuild the package's document index."""
    _not_implemented("platform reindex", 2, ExitCode.INDEXING_FAILED)


@platform_app.command("list")
def platform_list(
    config: Annotated[Path | None, typer.Option("--config", help="Project config to read packages from.")] = None,
) -> None:
    """List the platform packages referenced by a project config."""
    path = config if config is not None else Path(CONFIG_FILENAME)
    if not path.is_file():
        typer.echo(f"no config found at {path}; nothing to list")
        _exit(ExitCode.OK)
    report = check_config(path)
    if not report.packages:
        typer.echo("no loadable packages")
    for pkg in report.packages:
        m = pkg.manifest
        typer.echo(
            f"{m.package.id}\t{m.package.version}\t{', '.join(d.id for d in m.devices)}\t{pkg.manifest_path.parent}"
        )
    _exit(ExitCode.OK)


@app.command("search")
def search_cmd(
    query: Annotated[str, typer.Argument(help="Search query (identifier or text).")],
    package: Annotated[str | None, typer.Option("--package")] = None,
    doc_type: Annotated[SourceKind | None, typer.Option("--doc-type")] = None,
    doc_id: Annotated[str | None, typer.Option("--doc-id")] = None,
    revision: Annotated[str | None, typer.Option("--revision")] = None,
    section: Annotated[str | None, typer.Option("--section")] = None,
    source: Annotated[str | None, typer.Option("--source")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search the indexed package documents."""
    _not_implemented("search", 2, ExitCode.SEARCH_UNAVAILABLE)


@app.command("serve")
def serve_cmd(
    config: Annotated[Path, typer.Option("--config", help="Project config.")],
) -> None:
    """Run the MCP server (stdio) for the given project config."""
    report = check_config(config)
    if report.exit_code is not ExitCode.OK:
        _print_report(report)
        _exit(report.exit_code)
    _not_implemented("serve", 3, ExitCode.INVALID_INPUT)
