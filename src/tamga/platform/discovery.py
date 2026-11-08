"""Discover platform packages in folders; invalid packages are logged and skipped, never fatal.

Layer: application. A package is any child folder (or the folder itself) holding a
``platform.yaml``. Each one is loaded with :func:`~tamga.platform.build.load_package`; a package
that fails validation or the ``core_api_version`` check is returned with its error and logged as a
structured ``error`` event, so ``platform list`` and ``search`` keep working with the others.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tamga.constants import PLATFORM_MANIFEST_FILENAME
from tamga.core.errors import ToolError
from tamga.core.structured_log import LogEvent, log_event
from tamga.platform.build import Package, PackageError, load_package


@dataclass(frozen=True)
class Discovered:
    """A package folder and either its loaded package or the reason it was skipped."""

    root: Path
    package: Package | None
    error: ToolError | None


def candidate_roots(dirs: Iterable[Path]) -> list[Path]:
    """Folders holding a ``platform.yaml`` (the folder itself or its direct children)."""
    roots: list[Path] = []
    for d in dirs:
        if (d / PLATFORM_MANIFEST_FILENAME).is_file():
            roots.append(d)
            continue
        if d.is_dir():
            roots += [c for c in sorted(d.iterdir()) if (c / PLATFORM_MANIFEST_FILENAME).is_file()]
    return list(dict.fromkeys(roots))


def discover(dirs: Iterable[Path]) -> list[Discovered]:
    """Load every package under ``dirs``; failures are logged and returned, not raised."""
    out: list[Discovered] = []
    for root in candidate_roots(dirs):
        try:
            out.append(Discovered(root, load_package(root), None))
        except PackageError as exc:
            log_event(
                LogEvent.ERROR,
                "package skipped",
                level=logging.WARNING,
                package=str(root),
                code=exc.error.code.value,
                detail=exc.error.message,
            )
            out.append(Discovered(root, None, exc.error))
    return out
