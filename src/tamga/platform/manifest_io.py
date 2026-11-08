"""Write ``platform.yaml`` from a validated manifest, with an explanatory comment header.

Layer: application. The manifest is dumped in JSON mode (paths, enums and datetimes become plain
YAML scalars) and keeps empty optional facts out of the file; reading it back yields the same
manifest (tests check the round trip). Small mappings of scalars (line and page ranges, decision references)
are written on one line to keep large packages readable. Source paths are written with ``/`` on every OS
(``SourceEntry`` serializes them that way), so a package written on Windows works everywhere.
The comment header lists the assumptions ``platform init`` made, so a reader of
``platform.yaml`` sees which values were guessed.
"""

from __future__ import annotations

from pathlib import Path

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


class _FlowLeaves(dict[str, object]):
    """A small mapping of scalars (e.g. ``{start: 78, end: 79}``) written on one line."""


class _Dumper(yaml.SafeDumper):
    """Safe dumper that writes :class:`_FlowLeaves` in flow style."""


_Dumper.add_representer(
    _FlowLeaves, lambda d, data: d.represent_mapping("tag:yaml.org,2002:map", data, flow_style=True)
)


def _compact(node: object) -> object:
    """Mark mappings of at most three scalar values for one-line output (content unchanged)."""
    if isinstance(node, dict):
        items = {k: _compact(v) for k, v in node.items()}
        scalars = all(isinstance(v, str | int | float | bool) for v in items.values())
        short = all(not isinstance(v, str) or len(v) <= 40 for v in items.values())
        if 0 < len(items) <= 3 and scalars and short:
            return _FlowLeaves(items)
        return items
    if isinstance(node, list):
        return [_compact(v) for v in node]
    return node


def write_manifest(root: Path, manifest: PlatformManifest, comments: list[str]) -> Path:
    """Write ``root/platform.yaml``; ``comments`` become the leading comment block."""
    data = manifest.model_dump(mode="json", exclude_none=True)
    body = yaml.dump(_compact(data), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120)
    header = "".join(f"# {c}\n" if c else "#\n" for c in comments)
    path = root / PLATFORM_MANIFEST_FILENAME
    path.write_text(header + body, encoding="utf-8")
    PlatformManifest.model_validate(yaml.safe_load(body))
    return path
