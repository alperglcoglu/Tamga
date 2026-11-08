"""Command-line interface (Typer) implementing the CLI contract table.

Layer: application entry point (depends on core, tools and the platform workflows).
``check-config`` (phase 1), ``platform init/check/reindex/list`` plus ``search`` (phase 2) and ``serve``
(phase 3, MCP stdio server) are implemented. ``_not_implemented`` stays for commands of later phases.
All exits go through the enum.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, NoReturn

import typer
import yaml
from pydantic import ValidationError

from tamga.constants import CLI_NAME, CONFIG_FILENAME, DEFAULT_PACKAGE_SEARCH_DIR, PRODUCT_NAME, SLOGAN
from tamga.core.config import ProjectConfig
from tamga.core.config_loader import ConfigReport, Severity, check_config
from tamga.core.device import AccessModel, DeviceKind
from tamga.core.enums import ResultStatus, SourceKind
from tamga.core.errors import WarningCode
from tamga.core.exit_codes import ExitCode
from tamga.core.provenance import format_provenance
from tamga.core.search import SearchFilters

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


def _not_implemented(command: str, phase: int) -> NoReturn:
    typer.echo(f"{CLI_NAME} {command}: not implemented yet (planned for phase {phase}).", err=True)
    _exit(ExitCode.NOT_IMPLEMENTED)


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
    for health in report.search:
        state = "available" if health.available else f"unavailable ({health.reason})"
        degraded = f", {len(health.warnings)} warning(s)" if health.warnings else ""
        typer.echo(f"search provider {health.provider_id}: {state}{degraded}")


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
    device: Annotated[str | None, typer.Option("--device", help="Device id (user-asserted).")] = None,
    device_name: Annotated[str | None, typer.Option("--device-name", help="Device name.")] = None,
    kind: Annotated[DeviceKind | None, typer.Option("--kind", help="Device kind (user-asserted).")] = None,
    access_model: Annotated[
        AccessModel | None, typer.Option("--access-model", help="Register access model (user-asserted).")
    ] = None,
) -> None:
    """Build a platform package and its platform.yaml from a folder of documents."""
    from tamga.platform.init import InitOptions, run_init
    from tamga.platform.prompter import CallbackPrompter, NonInteractivePrompter, Prompter

    prompter: Prompter
    if non_interactive:
        prompter = NonInteractivePrompter()
    else:
        prompter = CallbackPrompter(
            prompt=lambda text, default: str(typer.prompt(text, default=default, show_default=bool(default))),
            echo=typer.echo,
        )
    opts = InitOptions(folder, non_interactive, device, device_name, kind, access_model)
    outcome = run_init(opts, prompter)
    r = outcome.report
    for rec in r.recognized:
        extra = f" {rec['doc_id']} Rev. {rec['revision']}" if rec.get("doc_id") else ""
        typer.echo(
            f"source {rec['path']}: {rec['kind']}{'/' + rec['sub_format'] if rec['sub_format'] else ''}"
            f"{extra} ({rec['recognition']}{', score ' + str(rec['score']) if rec['score'] is not None else ''})"
        )
    for path in r.unrecognized:
        typer.echo(f"warning: unrecognized file {path} (ignored)")
    for a in r.assumptions:
        typer.echo(f"assumption: {a}")
    for p in r.proposals:
        typer.echo(f"proposal: {p}")
    for w in r.warnings:
        typer.echo(f"warning: {w}")
    for e in r.errors:
        typer.echo(f"error: {e}", err=True)
    if r.missing_required:
        typer.echo(
            "error: required information not recognized from the documents: " + ", ".join(r.missing_required),
            err=True,
        )
    if outcome.manifest is not None:
        cov = outcome.manifest.coverage
        typer.echo(f"coverage: exact={cov.exact} cited_only={cov.cited_only} none={cov.none}")
        typer.echo(f"wrote {folder / 'platform.yaml'}")
    _exit(outcome.exit_code)


@platform_app.command("check")
def platform_check(
    folder: Annotated[Path, typer.Argument(help="Platform package folder.")],
) -> None:
    """Check a platform package for conformance and print its coverage table."""
    from tamga.platform import store
    from tamga.platform.check import check_package

    report = check_package(folder)
    for issue in report.issues:
        typer.echo(issue.render(), err=issue.severity == "error")
    if report.coverage is not None:
        typer.echo("coverage by block (exact / cited_only / none):")
        for block, row in sorted(report.coverage_details.get("blocks", {}).items()):
            typer.echo(f"  {block:<24} {row['exact']:>5} {row['cited_only']:>5} {row['none']:>5}")
        for item in report.coverage_details.get("cited_only", []):
            typer.echo(f"  cited only: {item['identifier']} {item['citation']}")
        if report.package is not None:
            store.write_json(folder, store.COVERAGE, report.coverage_details)
    if report.errors:
        typer.echo(f"conformance failed ({len(report.errors)} error(s))")
        _exit(ExitCode.CONFORMANCE_FAILED)
    typer.echo("conformance OK")
    _exit(ExitCode.OK)


@platform_app.command("reindex")
def platform_reindex(
    folder: Annotated[Path, typer.Argument(help="Platform package folder.")],
    force: Annotated[bool, typer.Option("--force", help="Re-parse documents whose hash did not change.")] = False,
) -> None:
    """Rebuild the package's document index (changed documents only unless --force)."""
    from tamga.platform.reindex import run_reindex

    outcome = run_reindex(folder, force=force)
    for w in outcome.warnings:
        typer.echo(f"warning: {w}")
    for e in outcome.errors:
        typer.echo(f"error: {e}", err=True)
    if outcome.report is not None:
        rep = outcome.report
        typer.echo(
            f"indexed {len(rep.indexed)} document(s) ({rep.chunks} chunks), unchanged {len(rep.unchanged)}, "
            f"removed {len(rep.removed_hashes)} stale version(s)"
        )
    _exit(outcome.exit_code)


def _package_dirs(config: Path | None, dirs: list[Path] | None) -> list[Path]:
    """Folders to look for packages in: explicit dirs and/or a config's packages, else ./platforms.

    The config in the working directory is read only when no folder and no config are given.
    """
    out = list(dirs or [])
    path = config if config is not None else (None if out else Path(CONFIG_FILENAME))
    if path is not None and path.is_file():
        try:
            cfg = ProjectConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (ValidationError, yaml.YAMLError, OSError) as exc:
            typer.echo(f"warning: cannot read {path}: {str(exc).splitlines()[0]}", err=True)
        else:
            base = path.resolve().parent
            out += [p if p.is_absolute() else base / p for p in cfg.package_paths]
            out += [ref.path if ref.path.is_absolute() else base / ref.path for ref in cfg.packages if ref.path]
    if not out:
        out.append(Path(DEFAULT_PACKAGE_SEARCH_DIR))
    return out


@platform_app.command("list")
def platform_list(
    config: Annotated[Path | None, typer.Option("--config", help="Project config to read packages from.")] = None,
    platforms_dir: Annotated[
        list[Path] | None, typer.Option("--platforms-dir", help="Folder holding packages (repeatable).")
    ] = None,
) -> None:
    """List platform packages; invalid ones are reported with their error code and skipped."""
    from tamga.platform.discovery import discover

    found = discover(_package_dirs(config, platforms_dir))
    if not found:
        typer.echo("no platform packages found")
    for d in found:
        if d.package is None:
            assert d.error is not None
            typer.echo(f"skipped {d.root}: {d.error.code.value}: {d.error.message}")
            continue
        m = d.package.manifest
        typer.echo(f"{m.package.id}\t{m.package.version}\t{', '.join(x.id for x in m.devices)}\t{d.root}")
    _exit(ExitCode.OK)


@app.command("search")
def search_cmd(
    query: Annotated[str, typer.Argument(help="Search query (identifier or text).")],
    package: Annotated[str | None, typer.Option("--package")] = None,
    device: Annotated[str | None, typer.Option("--device")] = None,
    doc_type: Annotated[SourceKind | None, typer.Option("--doc-type")] = None,
    doc_id: Annotated[str | None, typer.Option("--doc-id")] = None,
    revision: Annotated[str | None, typer.Option("--revision")] = None,
    section: Annotated[str | None, typer.Option("--section")] = None,
    source: Annotated[str | None, typer.Option("--source")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 10,
    config: Annotated[Path | None, typer.Option("--config", help="Project config naming the packages.")] = None,
    platforms_dir: Annotated[list[Path] | None, typer.Option("--platforms-dir", help="Package folder(s).")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search the indexed package documents; every hit is cited with pages, section and table."""
    from tamga.platform.discovery import discover
    from tamga.platform.search_service import search_packages

    found = discover(_package_dirs(config, platforms_dir))
    for d in found:
        if d.error is not None:
            typer.echo(f"warning: skipped package {d.root}: {d.error.code.value}: {d.error.message}", err=True)
    packages = [d.package for d in found if d.package is not None]
    filters = SearchFilters(
        package_id=package,
        device_id=device,
        doc_kind=doc_type,
        doc_id=doc_id,
        revision=revision,
        section=section,
        source_file=source,
    )
    outcome = search_packages(packages, query, filters, limit)
    env = outcome.envelope
    if as_json:
        payload = {
            "envelope": env.model_dump(mode="json"),
            "excerpts": {k: v[:600] for k, v in outcome.excerpts.items()},
            "closest_candidates": [{"name": c.name, "reason": c.reason} for c in outcome.closest],
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if env.error is not None:
            typer.echo(f"error: {env.error.code.value}: {env.error.message} (hint: {env.error.hint})", err=True)
        for w in env.warnings:
            if w.code is not WarningCode.DEVICE_SPECIFIC:  # shown under the result it belongs to
                typer.echo(f"warning: {w.code.value}: {w.message}")
        for item in env.items:
            kind = f"/{item.match_kind.value}" if item.match_kind else ""
            note = "  [definition first: heuristic]" if item.ranking_notes else ""
            typer.echo(f"{item.rank}. [{item.match_tier.value}{kind}] {format_provenance(item.provenance)}{note}")
            excerpt = " ".join(outcome.excerpts.get(item.chunk_id, "").split())[:200]
            if excerpt:
                typer.echo(f"   {excerpt}")
            for n in item.device_notes:
                level = "note" if n.applies_to_package else "warning"
                typer.echo(
                    f"   {level}: DEVICE_SPECIFIC: {n.device} only"
                    f"{'' if n.applies_to_package else ' — not this package device'}: …{n.excerpt[-160:]}"
                )
        if env.status is not ResultStatus.ERROR and not env.items:
            typer.echo("no results")
            if outcome.closest:
                typer.echo(
                    "closest candidates (not results): " + ", ".join(f"{c.name} ({c.reason})" for c in outcome.closest)
                )
    _exit(ExitCode.SEARCH_UNAVAILABLE if env.status is ResultStatus.ERROR else ExitCode.OK)


@app.command("serve")
def serve_cmd(
    config: Annotated[Path, typer.Option("--config", help="Project config.")],
) -> None:
    """Run the MCP server (stdio) for the given project config.

    Exits 2 only when the config cannot be read or validated. Missing toolchains, analyzers or packages
    are reported on stderr (stdout is the MCP channel) and through platform_info; the server starts and
    the affected tools return their own errors.
    """
    from tamga.core.structured_log import configure_json_logging
    from tamga.tools.context import ConfigUnusableError, load_context
    from tamga.tools.server import build_server

    try:
        ctx = load_context(config)
    except ConfigUnusableError as exc:
        for issue in exc.report.issues:
            typer.echo(issue.render(), err=True)
        typer.echo("config unusable; server not started", err=True)
        _exit(ExitCode.INVALID_INPUT)
    configure_json_logging().propagate = False  # one JSON line per event on stderr; stdout stays MCP-only
    for problem in ctx.problems:
        typer.echo(f"startup: {problem.render()}", err=True)
    typer.echo(
        f"{PRODUCT_NAME} MCP server (stdio): {len(ctx.packages)} package(s), session records in {ctx.session_dir}",
        err=True,
    )
    build_server(ctx).run("stdio")
    _exit(ExitCode.OK)
