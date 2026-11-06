"""Skill metadata schema: Agent Skills frontmatter with Tamga keys under ``metadata``.

Layer: core. A skill is a folder with ``SKILL.md`` (YAML frontmatter + instructions) and
optional ``references/``, ``examples/`` and ``scripts/``. The frontmatter holds only the
standard keys (``name``, ``description``, ``license``, ``compatibility``, ``allowed-tools``,
``metadata``). Tamga extensions live inside the standard ``metadata`` map, whose values are
strings only, under ``tamga-``-prefixed keys:

| Key | Value (string) | Example |
|---|---|---|
| ``tamga-version`` | version | ``"0.2.0"`` |
| ``tamga-requires`` | ``skill`` or ``skill (range)``, comma separated | ``"c-style (>=1.0,<2.0), base-rules"`` |
| ``tamga-conflicts-with`` | skill names, comma separated (explicit declaration only) | ``"legacy-driver"`` |
| ``tamga-platforms`` | ``package`` or ``package (DEV1 DEV2)``, comma separated | ``"fake_ic (FAKE-IC)"`` |
| ``tamga-recommended-tools`` | tool names, comma separated | ``"register_lookup, compile_check"`` |
| ``tamga-script-permissions`` | ``scripts/x.py (perm1 perm2)``, comma separated | ``"scripts/a.py (network)"`` |

Commas inside parentheses (version ranges) do not split items. Non-``tamga-`` metadata keys
belong to other tools and are kept untouched; unknown ``tamga-`` keys are rejected. The
loader is a later phase; only the schema is defined here.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from packaging.version import InvalidVersion, Version
from pydantic import ConfigDict, Field, PrivateAttr, field_validator, model_validator

from tamga.constants import SKILL_METADATA_PREFIX
from tamga.core.base import TamgaModel
from tamga.core.hooks import HookPermission
from tamga.core.platform_package import parse_version_range
from tamga.core.tool_names import ToolName

SKILL_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
SKILL_NAME_MAX = 64
SKILL_DESCRIPTION_MAX = 1024
SKILL_COMPATIBILITY_MAX = 500
DEFAULT_SKILL_VERSION = "0.1.0"

KEY_VERSION = f"{SKILL_METADATA_PREFIX}version"
KEY_REQUIRES = f"{SKILL_METADATA_PREFIX}requires"
KEY_CONFLICTS_WITH = f"{SKILL_METADATA_PREFIX}conflicts-with"
KEY_PLATFORMS = f"{SKILL_METADATA_PREFIX}platforms"
KEY_RECOMMENDED_TOOLS = f"{SKILL_METADATA_PREFIX}recommended-tools"
KEY_SCRIPT_PERMISSIONS = f"{SKILL_METADATA_PREFIX}script-permissions"
TAMGA_METADATA_KEYS: frozenset[str] = frozenset(
    {KEY_VERSION, KEY_REQUIRES, KEY_CONFLICTS_WITH, KEY_PLATFORMS, KEY_RECOMMENDED_TOOLS, KEY_SCRIPT_PERMISSIONS}
)

_ITEM = re.compile(r"^(?P<head>[^\s()]+)(?:\s*\((?P<arg>[^()]*)\))?$")


def split_list(value: str) -> list[str]:
    """Split a comma-separated metadata string, ignoring commas inside parentheses."""
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"unbalanced parentheses in {value!r}")
        if ch == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if depth != 0:
        raise ValueError(f"unbalanced parentheses in {value!r}")
    items.append("".join(current).strip())
    if items == [""]:
        return []
    if any(not i for i in items):
        raise ValueError(f"empty item in {value!r}")
    return items


def parse_item(item: str) -> tuple[str, str | None]:
    """Parse ``head`` or ``head (arg)`` into ``(head, arg)``."""
    m = _ITEM.match(item.strip())
    if m is None:
        raise ValueError(f"malformed item {item!r}; expected 'name' or 'name (argument)'")
    arg = m.group("arg")
    return m.group("head"), (arg.strip() if arg is not None else None)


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

    package: str = Field(min_length=1)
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


class TamgaSkillMetadata(TamgaModel):
    """Typed view of the ``tamga-*`` keys of a skill's ``metadata`` map."""

    version: str = DEFAULT_SKILL_VERSION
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

    @field_validator("conflicts_with")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        for n in v:
            if not re.match(SKILL_NAME_PATTERN, n):
                raise ValueError(f"invalid skill name {n!r} in conflicts")
        return v

    @classmethod
    def from_metadata(cls, metadata: dict[str, str]) -> TamgaSkillMetadata:
        """Parse the ``tamga-*`` string values of a ``metadata`` map."""
        unknown = {k for k in metadata if k.startswith(SKILL_METADATA_PREFIX)} - TAMGA_METADATA_KEYS
        if unknown:
            raise ValueError(f"unknown {SKILL_METADATA_PREFIX}* metadata keys: {sorted(unknown)}")
        requires: list[SkillRequirement] = []
        for item in split_list(metadata.get(KEY_REQUIRES, "")):
            name, rng = parse_item(item)
            requires.append(SkillRequirement(name=name, version=rng or ">=0"))
        platforms = []
        for item in split_list(metadata.get(KEY_PLATFORMS, "")):
            pkg, devs = parse_item(item)
            platforms.append(PlatformMatch(package=pkg, devices=devs.split() if devs else []))
        scripts = []
        for item in split_list(metadata.get(KEY_SCRIPT_PERMISSIONS, "")):
            script, perms = parse_item(item)
            scripts.append(
                ScriptPermission(script=script, permissions=[HookPermission(p) for p in (perms or "").split()])
            )
        for key in (KEY_CONFLICTS_WITH, KEY_RECOMMENDED_TOOLS):
            for item in split_list(metadata.get(key, "")):
                if parse_item(item)[1] is not None:
                    raise ValueError(f"{key} items take no argument: {item!r}")
        return cls(
            version=metadata.get(KEY_VERSION, DEFAULT_SKILL_VERSION),
            requires=requires,
            conflicts_with=split_list(metadata.get(KEY_CONFLICTS_WITH, "")),
            platforms=platforms,
            recommended_tools=[ToolName(t) for t in split_list(metadata.get(KEY_RECOMMENDED_TOOLS, ""))],
            script_permissions=scripts,
        )

    def to_metadata(self) -> dict[str, str]:
        """Render back to ``tamga-*`` string values (empty lists are omitted)."""

        def join(items: list[str]) -> str:
            return ", ".join(items)

        out = {KEY_VERSION: self.version}
        fields = {
            KEY_REQUIRES: [r.name if r.version == ">=0" else f"{r.name} ({r.version})" for r in self.requires],
            KEY_CONFLICTS_WITH: list(self.conflicts_with),
            KEY_PLATFORMS: [f"{p.package} ({' '.join(p.devices)})" if p.devices else p.package for p in self.platforms],
            KEY_RECOMMENDED_TOOLS: [t.value for t in self.recommended_tools],
            KEY_SCRIPT_PERMISSIONS: [
                f"{s.script} ({' '.join(p.value for p in s.permissions)})" if s.permissions else s.script
                for s in self.script_permissions
            ],
        }
        out.update({k: join(v) for k, v in fields.items() if v})
        return out


class SkillFrontmatter(TamgaModel):
    """Frontmatter of ``SKILL.md``: standard keys only; Tamga data lives in ``metadata``."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_by_name=True, validate_by_alias=True)

    name: str = Field(pattern=SKILL_NAME_PATTERN, max_length=SKILL_NAME_MAX)
    description: str = Field(min_length=1, max_length=SKILL_DESCRIPTION_MAX)
    license: str | None = None
    compatibility: str | None = Field(default=None, max_length=SKILL_COMPATIBILITY_MAX)
    allowed_tools: str | None = Field(default=None, alias="allowed-tools")
    metadata: dict[str, str] = Field(default_factory=dict, description="String values only.")

    _tamga: TamgaSkillMetadata = PrivateAttr(default_factory=TamgaSkillMetadata)

    @model_validator(mode="after")
    def _parse_tamga(self) -> SkillFrontmatter:
        ext = TamgaSkillMetadata.from_metadata(self.metadata)
        if self.name in ext.conflicts_with:
            raise ValueError("a skill cannot conflict with itself")
        overlap = {r.name for r in ext.requires} & set(ext.conflicts_with)
        if overlap:
            raise ValueError(f"skills both required and conflicting: {sorted(overlap)}")
        self._tamga = ext
        return self

    @property
    def tamga(self) -> TamgaSkillMetadata:
        """Parsed ``tamga-*`` metadata."""
        return self._tamga
