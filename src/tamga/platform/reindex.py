"""``platform reindex``: refresh a package's document index after its sources changed.

Layer: application. Documents whose sha256 differs from the last indexed one are re-parsed; the
chunks of the old file version are removed with ``delete_by_source_hash`` and the new chunks are
upserted (idempotent). Changed hashes are written back to ``platform.yaml`` (keeping its comment
header), and the coverage report is refreshed. Exit code 6 (``INDEXING_FAILED``) when the package
cannot be loaded, the search engine is unavailable or a document cannot be parsed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from tamga.core.errors import ErrorCode
from tamga.core.exit_codes import ExitCode
from tamga.core.platform_package import CoverageSummary
from tamga.platform import store
from tamga.platform.build import (
    IndexReport,
    PackageError,
    build_register_database,
    index_documents,
    load_package,
    open_provider,
)
from tamga.platform.check import compute_coverage
from tamga.platform.manifest_io import existing_comments, write_manifest
from tamga.platform.registries import Registries, default_registries


@dataclass
class ReindexOutcome:
    """Exit code, index report and messages."""

    exit_code: ExitCode
    report: IndexReport | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def run_reindex(root: Path, registries: Registries | None = None, *, force: bool = False) -> ReindexOutcome:
    """Re-index ``root`` (see module docstring)."""
    try:
        pkg = load_package(root)
    except PackageError as exc:
        return ReindexOutcome(ExitCode.INDEXING_FAILED, errors=[f"{exc.error.code.value}: {exc.error.message}"])
    registries = registries or default_registries()
    build = build_register_database(pkg, registries)
    out = ReindexOutcome(ExitCode.OK)
    out.warnings += [f"{p.code.value} [{p.path}]: {p.message}" for p in build.problems]
    provider = open_provider(pkg, create=True)
    health = provider.health()
    if not health.available:
        return ReindexOutcome(
            ExitCode.INDEXING_FAILED, errors=[f"{ErrorCode.SEARCH_UNAVAILABLE.value}: {health.reason}"]
        )
    try:
        report = index_documents(pkg, registries, provider, build, force=force)
        coverage, details = compute_coverage(pkg, build, provider)
    finally:
        provider.close()
    out.report = report
    for p in report.problems:
        external = any(s.path.as_posix() == p.path and not s.in_repo for s in pkg.manifest.sources)
        line = f"{p.code.value} [{p.path}]: {p.message}"
        if p.code is ErrorCode.SOURCE_NOT_FOUND and external:
            out.warnings.append(line)
        else:
            out.errors.append(line)
    changed = dict(report.hash_changes)
    for s in pkg.manifest.sources:
        path = root / s.path
        if s.kind.is_structural and path.is_file():
            digest = store.sha256_of(path)
            if digest != s.sha256:
                changed[s.path.as_posix()] = (s.sha256, digest)
    sources = [
        s.model_copy(update={"sha256": changed[s.path.as_posix()][1]}) if s.path.as_posix() in changed else s
        for s in pkg.manifest.sources
    ]
    summary = CoverageSummary.model_validate(coverage.summary().model_dump())
    if changed or summary != pkg.manifest.coverage:
        manifest = pkg.manifest.model_copy(update={"sources": sources, "coverage": summary})
        write_manifest(root, manifest, existing_comments(root))
    store.write_json(root, store.COVERAGE, details)
    if out.errors:
        out.exit_code = ExitCode.INDEXING_FAILED
    return out
