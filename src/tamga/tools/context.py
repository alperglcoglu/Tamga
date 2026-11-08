"""Server-side state shared by the tools: config, loaded packages, register databases, startup problems.

Layer: tools. :func:`load_context` runs the same checks as ``check-config`` but never refuses to start
because of a missing toolchain, analyzer or package: each problem becomes a :class:`StartupProblem`
naming the tools it affects. ``platform_info`` reports them (the agent cannot see stderr) and the
affected tools return a meaningful error (``TOOLCHAIN_MISSING``, ``PACKAGE_NOT_FOUND`` …). Only a config
that cannot be read or validated stops the server (``serve`` exits 2).

Register databases are built lazily per package and cached for the session.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from tamga.constants import SESSION_DIR_ENV, SESSION_DIRNAME
from tamga.core.config import ProjectConfig
from tamga.core.config_loader import ConfigReport, RunFn, SearchProvidersFn, Severity, ToolCheck, WhichFn, check_config
from tamga.core.enums import Profile
from tamga.core.errors import ErrorCode
from tamga.core.search import SearchFilters
from tamga.core.tool_names import ToolName
from tamga.platform.build import (
    Package,
    PackageError,
    RegisterBuild,
    build_register_database,
    load_package,
    open_provider,
)
from tamga.platform.datasheet_registers import DatasheetRegister, read_datasheet_registers
from tamga.platform.registries import Registries, default_registries

_PACKAGE_TOOLS = (
    ToolName.PLATFORM_INFO,
    ToolName.REGISTER_LOOKUP,
    ToolName.REGISTER_GENERATE_HEADER,
    ToolName.DOC_SEARCH,
)
AFFECTED_TOOLS: dict[ErrorCode, tuple[ToolName, ...]] = {
    ErrorCode.TOOLCHAIN_MISSING: (ToolName.COMPILE_CHECK,),
    ErrorCode.TOOLCHAIN_VERSION_MISMATCH: (ToolName.COMPILE_CHECK,),
    ErrorCode.ANALYZER_MISSING: (ToolName.STATIC_ANALYZE,),
    ErrorCode.CAPABILITY_MISSING: (ToolName.DOC_SEARCH,),
    ErrorCode.PACKAGE_NOT_FOUND: _PACKAGE_TOOLS,
    ErrorCode.PACKAGE_INVALID: _PACKAGE_TOOLS,
    ErrorCode.PACKAGE_INCOMPATIBLE: _PACKAGE_TOOLS,
    ErrorCode.DEVICE_NOT_FOUND: _PACKAGE_TOOLS,
    ErrorCode.CONFIG_INVALID: (ToolName.COMPILE_CHECK, ToolName.STATIC_ANALYZE),
}
"""Which tools a startup problem of each kind makes (partly) unusable."""


class ConfigUnusableError(Exception):
    """The config cannot be read or validated; the server cannot start."""

    def __init__(self, report: ConfigReport) -> None:
        super().__init__("; ".join(i.render() for i in report.errors) or "config unusable")
        self.report = report


@dataclass(frozen=True)
class StartupProblem:
    """A problem found at server start (also written to stderr)."""

    severity: Severity
    code: ErrorCode
    location: str
    message: str
    affected_tools: tuple[ToolName, ...]

    def render(self) -> str:
        """One line for stderr / the platform_info warning."""
        tools = ", ".join(t.value for t in self.affected_tools) or "none"
        loc = f" [{self.location}]" if self.location else ""
        return f"{self.severity.value}: {self.code.value}{loc}: {self.message} (affects: {tools})"


@dataclass(frozen=True)
class LoadedDevice:
    """A package of the project with the device the project selected."""

    package: Package
    device_id: str


@dataclass
class ToolContext:
    """Everything a tool needs; one per server process."""

    config_path: Path
    config: ProjectConfig
    report: ConfigReport
    packages: list[LoadedDevice]
    problems: list[StartupProblem]
    session_dir: Path
    registries: Registries = field(default_factory=default_registries)
    which: WhichFn | None = None
    _builds: dict[str, RegisterBuild] = field(default_factory=dict)
    _sheets: dict[str, dict[str, DatasheetRegister]] = field(default_factory=dict)

    @property
    def base(self) -> Path:
        """Folder relative config paths are resolved against."""
        return self.config_path.resolve().parent

    def resolve(self, p: Path) -> Path:
        """Absolute path of a config path."""
        return p if p.is_absolute() else self.base / p

    def profile(self, requested: Profile | None) -> Profile:
        """Requested profile or the project default."""
        return requested or self.config.profile

    def build(self, pkg: Package) -> RegisterBuild:
        """Register database of ``pkg`` (built once per session)."""
        if pkg.id not in self._builds:
            self._builds[pkg.id] = build_register_database(pkg, self.registries)
        return self._builds[pkg.id]

    def datasheet_registers(self, pkg: Package) -> dict[str, DatasheetRegister]:
        """Register facts cited from the package's data sheet tables (read once per session; {} without index)."""
        if pkg.id not in self._sheets:
            facts: dict[str, DatasheetRegister] = {}
            if any(s.kind.is_pdf for s in pkg.manifest.sources):
                try:
                    provider = open_provider(pkg, create=False)
                except RuntimeError:
                    provider = None
                if provider is not None:
                    try:
                        if provider.health().available:
                            facts = read_datasheet_registers(provider.visible_chunks(SearchFilters(package_id=pkg.id)))
                    finally:
                        provider.close()
            self._sheets[pkg.id] = facts
        return self._sheets[pkg.id]

    def find(self, package: str | None, device: str | None) -> list[LoadedDevice]:
        """Loaded packages matching the optional package id and device id."""
        return [
            d
            for d in self.packages
            if (package is None or d.package.id == package) and (device is None or d.device_id == device)
        ]

    def tool_check(self, name: str) -> ToolCheck | None:
        """``check-config`` result of a toolchain/analyzer by display name (e.g. 'toolchain host')."""
        return next((t for t in self.report.tools if t.name == name), None)

    def problems_for(self, tool: ToolName) -> list[StartupProblem]:
        """Startup problems that affect ``tool``."""
        return [p for p in self.problems if tool in p.affected_tools]


def load_context(
    config_path: Path,
    *,
    which: WhichFn | None = None,
    run: RunFn | None = None,
    search_providers: SearchProvidersFn | None = None,
    session_dir: Path | None = None,
    registries: Registries | None = None,
) -> ToolContext:
    """Load the config and packages; raise :class:`ConfigUnusableError` only when the config itself is unusable."""
    report = check_config(config_path, which=which, run=run, search_providers=search_providers)
    if report.config is None:
        raise ConfigUnusableError(report)
    problems = [
        StartupProblem(i.severity, i.code, i.location, i.message, AFFECTED_TOOLS.get(i.code, ())) for i in report.issues
    ]
    packages: list[LoadedDevice] = []
    for lp in report.packages:
        try:
            packages.append(LoadedDevice(load_package(lp.manifest_path.parent), lp.device_id))
        except PackageError as exc:
            problems.append(
                StartupProblem(Severity.ERROR, exc.error.code, str(lp.manifest_path), exc.error.message, _PACKAGE_TOOLS)
            )
    if session_dir is None:
        env = os.environ.get(SESSION_DIR_ENV)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        root = Path(env) if env else config_path.resolve().parent / SESSION_DIRNAME
        session_dir = root / f"{stamp}-{uuid.uuid4().hex[:8]}"
    return ToolContext(
        config_path=config_path,
        config=report.config,
        report=report,
        packages=packages,
        problems=problems,
        session_dir=session_dir,
        registries=registries or default_registries(),
        which=which,
    )


ContextFactory = Callable[[], ToolContext]
