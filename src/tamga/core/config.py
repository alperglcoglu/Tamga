"""Project configuration model (``tamga.yaml``).

Layer: core. A project is per job: it selects one or more platform packages (e.g. an MCU
plus an external IC), toolchains, build settings, code generation conventions, analysis,
rules, hooks, citation policy, search and limits. Relative paths are resolved against the
config file's directory by :mod:`tamga.core.config_loader`.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path

from pydantic import Field, field_validator, model_validator

from tamga.constants import DEFAULT_PACKAGE_SEARCH_DIR
from tamga.core.base import TamgaModel
from tamga.core.enums import Profile
from tamga.core.hooks import InformationalFailurePolicy
from tamga.core.platform_package import parse_version_range

_IDENT = r"^[A-Za-z_][A-Za-z0-9_]*$"


class PackageRef(TamgaModel):
    """A platform package used by the project, by path or by id, plus the selected device."""

    path: Path | None = None
    id: str | None = None
    device: str = Field(min_length=1)
    board: str | None = None

    @model_validator(mode="after")
    def _one_locator(self) -> PackageRef:
        if (self.path is None) == (self.id is None):
            raise ValueError("a package reference needs exactly one of 'path' or 'id'")
        return self


class ToolchainKind(StrEnum):
    """Supported compiler families."""

    GCC = "gcc"
    ARM_NONE_EABI_GCC = "arm_none_eabi_gcc"
    TIARMCLANG = "tiarmclang"
    CLANG = "clang"


DEFAULT_TOOLCHAIN_EXECUTABLES: dict[ToolchainKind, str] = {
    ToolchainKind.GCC: "gcc",
    ToolchainKind.ARM_NONE_EABI_GCC: "arm-none-eabi-gcc",
    ToolchainKind.TIARMCLANG: "tiarmclang",
    ToolchainKind.CLANG: "clang",
}


class ToolchainRole(StrEnum):
    """Whether a toolchain builds for the host (unit tests) or for the target."""

    HOST = "host"
    TARGET = "target"


class VersionPolicy(StrEnum):
    """What a toolchain version outside the configured range means."""

    WARN = "warn"
    """compile_check still compiles; the envelope is ``partial`` with a warning and the real
    version appears in the tool-run provenance. check-config reports a warning."""
    BLOCK = "block"
    """Compilation is blocked by the critical ``before_compile`` hook (Phase 4). check-config
    reports an error (exit 3)."""


class ToolchainConfig(TamgaModel):
    """One compiler; ``path`` defaults to the kind's executable on ``PATH``."""

    id: str = Field(min_length=1)
    kind: ToolchainKind
    role: ToolchainRole
    path: Path | None = None
    version: str | None = Field(default=None, description="Accepted version range, e.g. '>=12,<15'.")
    version_policy: VersionPolicy = VersionPolicy.WARN
    arch_flags: list[str] = Field(default_factory=list)
    required: bool = True

    @field_validator("version")
    @classmethod
    def _range(cls, v: str | None) -> str | None:
        if v is not None:
            parse_version_range(v)
        return v

    def executable(self) -> str:
        """Configured path or the default executable name."""
        return str(self.path) if self.path is not None else DEFAULT_TOOLCHAIN_EXECUTABLES[self.kind]


class BuildConfig(TamgaModel):
    """Either a ``compile_commands.json`` or explicit include dirs + defines (not both)."""

    compile_commands: Path | None = None
    include_dirs: list[Path] = Field(default_factory=list)
    defines: list[str] = Field(default_factory=list)
    c_standard: str | None = Field(default=None, description="e.g. 'c99', 'c11'.")

    @model_validator(mode="after")
    def _one_mode(self) -> BuildConfig:
        explicit = bool(self.include_dirs or self.defines)
        if self.compile_commands is not None and explicit:
            raise ValueError("use either compile_commands or include_dirs/defines, not both")
        if self.compile_commands is None and not explicit:
            raise ValueError("build needs compile_commands or include_dirs/defines")
        for d in self.defines:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*(=.*)?$", d):
                raise ValueError(f"invalid define {d!r}")
        return self


class NamingConvention(StrEnum):
    """Identifier style of generated code."""

    UPPER_SNAKE = "upper_snake"
    LOWER_SNAKE = "lower_snake"
    CAMEL = "camel"
    PASCAL = "pascal"


READ_SIGNATURE_FIELDS = ("status_type", "read_fn", "context_type")
WRITE_SIGNATURE_FIELDS = ("status_type", "write_fn", "context_type")


class PortApiConfig(TamgaModel):
    """Transaction-level port API used by generated SPI/I2C register accessors.

    One register read or write is one port call: an indivisible transaction. How many
    chip-select cycles that call takes is device-specific and is written, with its source, in
    the port documentation (one cycle for devices whose command, address and data share a frame;
    two for devices that set the address in a separate transaction first). The port's lock hooks
    cover the whole call, so an interrupt or another task never splits it. Port functions return
    a status code which generated accessors propagate unchanged. Signature templates use ``{placeholders}`` filled from
    this model; the generator (Phase 3) also passes ``addr``, ``addr_width_bits``,
    ``data_width_bits`` and the value pointer/argument.
    """

    read_fn: str = Field(pattern=_IDENT)
    write_fn: str = Field(pattern=_IDENT)
    context_type: str = Field(min_length=1, description="e.g. 'struct exic_port *'.")
    status_type: str = Field(min_length=1, description="e.g. 'int32_t'.")
    status_ok: str = Field(min_length=1, description="Expression meaning success, e.g. '0'.")
    read_signature: str
    write_signature: str

    @model_validator(mode="after")
    def _templates(self) -> PortApiConfig:
        for name, tmpl, needed in (
            ("read_signature", self.read_signature, READ_SIGNATURE_FIELDS),
            ("write_signature", self.write_signature, WRITE_SIGNATURE_FIELDS),
        ):
            used = set(re.findall(r"\{([a-z_]+)\}", tmpl))
            missing = [f for f in needed if f not in used]
            if missing:
                raise ValueError(f"{name} must use placeholders {missing}")
            unknown = used - set(READ_SIGNATURE_FIELDS) - set(WRITE_SIGNATURE_FIELDS)
            if unknown:
                raise ValueError(f"{name} uses unknown placeholders {sorted(unknown)}")
        return self


class CodegenConfig(TamgaModel):
    """Conventions for generated register access code."""

    macro_prefix: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    function_prefix: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    naming: NamingConvention = NamingConvention.UPPER_SNAKE
    port: PortApiConfig | None = Field(default=None, description="Required for spi/i2c devices.")


class AnalyzerKind(StrEnum):
    """Supported static analyzers."""

    CPPCHECK = "cppcheck"
    CLANG_TIDY = "clang_tidy"


DEFAULT_ANALYZER_EXECUTABLES: dict[AnalyzerKind, str] = {
    AnalyzerKind.CPPCHECK: "cppcheck",
    AnalyzerKind.CLANG_TIDY: "clang-tidy",
}


class AnalyzerConfig(TamgaModel):
    """One analyzer; results are rule-check findings, never a compliance claim."""

    kind: AnalyzerKind
    enabled: bool = True
    path: Path | None = None
    rule_sets: list[str] = Field(default_factory=list)
    required: bool = True

    def executable(self) -> str:
        """Configured path or the default executable name."""
        return str(self.path) if self.path is not None else DEFAULT_ANALYZER_EXECUTABLES[self.kind]


class SuppressionPolicy(TamgaModel):
    """How findings may be suppressed."""

    allow_inline: bool = True
    require_justification: bool = True
    baseline_file: Path | None = None


class AnalysisConfig(TamgaModel):
    """Static analysis settings."""

    analyzers: list[AnalyzerConfig] = Field(default_factory=list)
    suppression: SuppressionPolicy = Field(default_factory=SuppressionPolicy)


RuleValue = bool | int | str | list[str]


class HooksConfig(TamgaModel):
    """Hook enablement and failure policy (critical hook failure is always BLOCK)."""

    enabled: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    informational_failure_policy: InformationalFailurePolicy = InformationalFailurePolicy.WARN

    @model_validator(mode="after")
    def _disjoint(self) -> HooksConfig:
        both = set(self.enabled) & set(self.disabled)
        if both:
            raise ValueError(f"hooks both enabled and disabled: {sorted(both)}")
        return self


class CitationMode(StrEnum):
    """Whether unsourced values in answers are rejected or only flagged."""

    STRICT = "strict"
    WARN = "warn"


class CitationConfig(TamgaModel):
    """Citation policy for responses."""

    mode: CitationMode = CitationMode.STRICT


class RevisionPolicy(StrEnum):
    """Which revisions a search sees when no revision filter is given."""

    LATEST = "latest"
    """Only revisions not superseded by another source (``supersedes`` in platform.yaml)."""
    ALL = "all"


class SearchConfig(TamgaModel):
    """Document search settings."""

    @field_validator("providers")
    @classmethod
    def _ids(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        if not v:
            raise ValueError("providers must name at least one provider; omit it to use every discovered one")
        for pid in v:
            if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]*", pid):
                raise ValueError(f"invalid search provider id {pid!r}")
        if len(v) != len(set(v)):
            raise ValueError("a search provider is listed twice")
        return v

    providers: list[str] | None = Field(
        default=None,
        description=(
            "Ids of search providers to use (entry point names of the search provider group). "
            "Empty means every discovered provider. Ids are checked against the registered providers "
            "when the config is loaded; Core knows no provider by name."
        ),
    )
    default_limit: int = Field(default=10, ge=1, le=200)
    revision_policy: RevisionPolicy = RevisionPolicy.LATEST


class LimitsConfig(TamgaModel):
    """Resource limits."""

    subprocess_timeout_s: float = Field(default=60.0, gt=0)
    max_output_bytes: int = Field(default=1_000_000, ge=1024)
    hook_timeout_s: float = Field(default=10.0, gt=0)
    self_heal_max_iterations: int = Field(default=3, ge=0, le=20)


class ProjectConfig(TamgaModel):
    """Root of ``tamga.yaml``."""

    profile: Profile = Profile.STANDARD
    package_paths: list[Path] = Field(
        default_factory=lambda: [Path(DEFAULT_PACKAGE_SEARCH_DIR)],
        description="Directories searched when a package is referenced by id.",
    )
    packages: list[PackageRef] = Field(min_length=1)
    toolchains: list[ToolchainConfig] = Field(min_length=1)
    build: BuildConfig
    codegen: CodegenConfig
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    rules: dict[str, RuleValue] = Field(default_factory=dict)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    citation: CitationConfig = Field(default_factory=CitationConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)

    @model_validator(mode="after")
    def _unique(self) -> ProjectConfig:
        ids = [t.id for t in self.toolchains]
        if len(ids) != len(set(ids)):
            raise ValueError("toolchain ids must be unique")
        kinds = [a.kind for a in self.analysis.analyzers]
        if len(kinds) != len(set(kinds)):
            raise ValueError("each analyzer kind may appear once")
        return self
