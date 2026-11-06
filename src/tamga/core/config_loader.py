"""Load and validate a project config, its platform packages and external tools.

Layer: core (the only complete implementation of Phase 1). Steps:

1. Parse YAML and validate it against :class:`~tamga.core.config.ProjectConfig`.
2. Resolve relative paths against the config file's directory and check they exist.
3. Load each referenced platform package's ``platform.yaml``, check the selected
   device/board exist and that its ``core_api_version`` range accepts this Core.
4. Check external tools (toolchains, enabled analyzers): presence and version range.
5. Probe SQLite FTS5 by creating and querying a real in-memory FTS5 table (and separately
   the trigram tokenizer) instead of trusting the SQLite version number.

Every problem becomes a :class:`ConfigIssue`; :attr:`ConfigReport.exit_code` maps them to
the CLI exit codes. External effects (PATH lookup, subprocess, FTS5 probe) are injectable
for tests.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from packaging.version import InvalidVersion
from pydantic import ValidationError

from tamga.constants import CORE_API_VERSION, PLATFORM_MANIFEST_FILENAME
from tamga.core.config import ProjectConfig, SearchProviderKind, VersionPolicy
from tamga.core.errors import DEFAULT_HINTS, ErrorCode
from tamga.core.exit_codes import ExitCode
from tamga.core.platform_package import PlatformManifest, version_in_range
from tamga.core.structured_log import LogEvent, log_event

_VERSION_RE = re.compile(r"(\d+\.\d+(?:\.\d+)?)")
_TOOL_CODES = frozenset(
    {
        ErrorCode.TOOLCHAIN_MISSING,
        ErrorCode.TOOLCHAIN_VERSION_MISMATCH,
        ErrorCode.ANALYZER_MISSING,
        ErrorCode.CAPABILITY_MISSING,
    }
)


class Severity(StrEnum):
    """Severity of a config issue."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class ConfigIssue:
    """One problem found while checking the config."""

    severity: Severity
    code: ErrorCode
    message: str
    location: str = ""
    hint: str = ""

    def render(self) -> str:
        """Single-line human-readable form."""
        loc = f" [{self.location}]" if self.location else ""
        hint = self.hint or DEFAULT_HINTS[self.code]
        return f"{self.severity.value}: {self.code.value}{loc}: {self.message} (hint: {hint})"


@dataclass(frozen=True)
class Fts5Probe:
    """Result of probing SQLite FTS5 support."""

    fts5: bool
    trigram: bool
    sqlite_version: str
    error: str | None = None


@dataclass(frozen=True)
class ToolCheck:
    """Result of checking one external tool."""

    name: str
    executable: str
    resolved: str | None
    version: str | None
    required: bool
    ok: bool


@dataclass(frozen=True)
class LoadedPackage:
    """A platform package referenced by the config and successfully loaded."""

    manifest_path: Path
    manifest: PlatformManifest
    device_id: str
    board_id: str | None


@dataclass
class ConfigReport:
    """Everything ``check-config`` found."""

    config_path: Path
    config: ProjectConfig | None = None
    packages: list[LoadedPackage] = field(default_factory=list)
    tools: list[ToolCheck] = field(default_factory=list)
    fts5: Fts5Probe | None = None
    issues: list[ConfigIssue] = field(default_factory=list)

    def error(self, code: ErrorCode, message: str, location: str = "", hint: str = "") -> None:
        """Record an error."""
        self.issues.append(ConfigIssue(Severity.ERROR, code, message, location, hint))

    def warn(self, code: ErrorCode, message: str, location: str = "", hint: str = "") -> None:
        """Record a warning."""
        self.issues.append(ConfigIssue(Severity.WARNING, code, message, location, hint))

    @property
    def errors(self) -> list[ConfigIssue]:
        """Issues with severity error."""
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def exit_code(self) -> ExitCode:
        """Config errors → INVALID_INPUT; else missing tools → EXTERNAL_TOOL_MISSING; else OK."""
        errs = self.errors
        if any(e.code not in _TOOL_CODES for e in errs):
            return ExitCode.INVALID_INPUT
        if errs:
            return ExitCode.EXTERNAL_TOOL_MISSING
        return ExitCode.OK


WhichFn = Callable[[str], str | None]
RunFn = Callable[[Sequence[str], float], str]
ProbeFn = Callable[[], Fts5Probe]


def probe_fts5() -> Fts5Probe:
    """Create and query real in-memory FTS5 tables (default and trigram tokenizer)."""
    version = sqlite3.sqlite_version
    try:
        con = sqlite3.connect(":memory:")
    except sqlite3.Error as exc:
        return Fts5Probe(False, False, version, f"sqlite unavailable: {exc}")
    try:
        try:
            con.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
            con.execute("INSERT INTO probe(body) VALUES ('alpha beta gamma')")
            rows = con.execute("SELECT rowid FROM probe WHERE probe MATCH 'beta'").fetchall()
            fts5 = len(rows) == 1
        except sqlite3.Error as exc:
            return Fts5Probe(False, False, version, f"fts5 unavailable: {exc}")
        try:
            con.execute("CREATE VIRTUAL TABLE probe_tri USING fts5(body, tokenize='trigram')")
            con.execute("INSERT INTO probe_tri(body) VALUES ('ABCD_EFGH')")
            rows = con.execute("SELECT rowid FROM probe_tri WHERE probe_tri MATCH 'CD_EF'").fetchall()
            trigram = len(rows) == 1
        except sqlite3.Error:
            trigram = False
        return Fts5Probe(fts5, trigram, version)
    finally:
        con.close()


def _default_run(cmd: Sequence[str], timeout: float) -> str:
    proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
    return proc.stdout + proc.stderr


def _resolve(base: Path, p: Path) -> Path:
    return p if p.is_absolute() else (base / p)


def _format_loc(loc: tuple[Any, ...]) -> str:
    return ".".join(str(x) for x in loc)


def _validation_issues(report: ConfigReport, exc: ValidationError, code: ErrorCode, prefix: str = "") -> None:
    for err in exc.errors():
        loc = _format_loc(tuple(err["loc"]))
        report.error(code, err["msg"], f"{prefix}{loc}" if prefix else loc)


def load_manifest(path: Path) -> PlatformManifest:
    """Load and validate a ``platform.yaml`` (raises ``ValueError``/``ValidationError``)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return PlatformManifest.model_validate(data)


def _find_package_by_id(search_dirs: list[Path], package_id: str) -> Path | None:
    for d in search_dirs:
        if not d.is_dir():
            continue
        for child in sorted(d.iterdir()):
            manifest = child / PLATFORM_MANIFEST_FILENAME
            if not manifest.is_file():
                continue
            try:
                data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            except yaml.YAMLError:
                continue
            pkg = data.get("package") if isinstance(data, dict) else None
            if isinstance(pkg, dict) and pkg.get("id") == package_id:
                return manifest
    return None


def _check_paths(report: ConfigReport, cfg: ProjectConfig, base: Path) -> None:
    b = cfg.build
    if b.compile_commands is not None and not _resolve(base, b.compile_commands).is_file():
        report.error(
            ErrorCode.CONFIG_INVALID,
            f"file not found: {b.compile_commands}",
            "build.compile_commands",
        )
    for i, d in enumerate(b.include_dirs):
        if not _resolve(base, d).is_dir():
            report.error(ErrorCode.CONFIG_INVALID, f"directory not found: {d}", f"build.include_dirs.{i}")
    baseline = cfg.analysis.suppression.baseline_file
    if baseline is not None and not _resolve(base, baseline).is_file():
        report.error(
            ErrorCode.CONFIG_INVALID,
            f"file not found: {baseline}",
            "analysis.suppression.baseline_file",
        )


def _check_packages(report: ConfigReport, cfg: ProjectConfig, base: Path) -> None:
    search_dirs = [_resolve(base, p) for p in cfg.package_paths]
    for i, ref in enumerate(cfg.packages):
        loc = f"packages.{i}"
        if ref.path is not None:
            root = _resolve(base, ref.path)
            manifest_path = root / PLATFORM_MANIFEST_FILENAME
            if not root.is_dir():
                report.error(
                    ErrorCode.PACKAGE_NOT_FOUND,
                    f"package directory not found: {ref.path}",
                    f"{loc}.path",
                )
                continue
            if not manifest_path.is_file():
                report.error(
                    ErrorCode.PACKAGE_INVALID,
                    f"{PLATFORM_MANIFEST_FILENAME} missing in {ref.path}",
                    f"{loc}.path",
                )
                continue
        else:
            found = _find_package_by_id(search_dirs, ref.id or "")
            if found is None:
                report.error(
                    ErrorCode.PACKAGE_NOT_FOUND,
                    f"no package with id {ref.id!r} in {[str(p) for p in cfg.package_paths]}",
                    f"{loc}.id",
                )
                continue
            manifest_path = found
        try:
            manifest = load_manifest(manifest_path)
        except ValidationError as exc:
            _validation_issues(report, exc, ErrorCode.PACKAGE_INVALID, f"{manifest_path}:")
            continue
        except (ValueError, yaml.YAMLError, OSError) as exc:
            report.error(ErrorCode.PACKAGE_INVALID, str(exc), str(manifest_path))
            continue
        if not manifest.is_compatible_with(CORE_API_VERSION):
            report.error(
                ErrorCode.PACKAGE_INCOMPATIBLE,
                f"package {manifest.package.id!r} requires core_api_version "
                f"{manifest.package.core_api_version!r}, this Core is {CORE_API_VERSION}",
                loc,
            )
            continue
        if manifest.device(ref.device) is None:
            report.error(
                ErrorCode.DEVICE_NOT_FOUND,
                f"device {ref.device!r} not in package {manifest.package.id!r} "
                f"(available: {[d.id for d in manifest.devices]})",
                f"{loc}.device",
            )
            continue
        if ref.board is not None:
            board = manifest.board(ref.board)
            if board is None:
                report.error(
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"board {ref.board!r} not in package",
                    f"{loc}.board",
                )
                continue
            if board.device_id != ref.device:
                report.error(
                    ErrorCode.CONFIG_INVALID,
                    f"board {ref.board!r} is for device {board.device_id!r}, not {ref.device!r}",
                    f"{loc}.board",
                )
                continue
        report.packages.append(LoadedPackage(manifest_path, manifest, ref.device, ref.board))
    ids = [p.manifest.package.id for p in report.packages]
    if len(ids) != len(set(ids)):
        report.error(ErrorCode.CONFIG_INVALID, "the same package is referenced twice", "packages")


def _tool_version(run: RunFn, exe: str, timeout: float) -> str | None:
    try:
        out = run([exe, "--version"], timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _VERSION_RE.search(out)
    return m.group(1) if m else None


def _check_tool(
    report: ConfigReport,
    *,
    name: str,
    exe: str,
    required: bool,
    version_range: str | None,
    version_blocks: bool,
    missing_code: ErrorCode,
    location: str,
    which: WhichFn,
    run: RunFn,
    timeout: float,
) -> None:
    resolved = which(exe)
    record = report.error if required else report.warn
    if resolved is None:
        record(missing_code, f"{name}: executable {exe!r} not found", location)
        report.tools.append(ToolCheck(name, exe, None, None, required, False))
        return
    version = _tool_version(run, resolved, timeout)
    ok = True
    record_version = report.error if required and version_blocks else report.warn
    if version_range is not None:
        if version is None:
            ok = False
            record_version(
                ErrorCode.TOOLCHAIN_VERSION_MISMATCH,
                f"{name}: could not determine version",
                location,
            )
        else:
            try:
                in_range = version_in_range(version, version_range)
            except (ValueError, InvalidVersion):
                in_range = False
            if not in_range:
                ok = False
                record_version(
                    ErrorCode.TOOLCHAIN_VERSION_MISMATCH,
                    f"{name}: version {version} not in {version_range!r}",
                    location,
                )
    report.tools.append(ToolCheck(name, exe, resolved, version, required, ok))


def _check_tools(report: ConfigReport, cfg: ProjectConfig, base: Path, which: WhichFn, run: RunFn) -> None:
    timeout = cfg.limits.subprocess_timeout_s

    def _exe(path: Path | None, default: str) -> str:
        return str(_resolve(base, path)) if path is not None else default

    for i, tc in enumerate(cfg.toolchains):
        _check_tool(
            report,
            name=f"toolchain {tc.id}",
            exe=_exe(tc.path, tc.executable()),
            required=tc.required,
            version_range=tc.version,
            version_blocks=tc.version_policy is VersionPolicy.BLOCK,
            missing_code=ErrorCode.TOOLCHAIN_MISSING,
            location=f"toolchains.{i}",
            which=which,
            run=run,
            timeout=timeout,
        )
    for i, an in enumerate(cfg.analysis.analyzers):
        if not an.enabled:
            continue
        _check_tool(
            report,
            name=f"analyzer {an.kind.value}",
            exe=_exe(an.path, an.executable()),
            required=an.required,
            version_range=None,
            version_blocks=False,
            missing_code=ErrorCode.ANALYZER_MISSING,
            location=f"analysis.analyzers.{i}",
            which=which,
            run=run,
            timeout=timeout,
        )


def _check_search(report: ConfigReport, cfg: ProjectConfig, probe: ProbeFn) -> None:
    if SearchProviderKind.FTS5 not in cfg.search.providers:
        return
    result = probe()
    report.fts5 = result
    if not result.fts5:
        report.error(
            ErrorCode.CAPABILITY_MISSING,
            f"SQLite {result.sqlite_version} has no usable FTS5: {result.error or 'probe failed'}",
            "search.providers",
        )
    elif not result.trigram:
        report.warn(
            ErrorCode.CAPABILITY_MISSING,
            f"SQLite {result.sqlite_version} FTS5 has no trigram tokenizer; partial identifier search degrades",
            "search.providers",
        )


def check_config(
    config_path: Path,
    *,
    which: WhichFn | None = None,
    run: RunFn | None = None,
    fts5_probe: ProbeFn | None = None,
) -> ConfigReport:
    """Load ``config_path`` and run every check; never raises for user errors."""
    which = which or shutil.which
    run = run or _default_run
    fts5_probe = fts5_probe or probe_fts5
    report = ConfigReport(config_path=config_path)
    if not config_path.is_file():
        report.error(ErrorCode.CONFIG_INVALID, f"config file not found: {config_path}")
        return report
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        report.error(ErrorCode.CONFIG_INVALID, f"cannot read YAML: {exc}")
        return report
    if not isinstance(data, dict):
        report.error(ErrorCode.CONFIG_INVALID, "config must be a YAML mapping")
        return report
    try:
        cfg = ProjectConfig.model_validate(data)
    except ValidationError as exc:
        _validation_issues(report, exc, ErrorCode.CONFIG_INVALID)
        return report
    report.config = cfg
    base = config_path.resolve().parent
    _check_paths(report, cfg, base)
    _check_packages(report, cfg, base)
    _check_tools(report, cfg, base, which, run)
    _check_search(report, cfg, fts5_probe)
    log_event(
        LogEvent.CONFIG_CHECK,
        "config checked",
        config=str(config_path),
        errors=len(report.errors),
        exit_code=int(report.exit_code),
    )
    return report
