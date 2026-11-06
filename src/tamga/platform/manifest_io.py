"""Write ``platform.yaml`` from a validated manifest, with an explanatory comment header.

Layer: application. The manifest is dumped in JSON mode (paths, enums and datetimes become plain
YAML scalars) and keeps empty optional facts out of the file; reading it back yields the same
manifest (tests check the round trip). Source paths are always written with ``/`` so a package
written on Windows works everywhere. The comment header lists the assumptions ``platform init``
made, so a reader of ``platform.yaml`` sees which values were guessed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tamga.constants import PLATFORM_MANIFEST_FILENAME
from tamga.core.platform_package import PlatformManifest


def existing_comments(root: Path) -> list[str]:
    """Leading ``#`` comment lines of an existing ``platform.yaml`` (without the ``#``)."""
    path = root / PLATFORM_MANIFEST_FILENAME
    if not path.is_file():
        return []
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("#"):
            break
        out.append(line[1:].strip())
    return out


def portable_paths(data: dict[str, Any]) -> dict[str, Any]:
    """Source paths with ``/`` separators, whatever the OS that writes the file.

    ``SourceEntry.path`` is a ``Path``; dumped on Windows it would become ``docs\\x.pdf``, which
    other systems read as one file name. Packages are shared through git, so the file is portable.
    """
    for src in data.get("sources", []):
        if isinstance(src.get("path"), str):
            src["path"] = src["path"].replace("\\", "/")
    return data


def write_manifest(root: Path, manifest: PlatformManifest, comments: list[str]) -> Path:
    """Write ``root/platform.yaml``; ``comments`` become the leading comment block."""
    data = portable_paths(manifest.model_dump(mode="json", exclude_none=True))
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)
    header = "".join(f"# {c}\n" if c else "#\n" for c in comments)
    path = root / PLATFORM_MANIFEST_FILENAME
    path.write_text(header + body, encoding="utf-8")
    PlatformManifest.model_validate(yaml.safe_load(body))
    return path
