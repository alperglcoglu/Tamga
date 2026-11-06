"""Skill metadata schema (Agent Skills format plus Tamga frontmatter extensions).

Layer: core. A skill is a folder with ``SKILL.md`` (YAML frontmatter + instructions) and
optional ``references/``, ``examples/`` and ``scripts/``. The standard keys are ``name``
and ``description``; Tamga adds ``version``, ``requires``, ``conflicts_with`` (explicit
declaration only), ``platforms``, ``recommended_tools`` and ``script_permissions``. The
loader is a later phase; only the schema is defined here.

TODO(verify): whether strict Agent Skills validators reject unknown top-level frontmatter
keys; if so, the Tamga extensions move under the standard ``metadata`` map.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from packaging.version import InvalidVersion, Version
from pydantic import Field, field_validator, model_validator

from tamga.core.base import TamgaModel
from tamga.core.hooks import HookPermission
from tamga.core.platform_package import parse_version_range
from tamga.core.tool_names import ToolName

SKILL_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
SKILL_NAME_MAX = 64
SKILL_DESCRIPTION_MAX = 1024


class SkillRequirement(TamgaModel):
    """Another skill this one needs, with a version range."""

    name: str = Field(pattern=SKILL_NAME_PATTERN, max_length=SKILL_NAME_MAX)
    version: str = ">=0"

    @field_validator("version")
    @classmethod
    def _range(cls, v: str) -> str:
        parse_version_range(v)
        return v


class PlatformMatch(TamgaModel):
    """Platform package (and optionally devices) a skill applies to."""

    package: str
    devices: list[str] = Field(default_factory=list, description="Empty means every device.")


class ScriptPermission(TamgaModel):
    """Permissions granted to one script under ``scripts/``."""

    script: str
    permissions: list[HookPermission] = Field(default_factory=list)

    @field_validator("script")
    @classmethod
    def _inside_scripts(cls, v: str) -> str:
        p = PurePosixPath(v)
        if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] != "scripts":
            raise ValueError("script must be a relative path under scripts/")
        return v


class SkillFrontmatter(TamgaModel):
    """Frontmatter of ``SKILL.md``."""

    name: str = Field(pattern=SKILL_NAME_PATTERN, max_length=SKILL_NAME_MAX)
    description: str = Field(min_length=1, max_length=SKILL_DESCRIPTION_MAX)
    version: str = "0.1.0"
    requires: list[SkillRequirement] = Field(default_factory=list)
    conflicts_with: list[str] = Field(default_factory=list)
    platforms: list[PlatformMatch] = Field(default_factory=list)
    recommended_tools: list[ToolName] = Field(default_factory=list)
    script_permissions: list[ScriptPermission] = Field(default_factory=list)

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        try:
            Version(v)
        except InvalidVersion as exc:
            raise ValueError(f"invalid skill version {v!r}") from exc
        return v

    @model_validator(mode="after")
    def _relations(self) -> SkillFrontmatter:
        if self.name in self.conflicts_with:
            raise ValueError("a skill cannot conflict with itself")
        overlap = {r.name for r in self.requires} & set(self.conflicts_with)
        if overlap:
            raise ValueError(f"skills both required and conflicting: {sorted(overlap)}")
        return self
