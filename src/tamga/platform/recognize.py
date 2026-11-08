"""Recognize the files of a package folder by parser scores (content first, never extension only).

Layer: application. Every file under the package folder (recursively; ``platform.yaml``,
a root ``README``, ``.index/``, ``skills/`` and hidden files excluded) is scored by every register source parser
and every document parser of the registries. The highest positive score decides the source kind
(and, for C headers, the sub-format). A score below :data:`CERTAIN_SCORE` is a guess that init
asks about (or records as an assumption). A file no parser accepts but that is C implementation code
(function bodies) is vendor reference code (``c_source``). Other files are reported as unrecognized.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tamga.constants import PLATFORM_INDEX_DIRNAME, PLATFORM_MANIFEST_FILENAME
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.registry import best_parser
from tamga.platform.registries import Registries
from tamga.sources.c_source import recognize_c_source

C_SOURCE_PARSER_ID = "c_source"

CERTAIN_SCORE = 0.8
_PACKAGE_NOTES = frozenset({Path("README.md"), Path("README.txt"), Path("README")})
"""Human notes at the package root (e.g. where to get a vendor file); never sources."""
_SKIPPED_DIRS = frozenset({PLATFORM_INDEX_DIRNAME, "skills", "__pycache__"})


@dataclass(frozen=True)
class Recognition:
    """How one file was recognized."""

    path: Path
    """Path relative to the package root."""
    kind: SourceKind
    sub_format: SourceSubFormat | None
    parser_id: str
    score: float

    @property
    def certain(self) -> bool:
        """True when the score is high enough not to ask."""
        return self.score >= CERTAIN_SCORE


def package_files(root: Path) -> list[Path]:
    """Candidate source files of a package folder, relative to it, sorted."""
    out: list[Path] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or any(p.startswith(".") or p in _SKIPPED_DIRS for p in rel.parts[:-1]):
            continue
        if rel.name.startswith(".") or rel == Path(PLATFORM_MANIFEST_FILENAME) or rel in _PACKAGE_NOTES:
            continue
        out.append(rel)
    return out


def recognize(root: Path, registries: Registries) -> tuple[list[Recognition], list[Path]]:
    """Recognized files and unrecognized files of ``root``."""
    found: list[Recognition] = []
    unknown: list[Path] = []
    for rel in package_files(root):
        path = root / rel
        reg = best_parser(registries.register_parsers.all(), path)
        doc = best_parser(registries.document_parsers.all(), path)
        if reg is None and doc is None:
            code_score = recognize_c_source(path)
            if code_score > 0:
                found.append(Recognition(rel, SourceKind.C_SOURCE, None, C_SOURCE_PARSER_ID, code_score))
            else:
                unknown.append(rel)
            continue
        if doc is not None and (reg is None or doc[1] >= reg[1]):
            found.append(Recognition(rel, SourceKind.PDF_OTHER, None, doc[0].parser_id, doc[1]))
            continue
        assert reg is not None
        parser, score = reg
        kind = sorted(parser.source_kinds)[0]
        sub = getattr(parser, "sub_format", None)
        found.append(Recognition(rel, kind, sub if isinstance(sub, SourceSubFormat) else None, parser.parser_id, score))
    return found, unknown
