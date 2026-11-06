"""Platform package manifest (``platform.yaml``) schema, source entries and coverage report.

Layer: core. A platform package is per device and reusable: ``docs/``, ``headers/``,
``svd/``, ``skills/``, the manifest and a generated ``.index/``. ``platform init`` writes
the manifest; engineers may edit it. Related: :mod:`tamga.core.device`,
:mod:`tamga.core.config_loader` (loads and checks compatibility).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import Field, field_validator, model_validator

from tamga.core.base import TamgaModel
from tamga.core.device import BoardDefinition, DeviceDefinition
from tamga.core.enums import RecognitionMethod, SourceKind, SourceSubFormat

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
        description="Identifier prefixes (e.g. 'REG_') stripped for normalized matching.",
    )
    placeholder_tokens: list[str] = Field(
        default_factory=lambda: ["x", "n", "y"],
        description="Lower-case placeholder letters in names such as 'GPIOx_MODER'.",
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
    """A file of the package; vendor files may stay out of the repo (path + hash suffices)."""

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

    @field_validator("sha256")
    @classmethod
    def _hex(cls, v: str) -> str:
        int(v, 16)
        return v.lower()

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
    """Coverage of one block (and optionally one register inside it)."""

    device_id: str
    block: str
    register_name: str | None = None
    level: CoverageLevel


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


class PlatformManifest(TamgaModel):
    """Schema of ``platform.yaml``."""

    package: PackageInfo
    devices: list[DeviceDefinition] = Field(min_length=1)
    boards: list[BoardDefinition] = Field(default_factory=list)
    sources: list[SourceEntry] = Field(default_factory=list)
    coverage: CoverageSummary = Field(default_factory=CoverageSummary)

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
        return self

    def device(self, device_id: str) -> DeviceDefinition | None:
        """Return the device with ``device_id`` or ``None``."""
        return next((d for d in self.devices if d.id == device_id), None)

    def board(self, board_id: str) -> BoardDefinition | None:
        """Return the board with ``board_id`` or ``None``."""
        return next((b for b in self.boards if b.id == board_id), None)

    def is_compatible_with(self, core_api_version: str) -> bool:
        """True when this package accepts the given Core API version."""
        return version_in_range(core_api_version, self.package.core_api_version)
