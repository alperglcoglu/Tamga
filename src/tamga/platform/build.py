"""Load a platform package, build its register database and (re)index its documents.

Layer: application. Shared by ``platform init``, ``platform check``, ``platform reindex`` and
``search``:

* :func:`load_package` validates ``platform.yaml`` and the ``core_api_version`` range and raises
  :class:`PackageError` with ``PACKAGE_INVALID`` / ``PACKAGE_INCOMPATIBLE``.
* :func:`build_register_database` parses every structural source with the parser matching its
  kind and sub-format; register addresses of SPI/I2C devices are relabelled ``device_register``.
* :func:`index_documents` parses PDFs whose hash changed (or all with ``force``), deletes the
  chunks of the previous file version with ``delete_by_source_hash`` and upserts the new ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from tamga.constants import CORE_API_VERSION, PLATFORM_MANIFEST_FILENAME
from tamga.core.config_loader import load_manifest
from tamga.core.device import AccessModel, CommandCode, DeviceBlock
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.identifiers import IdentifierAlias
from tamga.core.parsers import ParseContext, PrefixCandidate, RegisterParseResult, UnrecognizedContent
from tamga.core.platform_package import PlatformManifest, SourceEntry
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, Provenance, Sourced
from tamga.core.registers import AddressKind, RegisterAddress, RegisterDefinition
from tamga.core.search import SearchProvider
from tamga.platform import store
from tamga.platform.registries import Registries
from tamga.search.fts5 import Fts5SearchProvider
from tamga.search.revisions import RevisionIndex
from tamga.sources.registers.database import MergedRegisterDatabase

_SUB_FORMAT_PARSER = {
    SourceSubFormat.ADI_BITP_BITM: "c_header.adi_bitp_bitm",
    SourceSubFormat.CMSIS: "c_header.cmsis",
}


class PackageError(Exception):
    """A package cannot be used; carries the error code and message."""

    def __init__(self, error: ToolError) -> None:
        super().__init__(f"{error.code}: {error.message}")
        self.error = error


@dataclass
class Package:
    """A loaded, valid and compatible package."""

    root: Path
    manifest: PlatformManifest

    @property
    def id(self) -> str:
        """Package id."""
        return self.manifest.package.id

    def default_device(self) -> str:
        """First device id (sources without explicit devices belong to it)."""
        return self.manifest.devices[0].id

    @cached_property
    def missing_sources(self) -> dict[str, str]:
        """Sources of ``platform.yaml`` that cannot back a fact now: path → why (absent, or another file).

        Checked when the package is loaded, so a hand-edited ``platform.yaml`` cannot revive facts of a
        source that is not there.
        """
        out: dict[str, str] = {}
        for src in self.manifest.sources:
            path = self.root / src.path
            if not path.is_file():
                out[src.path.as_posix()] = "not present"
            elif store.sha256_of(path) != src.sha256:
                out[src.path.as_posix()] = "sha256 differs from platform.yaml"
        return out

    def unsupported_by(self, p: Provenance) -> list[str]:
        """Missing sources (``path (why)``) that ``p`` relies on, decisions resolved."""
        missing = self.missing_sources
        return sorted(
            {f"{r.file} ({missing[r.file]})" for r in document_roots(self.manifest.resolve(p)) if r.file in missing}
        )


def load_package(root: Path) -> Package:
    """Load ``root/platform.yaml``; raise :class:`PackageError` when invalid or incompatible."""
    path = root / PLATFORM_MANIFEST_FILENAME
    if not path.is_file():
        raise PackageError(ToolError.of(ErrorCode.PACKAGE_INVALID, f"{PLATFORM_MANIFEST_FILENAME} missing in {root}"))
    try:
        manifest = load_manifest(path)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(x) for x in first["loc"])
        raise PackageError(
            ToolError.of(
                ErrorCode.PACKAGE_INVALID,
                f"{path}: {loc}: {first['msg']} ({exc.error_count()} error(s))",
                errors=[f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()],
            )
        ) from exc
    except (ValueError, yaml.YAMLError, OSError) as exc:
        raise PackageError(ToolError.of(ErrorCode.PACKAGE_INVALID, f"{path}: {exc}")) from exc
    if not manifest.is_compatible_with(CORE_API_VERSION):
        raise PackageError(
            ToolError.of(
                ErrorCode.PACKAGE_INCOMPATIBLE,
                f"package {manifest.package.id!r} requires core_api_version "
                f"{manifest.package.core_api_version!r}; this Core is {CORE_API_VERSION}",
            )
        )
    return Package(root=root, manifest=manifest)


@dataclass
class SourceProblem:
    """A source that could not be used."""

    path: str
    code: ErrorCode
    message: str


@dataclass
class RegisterBuild:
    """Register database of a package plus what each source contributed."""

    database: MergedRegisterDatabase
    results: dict[str, RegisterParseResult] = field(default_factory=dict)
    unrecognized: dict[str, list[UnrecognizedContent]] = field(default_factory=dict)
    problems: list[SourceProblem] = field(default_factory=list)

    def blocks(self) -> list[DeviceBlock]:
        """Blocks reported by the sources (first provenance wins, unique names)."""
        seen: dict[str, DeviceBlock] = {}
        for r in self.results.values():
            for b in r.blocks:
                seen.setdefault(b.name, b)
        return list(seen.values())

    def command_codes(self) -> list[CommandCode]:
        """Bus command codes reported by the sources."""
        out: dict[str, CommandCode] = {}
        for r in self.results.values():
            for c in r.command_codes:
                out.setdefault(c.name, c)
        return list(out.values())

    def aliases(self) -> list[IdentifierAlias]:
        """Source-defined aliases."""
        return [a for r in self.results.values() for a in r.aliases]

    def prefix_candidates(self) -> list[PrefixCandidate]:
        """Naming prefixes proposed by the sources (first provenance per prefix); never applied by itself."""
        out: dict[str, PrefixCandidate] = {}
        for r in self.results.values():
            for p in r.prefix_candidates:
                out.setdefault(p.prefix, p)
        return [out[k] for k in sorted(out)]


def source_device(pkg: Package, src: SourceEntry) -> str:
    """Device a source belongs to."""
    return src.devices[0] if src.devices else pkg.default_device()


def select_register_parser(registries: Registries, src: SourceEntry, path: Path) -> Any:
    """Parser for a structural source: by sub-format, else the best scoring parser of its kind."""
    if src.sub_format in _SUB_FORMAT_PARSER:
        parser = registries.register_parsers.get(_SUB_FORMAT_PARSER[src.sub_format])
        if parser is not None:
            return parser
    candidates = [p for p in registries.register_parsers.all() if src.kind in p.source_kinds]
    scored = sorted(((p.can_parse(path), p) for p in candidates), key=lambda t: -t[0])
    return scored[0][1] if scored and scored[0][0] > 0 else None


def _relabel(reg: RegisterDefinition, access: AccessModel) -> RegisterDefinition:
    if access is AccessModel.MEMORY_MAPPED or reg.address.kind is not AddressKind.ABSOLUTE:
        return reg
    return reg.model_copy(
        update={"address": RegisterAddress(kind=AddressKind.DEVICE_REGISTER, value=reg.address.value)}
    )


def build_register_database(pkg: Package, registries: Registries) -> RegisterBuild:
    """Parse every structural source of ``pkg`` into one merged database."""
    db = MergedRegisterDatabase()
    db.set_rules(pkg.id, pkg.manifest.package.identifier_rules())
    build = RegisterBuild(database=db)
    for src in pkg.manifest.sources:
        if not src.kind.is_structural:
            continue
        path = pkg.root / src.path
        rel = src.path.as_posix()
        if not path.is_file():
            build.problems.append(SourceProblem(rel, ErrorCode.SOURCE_NOT_FOUND, f"source file not found: {rel}"))
            continue
        parser = select_register_parser(registries, src, path)
        if parser is None:
            build.problems.append(
                SourceProblem(
                    rel, ErrorCode.PACKAGE_INVALID, f"no register parser understands {rel} ({src.kind.value})"
                )
            )
            continue
        device_id = source_device(pkg, src)
        device = pkg.manifest.device(device_id)
        ctx = ParseContext(
            package_id=pkg.id,
            device_id=device_id,
            source_hash=src.sha256,
            relative_path=rel,
            doc_id=src.doc_id,
            revision=src.revision,
            source_kind=src.kind,
        )
        try:
            result = parser.parse(path, ctx)
        except (ValueError, OSError) as exc:
            build.problems.append(SourceProblem(rel, ErrorCode.PACKAGE_INVALID, str(exc)))
            continue
        assert isinstance(result, RegisterParseResult)
        access = device.access_model.value if device is not None else AccessModel.MEMORY_MAPPED
        registers = [_relabel(r, access) for r in result.registers]
        db.add_source(pkg.id, src, registers, result.aliases, [b.name for b in result.blocks])
        build.results[rel] = result
        build.unrecognized[rel] = list(result.unrecognized)
    return build


def open_provider(
    pkg: Package, *, create: bool, provider_id: str = "fts5", latest_only: bool = True
) -> Fts5SearchProvider:
    """The package's FTS5 provider over ``.index/search.sqlite``."""
    aliases = [IdentifierAlias.model_validate(a) for a in store.read_json(pkg.root, store.ALIASES, [])]
    if create:
        store.index_dir(pkg.root).mkdir(parents=True, exist_ok=True)
    return Fts5SearchProvider(
        store.index_dir(pkg.root) / store.SEARCH_DB,
        provider_id=provider_id,
        rules=pkg.manifest.package.identifier_rules(),
        aliases=aliases,
        revisions=RevisionIndex.from_manifests([pkg.manifest]),
        latest_only=latest_only,
        create=create,
    )


@dataclass
class IndexReport:
    """Outcome of indexing a package's documents."""

    indexed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed_hashes: list[str] = field(default_factory=list)
    hash_changes: dict[str, tuple[str, str]] = field(default_factory=dict)
    problems: list[SourceProblem] = field(default_factory=list)
    chunks: int = 0


def index_documents(
    pkg: Package,
    registries: Registries,
    provider: SearchProvider,
    build: RegisterBuild,
    *,
    force: bool = False,
) -> IndexReport:
    """Index the PDF sources of ``pkg`` (see module docstring); writes state, pages and aliases."""
    report = IndexReport()
    state: dict[str, str] = store.read_json(pkg.root, store.STATE, {})
    pages: dict[str, Any] = store.read_json(pkg.root, store.PAGES, {})
    vocab = build.database.identifier_vocabulary(pkg.id)
    parser = registries.document_parsers.get("pdf") or next(iter(registries.document_parsers.all()), None)
    indexed_hashes = provider.indexed_hashes() if isinstance(provider, Fts5SearchProvider) else set()
    keep: set[str] = set()
    for src in pkg.manifest.sources:
        if not src.kind.is_pdf:
            continue
        rel = src.path.as_posix()
        path = pkg.root / src.path
        if not path.is_file():
            report.problems.append(SourceProblem(rel, ErrorCode.SOURCE_NOT_FOUND, f"document not found: {rel}"))
            if rel in state:
                keep.add(state[rel])
            continue
        digest = store.sha256_of(path)
        keep.add(digest)
        if digest != src.sha256:
            report.hash_changes[rel] = (src.sha256, digest)
        old = state.get(rel)
        if not force and old == digest and digest in indexed_hashes:
            report.unchanged.append(rel)
            continue
        if parser is None:
            report.problems.append(SourceProblem(rel, ErrorCode.PACKAGE_INVALID, "no document parser registered"))
            continue
        if old is not None and old != digest:
            provider.delete_by_source_hash(old)
            report.removed_hashes.append(old)
        ctx = ParseContext(
            package_id=pkg.id,
            device_id=source_device(pkg, src),
            source_hash=digest,
            relative_path=rel,
            doc_id=src.doc_id or Path(rel).stem,
            revision=src.revision,
            source_kind=src.kind,
        )
        try:
            result = parser.parse(path, vocab, ctx)
        except Exception as exc:  # a broken PDF must not abort the other documents
            report.problems.append(SourceProblem(rel, ErrorCode.PACKAGE_INVALID, f"cannot parse {rel}: {exc}"))
            continue
        chunks = result.chunks
        if force:
            provider.delete_by_source_hash(digest)  # chunk boundaries may differ after a parser change
        provider.upsert(chunks)
        report.indexed.append(rel)
        report.chunks += len(chunks)
        state[rel] = digest
        pages[rel] = {
            "method": result.page_mapping.method.value,
            "unmapped_pdf_pages": result.page_mapping.unmapped_pdf_pages,
            "warnings": result.warnings,
        }
    for h in sorted(indexed_hashes - keep - set(report.removed_hashes)):
        provider.delete_by_source_hash(h)
        report.removed_hashes.append(h)
    current = {s.path.as_posix() for s in pkg.manifest.sources if s.kind.is_pdf}
    state = {k: v for k, v in state.items() if k in current}
    pages = {k: v for k, v in pages.items() if k in current}
    store.write_json(pkg.root, store.STATE, state)
    store.write_json(pkg.root, store.PAGES, pages)
    store.write_json(pkg.root, store.ALIASES, [a.model_dump(mode="json") for a in build.aliases()])
    return report


def document_roots(p: Provenance) -> list[DocumentProvenance]:
    """Document provenances ``p`` ultimately rests on."""
    if isinstance(p, DocumentProvenance):
        return [p]
    if isinstance(p, DerivedProvenance):
        return [r for b in p.based_on for r in document_roots(b)]
    return []


def width_status(pkg: Package, reg: RegisterDefinition) -> tuple[Sourced[int] | None, str | None]:
    """Width used to access ``reg`` and, when there is none, why.

    Order: the register's own width (register provenance), the device's override, the device default. A
    device-level width is returned with its decision references resolved (user confirmation and shared bases
    spelled out). It is **not** used when a source it rests on is missing or changed: then ``None`` and a reason.
    ``None`` with reason ``None`` means no source states it (nothing is guessed, e.g. from the highest field bit).
    """
    if reg.data_width_bits is not None:
        return Sourced[int](value=reg.data_width_bits, provenance=reg.provenance), None
    device = pkg.manifest.device(reg.device_id)
    addressing = device.register_addressing if device is not None else None
    if addressing is None:
        return None, None
    width = next((o.data_width_bits for o in addressing.data_width_overrides if o.register_name == reg.name), None)
    width = width or addressing.default_data_width_bits
    if width is None:
        return None, None
    lost = pkg.unsupported_by(width.provenance)
    if lost:
        return None, f"the width recorded in platform.yaml rests on sources that are missing: {', '.join(lost)}"
    return Sourced[int](value=width.value, provenance=pkg.manifest.resolve(width.provenance)), None


def effective_width(pkg: Package, reg: RegisterDefinition) -> Sourced[int] | None:
    """Width used to access ``reg`` (see :func:`width_status`); ``None`` when unknown or unsupported."""
    return width_status(pkg, reg)[0]


def pdf_kinds() -> list[str]:
    """Values of every PDF source kind (for prompts)."""
    return [k.value for k in SourceKind if k.is_pdf]
