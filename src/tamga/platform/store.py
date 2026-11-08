"""Layout and JSON files of a package's generated ``.index/`` folder.

Layer: application. ``.index/`` is derived data (never edited by hand, not committed):

| File | Content |
|---|---|
| ``search.sqlite`` | document search index (FTS5 provider) |
| ``state.json`` | sha256 of every indexed document as of the last (re)index |
| ``pages.json`` | page mapping method, unmapped pages and parser warnings per document |
| ``aliases.json`` | source-defined identifier aliases (e.g. SVD dim expansion) for search |
| ``coverage.json`` | full coverage report (per block/register level, cited-only names, gaps) |
| ``init_report.json`` | what ``platform init`` recognized, asked, assumed and could not recognize |
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from tamga.constants import PLATFORM_INDEX_DIRNAME

SEARCH_DB = "search.sqlite"
STATE = "state.json"
PAGES = "pages.json"
ALIASES = "aliases.json"
COVERAGE = "coverage.json"
INIT_REPORT = "init_report.json"


def index_dir(package_root: Path) -> Path:
    """``<package>/.index``."""
    return package_root / PLATFORM_INDEX_DIRNAME


def sha256_of(path: Path) -> str:
    """Hex sha256 of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_json(package_root: Path, name: str, default: Any) -> Any:
    """Load ``.index/<name>`` or return ``default``."""
    path = index_dir(package_root) / name
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(package_root: Path, name: str, data: Any) -> Path:
    """Write ``.index/<name>`` (pretty, sorted keys)."""
    d = index_dir(package_root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
