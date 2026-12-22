"""Platform package manifest (``platform.yaml``) schema, source entries and coverage report.

Layer: core. A platform package is per device and reusable: ``docs/``, ``headers/``,
``svd/``, ``skills/``, the manifest and a generated ``.index/``. ``platform init`` writes
the manifest; engineers may edit it. Related: :mod:`tamga.core.device`,
:mod:`tamga.core.config_loader` (loads and checks compatibility).
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePath

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import Field, field_serializer, field_validator, model_validator

from tamga.core.base import TamgaModel
from tamga.core.device import BoardDefinition, DeviceDefinition
from tamga.core.enums import RecognitionMethod, SourceKind, SourceSubFormat
from tamga.core.identifiers import IdentifierRules
from tamga.core.provenance import (
    DecisionRefProvenance,
    DerivationMethod,
    DerivedProvenance,
    DocumentProvenance,
    Provenance,
    ToolRunProvenance,
    UserInputProvenance,
    package_relative,
)

SHA256_HEX_LEN = 64


def parse_version_range(spec: str) -> SpecifierSet:
    """Parse a version range such as ``">=1.0,<2.0"`` (PEP 440 comparison syntax).

    Raises ``ValueError`` for an invalid range.
    """
    try:
        return SpecifierSet(spec)
    except InvalidSpecifier as exc:
        raise ValueError(f"invalid version range {spec!r}: {exc}") from exc


def version_in_range(version: str, spec: str) -> bool:
    """Return True when ``version`` satisfies the range ``spec``."""
    try:
        return Version(version) in parse_version_range(spec)
    except InvalidVersion as exc:
        raise ValueError(f"invalid version {version!r}") from exc


class PackageInfo(TamgaModel):
    """Identity of a platform package."""

    id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    version: str
    core_api_version: str = Field(description="Compatible Core API range, e.g. '>=1.0,<2.0'.")
    description: str | None = None
    vendor_prefixes: list[str] = Field(
        default_factory=list,
        description="Identifier prefixes this package's sources use; stripped for normalized matching.",
    )
    placeholder_tokens: list[str] = Field(
        default_factory=list,
        description="Lower-case placeholder letters this package's documents use in names.",
    )

    @field_validator("vendor_prefixes")
    @classmethod
    def _prefixes(cls, v: list[str]) -> list[str]:
        for p in v:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", p):
                raise ValueError(f"invalid vendor prefix {p!r}")
        return v

    @field_validator("placeholder_tokens")
    @classmethod
    def _placeholders(cls, v: list[str]) -> list[str]:
        for t in v:
            if not re.fullmatch(r"[a-z]+", t):
                raise ValueError(f"placeholder token {t!r} must be lower-case letters")
        return v

    def identifier_rules(self) -> IdentifierRules:
        """Naming rules for identifier matching, taken only from this package."""
        return IdentifierRules(
            vendor_prefixes=tuple(self.vendor_prefixes), placeholder_tokens=tuple(self.placeholder_tokens)
        )

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        try:
            Version(v)
        except InvalidVersion as exc:
            raise ValueError(f"invalid package version {v!r}") from exc
        return v

    @field_validator("core_api_version")
    @classmethod
    def _range(cls, v: str) -> str:
        parse_version_range(v)
        return v


class SourceEntry(TamgaModel):
    """A file of the package; vendor files may stay out of the repo (path + hash suffices).

    ``path`` is relative to the package root and always written with ``/`` (on every OS); it is
    never absolute and never leaves the package. The file's identity is ``sha256``.
    """

    path: Path
    sha256: str = Field(min_length=SHA256_HEX_LEN, max_length=SHA256_HEX_LEN)
    kind: SourceKind
    doc_id: str | None = None
    revision: str | None = None
    sub_format: SourceSubFormat | None = None
    recognition: RecognitionMethod
    recognition_score: float | None = Field(default=None, ge=0.0, le=1.0)
    devices: list[str] = Field(default_factory=list, description="Device ids this source covers.")
    in_repo: bool = True
    supersedes: list[str] = Field(
        default_factory=list,
        description=(
            "Revisions of the same doc_id this source replaces. The latest revision of a "
            "document is the one no other source supersedes; it is never guessed from the "
            "revision string."
        ),
    )
    supersedes_provenance: Provenance | None = Field(
        default=None,
        description=(
            "Who decided ``supersedes``: the user (``user_input``, e.g. confirmed in platform init) or a "
            "document that states it. Empty when the link was assumed or written by hand."
        ),
    )

    @field_validator("path", mode="before")
    @classmethod
    def _relative_path(cls, v: object) -> Path:
        if isinstance(v, PurePath):
            v = v.as_posix()
        if not isinstance(v, str):
            raise ValueError("path must be a string")
        return Path(package_relative(v))

    @field_serializer("path")
    def _posix(self, v: Path) -> str:
        return v.as_posix()

    @field_validator("sha256")
    @classmethod
    def _hex(cls, v: str) -> str:
        int(v, 16)
        return v.lower()

    @model_validator(mode="after")
    def _supersedes(self) -> SourceEntry:
        if self.supersedes:
            if self.doc_id is None or self.revision is None:
                raise ValueError("supersedes requires doc_id and revision")
            if self.revision in self.supersedes:
                raise ValueError("a source cannot supersede its own revision")
            if len(self.supersedes) != len(set(self.supersedes)):
                raise ValueError("supersedes lists a revision twice")
        if self.supersedes_provenance is not None:
            if not self.supersedes:
                raise ValueError("supersedes_provenance requires supersedes")
            if isinstance(self.supersedes_provenance, ToolRunProvenance):
                raise ValueError("supersedes_provenance must come from the user or a document, not a tool run")
        return self

    @model_validator(mode="after")
    def _sub_format(self) -> SourceEntry:
        if self.sub_format is not None and self.kind is not SourceKind.C_HEADER:
            raise ValueError("sub_format is only defined for c_header sources")
        return self


class CoverageLevel(StrEnum):
    """Best available confidence for a block or register."""

    EXACT = "exact"
    CITED_ONLY = "cited_only"
    NONE = "none"


class CoverageEntry(TamgaModel):
    """Coverage of one block (and optionally one register inside it).

    ``block`` is empty only when no source assigns the entry to a block (e.g. a name only a
    document defines); ``unassigned_reason`` then says why, and must be empty otherwise.
    """

    device_id: str
    block: str | None = None
    unassigned_reason: str | None = None
    register_name: str | None = None
    level: CoverageLevel

    @model_validator(mode="after")
    def _block_or_reason(self) -> CoverageEntry:
        if self.block is None and not (self.unassigned_reason or "").strip():
            raise ValueError("an entry without block needs unassigned_reason")
        if self.block is not None and self.unassigned_reason is not None:
            raise ValueError("unassigned_reason is only valid when block is empty")
        if self.block is not None and not self.block:
            raise ValueError("block must not be an empty string; leave it empty (null) and give unassigned_reason")
        return self


class CoverageReport(TamgaModel):
    """Per block/register coverage, produced by ``platform init`` / ``platform check``."""

    entries: list[CoverageEntry] = Field(default_factory=list)

    def summary(self) -> CoverageSummary:
        """Count entries per coverage level."""
        counts = {level: 0 for level in CoverageLevel}
        for e in self.entries:
            counts[e.level] += 1
        return CoverageSummary(
            exact=counts[CoverageLevel.EXACT],
            cited_only=counts[CoverageLevel.CITED_ONLY],
            none=counts[CoverageLevel.NONE],
        )


class CoverageSummary(TamgaModel):
    """Counts stored in ``platform.yaml``; the full report lives in ``.index/``."""

    exact: int = Field(default=0, ge=0)
    cited_only: int = Field(default=0, ge=0)
    none: int = Field(default=0, ge=0)


class DecisionRecord(TamgaModel):
    """One answer of the user (e.g. in ``platform init``), recorded once and referenced by the facts it confirmed.

    ``applies_to`` names what it confirmed (e.g. ``devices.<device>.register_addressing.data_width_overrides``);
    ``shared_bases`` are the sources every confirmed fact relies on (e.g. the vendor code lines of a width rule),
    stored here instead of in each fact. A fact refers to it with ``DecisionRefProvenance``.
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    given_at: datetime
    context: str = Field(default="platform init", min_length=1)
    applies_to: list[str] = Field(default_factory=list)
    rule: str | None = Field(default=None, description="Rule shared by the confirmed facts, e.g. a width rule.")
    shared_bases: list[Provenance] = Field(default_factory=list)

    @field_validator("shared_bases")
    @classmethod
    def _document_bases(cls, v: list[Provenance]) -> list[Provenance]:
        if any(not isinstance(b, DocumentProvenance) for b in v):
            raise ValueError("shared_bases of a decision must be document provenances")
        return v

    def confirmation(self) -> UserInputProvenance:
        """The decision as a plain ``user_input`` provenance."""
        return UserInputProvenance(
            context=f"{self.context}: {self.question} -> {self.answer} (decision {self.id})", given_at=self.given_at
        )


def _walk(node: object) -> list[DerivedProvenance]:
    """Every derived provenance inside a model tree (to check decision references)."""
    found: list[DerivedProvenance] = []
    if isinstance(node, DerivedProvenance):
        found.append(node)
        for b in node.based_on:
            found += _walk(b)
    elif isinstance(node, TamgaModel):
        for name in type(node).model_fields:
            found += _walk(getattr(node, name))
    elif isinstance(node, list | tuple):
        for item in node:
            found += _walk(item)
    return found


class PlatformManifest(TamgaModel):
    """Schema of ``platform.yaml``."""

    package: PackageInfo
    devices: list[DeviceDefinition] = Field(min_length=1)
    boards: list[BoardDefinition] = Field(default_factory=list)
    sources: list[SourceEntry] = Field(default_factory=list)
    coverage: CoverageSummary = Field(default_factory=CoverageSummary)
    decisions: list[DecisionRecord] = Field(
        default_factory=list, description="User decisions referenced by facts (DecisionRefProvenance)."
    )

    @model_validator(mode="after")
    def _decision_refs(self) -> PlatformManifest:
        by_id = {d.id: d for d in self.decisions}
        if len(by_id) != len(self.decisions):
            raise ValueError("decision ids must be unique")
        for derived in _walk(self.devices):
            refs = [b.decision_id for b in derived.based_on if isinstance(b, DecisionRefProvenance)]
            for ref in refs:
                if ref not in by_id:
                    raise ValueError(f"provenance refers to unknown decision {ref!r}")
            if refs and derived.method is DerivationMethod.CORROBORATED:
                resolved = self.resolve(derived)
                assert isinstance(resolved, DerivedProvenance)
                DerivedProvenance.model_validate(resolved.model_dump())  # two files, confirmation, no conflicts
        return self

    def resolve(self, p: Provenance) -> Provenance:
        """``p`` with every decision reference replaced by the decision's confirmation and shared bases."""
        if not isinstance(p, DerivedProvenance):
            return p
        by_id = {d.id: d for d in self.decisions}
        bases: list[Provenance] = []
        for b in p.based_on:
            if isinstance(b, DecisionRefProvenance) and b.decision_id in by_id:
                decision = by_id[b.decision_id]
                bases += [*decision.shared_bases, decision.confirmation()]
            else:
                bases.append(self.resolve(b))
        rule = p.rule
        for b in p.based_on:
            if isinstance(b, DecisionRefProvenance) and b.decision_id in by_id and by_id[b.decision_id].rule:
                rule = f"{rule}; {by_id[b.decision_id].rule}"
        return DerivedProvenance.model_construct(
            origin="derived", rule=rule, based_on=bases, method=p.method, conflicts=list(p.conflicts)
        )

    def decision(self, decision_id: str) -> DecisionRecord | None:
        """The decision with this id."""
        return next((d for d in self.decisions if d.id == decision_id), None)

    @model_validator(mode="after")
    def _references(self) -> PlatformManifest:
        ids = [d.id for d in self.devices]
        if len(ids) != len(set(ids)):
            raise ValueError("device ids must be unique")
        known = set(ids)
        for board in self.boards:
            if board.device_id not in known:
                raise ValueError(f"board {board.id!r} references unknown device {board.device_id!r}")
        for src in self.sources:
            for dev in src.devices:
                if dev not in known:
                    raise ValueError(f"source {src.path} references unknown device {dev!r}")
        self._check_revision_chains()
        return self

    def _check_revision_chains(self) -> None:
        """Every document with several revisions must have exactly one un-superseded revision."""
        revisions: dict[str, set[str]] = {}
        edges: dict[str, dict[str, set[str]]] = {}
        for src in self.sources:
            if src.doc_id is None or src.revision is None:
                continue
            revs = revisions.setdefault(src.doc_id, set())
            if src.revision in revs:
                raise ValueError(f"document {src.doc_id!r} revision {src.revision!r} is listed twice")
            revs.add(src.revision)
            edges.setdefault(src.doc_id, {})[src.revision] = set(src.supersedes)
        for doc_id, revs in revisions.items():
            graph = edges[doc_id]
            superseded = {old for olds in graph.values() for old in olds}
            _reject_cycles(doc_id, graph)
            heads = revs - superseded
            if len(revs) > 1 and len(heads) != 1:
                raise ValueError(
                    f"document {doc_id!r} has revisions {sorted(revs)} but the latest is ambiguous "
                    f"(candidates {sorted(heads)}); declare 'supersedes' on the newer source"
                )

    def device(self, device_id: str) -> DeviceDefinition | None:
        """Return the device with ``device_id`` or ``None``."""
        return next((d for d in self.devices if d.id == device_id), None)

    def board(self, board_id: str) -> BoardDefinition | None:
        """Return the board with ``board_id`` or ``None``."""
        return next((b for b in self.boards if b.id == board_id), None)

    def is_compatible_with(self, core_api_version: str) -> bool:
        """True when this package accepts the given Core API version."""
        return version_in_range(core_api_version, self.package.core_api_version)


def _reject_cycles(doc_id: str, graph: dict[str, set[str]]) -> None:
    """Raise when ``supersedes`` links of one document form a cycle."""
    done: set[str] = set()

    def visit(node: str, path: tuple[str, ...]) -> None:
        if node in path:
            raise ValueError(f"document {doc_id!r} has a supersedes cycle: {' -> '.join((*path, node))}")
        if node in done:
            return
        for old in graph.get(node, set()):
            visit(old, (*path, node))
        done.add(node)

    for start in graph:
        visit(start, ())
