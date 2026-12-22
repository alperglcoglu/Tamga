"""Package conformance (``platform check``) and the coverage report.

Layer: application. :func:`check_package` never raises for package problems; every finding is a
:class:`CheckIssue` with an error code. Errors (exit 5) are:

* ``PACKAGE_INVALID``: ``platform.yaml`` missing or invalid; a source whose hash differs from the
  recorded one; a source no parser understands or that fails to parse; a register of an unknown
  device or whose provenance does not point at its own source; a missing or stale document index;
  a search hit without a page locator.
* ``PACKAGE_INCOMPATIBLE``: ``core_api_version`` excludes this Core.
* ``SOURCE_NOT_FOUND``: a source kept in the repo (``in_repo: true``) is missing.
* ``SOURCE_CONFLICT``: two sources disagree on a register attribute.

Warnings: content a multi-device document restricts to another device than the package's
(``DEVICE_SPECIFIC``, e.g. ``AIN6 (X1 only)`` in an ``X1/X2`` data sheet for an ``X2`` package),
external sources (``in_repo: false``) that are absent, unrecognized files in the
package folder, documents without printed page numbers, empty ``bus_protocol`` facts and
registers whose width no source states.

Coverage: every register of a structural source is ``exact``; an identifier that only a document
defines (register table caption, ``Name: X`` line, section title) is ``cited_only``; a declared
block without any register is ``none``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tamga.core.device import AccessModel, DeviceDefinition
from tamga.core.errors import ErrorCode, WarningCode
from tamga.core.platform_package import CoverageEntry, CoverageLevel, CoverageReport
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, Provenance, format_provenance
from tamga.core.search import SearchFilters
from tamga.platform import store
from tamga.platform.build import (
    Package,
    PackageError,
    RegisterBuild,
    build_register_database,
    effective_width,
    load_package,
    open_provider,
    select_register_parser,
    width_status,
)
from tamga.platform.datasheet_registers import read_datasheet_registers, reset_conflict
from tamga.platform.device_notes import coverage_notes, package_devices
from tamga.platform.recognize import recognize
from tamga.platform.registries import Registries, default_registries
from tamga.search.fts5 import Fts5SearchProvider
from tamga.sources.documents.text import Vocabulary

NO_BLOCK_IN_SOURCE = "the structural source assigns this register to no block"
DOCUMENT_ONLY = "defined only in a document; no structural source names it, so its block is unknown"


@dataclass(frozen=True)
class CheckIssue:
    """One conformance finding."""

    severity: str
    code: ErrorCode | WarningCode
    message: str
    location: str = ""

    def render(self) -> str:
        """Single-line form."""
        loc = f" [{self.location}]" if self.location else ""
        return f"{self.severity}: {self.code.value}{loc}: {self.message}"


@dataclass
class CheckReport:
    """Everything ``platform check`` found."""

    root: Path
    package: Package | None = None
    issues: list[CheckIssue] = field(default_factory=list)
    coverage: CoverageReport | None = None
    coverage_details: dict[str, Any] = field(default_factory=dict)
    build: RegisterBuild | None = None

    def error(self, code: ErrorCode, message: str, location: str = "") -> None:
        """Record an error."""
        self.issues.append(CheckIssue("error", code, message, location))

    def warn(self, code: ErrorCode, message: str, location: str = "") -> None:
        """Record a warning."""
        self.issues.append(CheckIssue("warning", code, message, location))

    @property
    def errors(self) -> list[CheckIssue]:
        """Issues with severity error."""
        return [i for i in self.issues if i.severity == "error"]

    def codes(self) -> set[ErrorCode]:
        """Error codes of all errors."""
        return {i.code for i in self.errors if isinstance(i.code, ErrorCode)}


def _roots(p: Provenance) -> list[DocumentProvenance]:
    if isinstance(p, DocumentProvenance):
        return [p]
    if isinstance(p, DerivedProvenance):
        return [d for b in p.based_on for d in _roots(b)]
    return []


def missing_bus_facts(device: DeviceDefinition) -> list[str]:
    """``bus_protocol`` facts of an SPI/I2C device that no source provided."""
    access = device.access_model.value
    if access is AccessModel.MEMORY_MAPPED:
        return []
    bp = device.bus_protocol
    missing: list[str] = []
    if bp is None or not bp.phases:
        missing.append("phases")
    if bp is None or not bp.command_codes:
        missing.append("command_codes")
    if access is AccessModel.SPI:
        if bp is None or bp.spi_mode is None:
            missing.append("spi_mode")
        if bp is None or bp.max_clock_hz is None:
            missing.append("max_clock_hz")
    if access is AccessModel.I2C and (bp is None or bp.i2c_address is None):
        missing.append("i2c_address")
    return missing


def compute_coverage(
    pkg: Package, build: RegisterBuild, provider: Fts5SearchProvider | None
) -> tuple[CoverageReport, dict[str, Any]]:
    """Coverage entries plus details for ``.index/coverage.json``."""
    entries: list[CoverageEntry] = []
    db = build.database
    missing_width: list[str] = []
    register_blocks: set[str] = set()
    for key in sorted(db.register_keys(), key=lambda k: (k.device_id, k.block or "", k.name)):
        entries.append(
            CoverageEntry(
                device_id=key.device_id,
                block=key.block,
                unassigned_reason=None if key.block else NO_BLOCK_IN_SOURCE,
                register_name=key.name,
                level=CoverageLevel.EXACT,
            )
        )
        register_blocks.add(key.block or "")
        defs = db.registers(package_id=key.package_id, device_id=key.device_id, block=key.block)
        if all(effective_width(pkg, d) is None for d in defs if d.name == key.name):
            missing_width.append(f"{key.block}.{key.name}" if key.block else key.name)
    for device in pkg.manifest.devices:
        for block in device.blocks:
            if block.name not in register_blocks:
                entries.append(CoverageEntry(device_id=device.id, block=block.name, level=CoverageLevel.NONE))
    cited: list[dict[str, str]] = []
    if provider is not None:
        vocab = Vocabulary.build(db.identifier_vocabulary(pkg.id).names, pkg.manifest.package.identifier_rules())
        for ident, prov in provider.defined_identifiers():
            if vocab.knows(ident):
                continue
            entries.append(
                CoverageEntry(
                    device_id=pkg.default_device(),
                    unassigned_reason=DOCUMENT_ONLY,
                    register_name=ident,
                    level=CoverageLevel.CITED_ONLY,
                )
            )
            cited.append({"identifier": ident, "citation": format_provenance(prov)})
    report = CoverageReport(entries=entries)
    blocks: dict[str, dict[str, int]] = {}
    for e in entries:
        row = blocks.setdefault(e.block or "(no block)", {level.value: 0 for level in CoverageLevel})
        row[e.level.value] += 1
    details = {
        "summary": report.summary().model_dump(),
        "blocks": blocks,
        "cited_only": cited,
        "registers_without_width": missing_width,
        "entries": [e.model_dump(mode="json") for e in entries],
        "device_specific": coverage_notes(pkg, provider.visible_chunks(SearchFilters(package_id=pkg.id)))
        if provider is not None
        else [],
    }
    details.update(_datasheet_tables(pkg, build, provider))
    return report, details


def _datasheet_tables(pkg: Package, build: RegisterBuild, provider: Fts5SearchProvider | None) -> dict[str, Any]:
    """Data sheet register tables: how many access columns were read, and reset values that disagree."""
    if provider is None:
        return {"datasheet_tables": None, "reset_conflicts": []}
    facts = read_datasheet_registers(provider.visible_chunks(SearchFilters(package_id=pkg.id)))
    regs = {
        r.name: r for d in pkg.manifest.devices for r in build.database.registers(package_id=pkg.id, device_id=d.id)
    }
    conflicts = []
    for name, reg in sorted(regs.items()):
        c = reset_conflict(reg, facts.get(name))
        if c is not None:
            conflicts.append(
                {"register": name, "values": [f"{v.value} {format_provenance(v.provenance)}" for v in c.values]}
            )
    unreadable = sorted(n for n, f in facts.items() if not f.complete)
    return {
        "datasheet_tables": {
            "registers": len(facts),
            "access_read": len(facts) - len(unreadable),
            "access_unreadable": unreadable,
            "read_only": sorted(n for n, f in facts.items() if f.read_only),
            "structural_registers_without_table": sorted(n for n in regs if n not in facts),
        },
        "reset_conflicts": conflicts,
    }


def _check_sources(report: CheckReport, pkg: Package, registries: Registries) -> None:
    for src in pkg.manifest.sources:
        rel = src.path.as_posix()
        path = pkg.root / src.path
        if not path.is_file():
            if src.in_repo:
                report.error(ErrorCode.SOURCE_NOT_FOUND, f"source file not found: {rel}", rel)
            else:
                report.warn(ErrorCode.SOURCE_NOT_FOUND, f"external source not present locally: {rel}", rel)
            continue
        digest = store.sha256_of(path)
        if digest != src.sha256:
            report.error(
                ErrorCode.PACKAGE_INVALID,
                f"sha256 of {rel} is {digest[:12]}…, platform.yaml records {src.sha256[:12]}…; run platform reindex",
                rel,
            )
        if src.kind.is_structural and select_register_parser(registries, src, path) is None:
            report.error(ErrorCode.PACKAGE_INVALID, f"no register parser understands {rel} ({src.kind.value})", rel)


def _check_registers(report: CheckReport, pkg: Package, build: RegisterBuild) -> None:
    for problem in build.problems:
        if problem.code is ErrorCode.SOURCE_NOT_FOUND:
            continue  # already reported by the source check
        report.error(problem.code, problem.message, problem.path)
    known_devices = {d.id for d in pkg.manifest.devices}
    source_files = {s.path.as_posix() for s in pkg.manifest.sources}
    for key in build.database.register_keys():
        for reg in build.database.registers(package_id=key.package_id, device_id=key.device_id, block=key.block):
            if reg.name != key.name:
                continue
            if reg.device_id not in known_devices:
                report.error(ErrorCode.PACKAGE_INVALID, f"register {reg.name} names unknown device {reg.device_id!r}")
            roots = _roots(reg.provenance)
            if not roots or any(r.file not in source_files for r in roots):
                report.error(ErrorCode.PACKAGE_INVALID, f"register {reg.name} has no provenance in a package source")
    for conflict in build.database.conflicts():
        values = "; ".join(f"{v.value} {format_provenance(v.provenance)}" for v in conflict.values)
        name = f"{conflict.key.block}.{conflict.key.name}" if conflict.key.block else conflict.key.name
        report.error(ErrorCode.SOURCE_CONFLICT, f"{name} {conflict.attribute}: {values}", name)


def _check_index(report: CheckReport, pkg: Package, build: RegisterBuild) -> Fts5SearchProvider | None:
    pdfs = [s for s in pkg.manifest.sources if s.kind.is_pdf and (pkg.root / s.path).is_file()]
    if not pdfs:
        return None
    state: dict[str, str] = store.read_json(pkg.root, store.STATE, {})
    stale = [s.path.as_posix() for s in pdfs if state.get(s.path.as_posix()) != store.sha256_of(pkg.root / s.path)]
    db = store.index_dir(pkg.root) / store.SEARCH_DB
    if not db.is_file() or stale:
        report.error(
            ErrorCode.PACKAGE_INVALID,
            f"document index missing or stale for {stale or 'all documents'}; run platform reindex",
            store.SEARCH_DB,
        )
        return None
    provider = open_provider(pkg, create=False)
    health = provider.health()
    if not health.available:
        report.error(ErrorCode.SEARCH_UNAVAILABLE, health.reason or "search provider unavailable", store.SEARCH_DB)
        return None
    for w in health.warnings:
        report.warn(ErrorCode.CAPABILITY_MISSING, w)
    sample = next(iter(n for n, _ in provider.defined_identifiers()), None) or next(
        iter(provider.known_identifiers(SearchFilters())), None
    )
    if sample is None:
        report.warn(ErrorCode.PACKAGE_INVALID, "indexed documents contain no identifiers to sample-search")
        return provider
    hits = provider.search(sample, SearchFilters(package_id=pkg.id), 5)
    if not hits:
        report.error(ErrorCode.PACKAGE_INVALID, f"sample search for {sample!r} returned nothing")
    for h in hits:
        if h.provenance.pdf_pages is None:
            report.error(ErrorCode.PACKAGE_INVALID, f"search hit {h.chunk_id} has no page locator")
    pages: dict[str, Any] = store.read_json(pkg.root, store.PAGES, {})
    for rel, info in sorted(pages.items()):
        if info.get("method") == "none":
            report.warn(ErrorCode.PACKAGE_INVALID, "no printed page numbers; only PDF pages are cited", rel)
        elif info.get("unmapped_pdf_pages"):
            report.warn(
                ErrorCode.PACKAGE_INVALID, f"PDF pages without printed number: {info['unmapped_pdf_pages']}", rel
            )
    return provider


def check_package(root: Path, registries: Registries | None = None) -> CheckReport:
    """Run every conformance check on the package at ``root``."""
    report = CheckReport(root=root)
    try:
        pkg = load_package(root)
    except PackageError as exc:
        report.error(exc.error.code, exc.error.message)
        return report
    report.package = pkg
    registries = registries or default_registries()
    _check_sources(report, pkg, registries)
    build = build_register_database(pkg, registries)
    report.build = build
    _check_registers(report, pkg, build)
    provider = _check_index(report, pkg, build)
    _, unknown = recognize(root, registries)
    for unknown_path in unknown:
        report.warn(ErrorCode.PACKAGE_INVALID, "file not recognized as a source; ignored", unknown_path.as_posix())
    listed = {s.path.as_posix() for s in pkg.manifest.sources}
    for device in pkg.manifest.devices:
        missing = missing_bus_facts(device)
        if missing:
            report.warn(
                ErrorCode.PACKAGE_INVALID, f"bus_protocol facts not in any source: {', '.join(missing)}", device.id
            )
    coverage, details = compute_coverage(pkg, build, provider)
    details["unrecognized_files"] = [u.as_posix() for u in unknown if u.as_posix() not in listed]
    for rel, items in build.unrecognized.items():
        if items:
            report.warn(ErrorCode.PACKAGE_INVALID, f"{len(items)} construct(s) not recognized (see coverage.json)", rel)
    details["unrecognized_content"] = {
        rel: [
            {"lines": u.lines.model_dump() if u.lines else None, "reason": u.reason, "excerpt": u.excerpt}
            for u in items
        ]
        for rel, items in build.unrecognized.items()
    }
    invalid = sorted(
        {
            w
            for d in pkg.manifest.devices
            for r in build.database.registers(package_id=pkg.id, device_id=d.id)
            if (w := width_status(pkg, r)[1]) is not None
        }
    )
    for w in invalid:
        report.warn(ErrorCode.SOURCE_NOT_FOUND, w)
    if details["registers_without_width"]:
        report.warn(
            ErrorCode.PACKAGE_INVALID,
            f"{len(details['registers_without_width'])} register(s) without a sourced width (see coverage.json)",
        )
    tables = details.get("datasheet_tables")
    if tables and tables["access_unreadable"]:
        report.warn(
            ErrorCode.PACKAGE_INVALID,
            f"access column not read for {len(tables['access_unreadable'])} of {tables['registers']} data sheet "
            f"register table(s): {', '.join(tables['access_unreadable'])} (see coverage.json)",
        )
    for c in details.get("reset_conflicts", []):
        report.warn(ErrorCode.SOURCE_CONFLICT, f"{c['register']} reset value: {'; '.join(c['values'])}", c["register"])
    other_device = [n for n in details["device_specific"] if not n["applies_to_package"]]
    for n in other_device:
        regs = f" (defines {', '.join(n['defines'])})" if n["defines"] else ""
        report.issues.append(
            CheckIssue(
                "warning",
                WarningCode.DEVICE_SPECIFIC,
                f"content for {n['device']} only, not {', '.join(package_devices(pkg))}{regs}: "
                f"…{str(n['excerpt'])[-160:]}",
                str(n["citation"]).strip("[]"),
            )
        )
    report.coverage = coverage
    report.coverage_details = details
    if provider is not None:
        provider.close()
    return report
