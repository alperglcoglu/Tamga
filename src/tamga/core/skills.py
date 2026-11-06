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

List grammar (all list keys)::

    value := "" | item ("," item)*
    item  := " "* name [" "* "(" argument ")"] " "*
    name  := one or more characters except space , ( )
    argument := one or more characters except ( ), surrounding spaces trimmed

Only spaces count as whitespace; tabs and line breaks are errors. Parentheses do not nest.
Commas inside parentheses (version ranges) do not split items. Values inside ``( )`` of
``tamga-platforms`` and ``tamga-script-permissions`` are separated by spaces. Non-``tamga-`` metadata keys
belong to other tools and are kept untouched; unknown ``tamga-`` keys are rejected. The
loader is a later phase; only the schema is defined here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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

_FORBIDDEN_WHITESPACE = "\t\n\r\v\f"


class MetadataSyntaxError(ValueError):
    """A ``tamga-*`` metadata value violates the list grammar; names key, column and problem."""

    def __init__(self, key: str, value: str, column: int, problem: str) -> None:
        self.key = key
        self.value = value
        self.column = column
        self.problem = problem
        super().__init__(f"metadata key {key!r}: {problem} at column {column} in {value!r}")


class MetadataValueError(ValueError):
    """A syntactically valid ``tamga-*`` item has an invalid value (unknown tool, bad range...)."""

    def __init__(self, key: str, item: str, problem: str) -> None:
        self.key = key
        self.item = item
        self.problem = problem
        super().__init__(f"metadata key {key!r}, item {item!r}: {problem}")


@dataclass(frozen=True)
class MetadataItem:
    """One parsed list item: ``name`` or ``name (argument)``."""

    name: str
    argument: str | None


def parse_list(key: str, value: str) -> list[MetadataItem]:
    """Parse a ``tamga-*`` list value (grammar in the module docstring and README §10).

    Raises :class:`MetadataSyntaxError` naming ``key``, the 1-based column and the problem.
    """

    def fail(index: int, problem: str) -> MetadataSyntaxError:
        return MetadataSyntaxError(key, value, index + 1, problem)

    if not value.strip(" "):
        for i, ch in enumerate(value):
            if ch in _FORBIDDEN_WHITESPACE:
                raise fail(i, "tab or line break is not allowed; use spaces")
        return []
    segments: list[tuple[int, int]] = []
    start = 0
    open_at: int | None = None
    for i, ch in enumerate(value):
        if ch in _FORBIDDEN_WHITESPACE:
            raise fail(i, "tab or line break is not allowed; use spaces")
        if ch == "(":
            if open_at is not None:
                raise fail(i, "nested parenthesis is not allowed")
            open_at = i
        elif ch == ")":
            if open_at is None:
                raise fail(i, "')' without matching '('")
            open_at = None
        elif ch == "," and open_at is None:
            segments.append((start, i))
            start = i + 1
    if open_at is not None:
        raise fail(open_at, "unclosed parenthesis")
    segments.append((start, len(value)))
    return [_parse_item(value, s, e, fail) for s, e in segments]


def _parse_item(value: str, start: int, end: int, fail: Callable[[int, str], MetadataSyntaxError]) -> MetadataItem:
    i = start
    while i < end and value[i] == " ":
        i += 1
    if i == end:
        raise fail(min(start, len(value) - 1) if value else 0, "empty item")
    if value[i] == "(":
        raise fail(i, "missing name before '('")
    name_start = i
    while i < end and value[i] not in " (":
        i += 1
    name = value[name_start:i]
    while i < end and value[i] == " ":
        i += 1
    if i == end:
        return MetadataItem(name, None)
    if value[i] != "(":
        raise fail(i, "whitespace inside a name; separate items with ','")
    close = value.index(")", i)
    argument = value[i + 1 : close].strip(" ")
    if not argument:
        raise fail(i, "empty argument '()'")
    j = close + 1
    while j < end and value[j] == " ":
        j += 1
    if j != end:
        raise fail(j, "unexpected text after ')'")
    return MetadataItem(name, argument)


def _first_line(exc: ValueError) -> str:
    """Short reason of a (possibly Pydantic) validation error."""
    errors = getattr(exc, "errors", None)
    if callable(errors):
        details = errors()
        if details:
            return str(details[0].get("msg", exc)).removeprefix("Value error, ")
    return str(exc).splitlines()[0]


@contextmanager
def _item_errors(key: str, item: str) -> Iterator[None]:
    """Re-raise any value error inside the block as :class:`MetadataValueError` for ``key``."""
    try:
        yield
    except MetadataValueError:
        raise
    except ValueError as exc:
        raise MetadataValueError(key, item, _first_line(exc)) from exc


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
        """Parse the ``tamga-*`` string values of a ``metadata`` map.

        Raises :class:`MetadataSyntaxError` for grammar errors and :class:`MetadataValueError`
        for invalid item values; both name the metadata key.
        """
        unknown = {k for k in metadata if k.startswith(SKILL_METADATA_PREFIX)} - TAMGA_METADATA_KEYS
        if unknown:
            raise ValueError(f"unknown {SKILL_METADATA_PREFIX}* metadata keys: {sorted(unknown)}")

        def items(key: str, *, argument: bool) -> list[MetadataItem]:
            parsed = parse_list(key, metadata.get(key, ""))
            if not argument:
                for it in parsed:
                    if it.argument is not None:
                        raise MetadataValueError(key, it.name, "this key takes no '(argument)'")
            return parsed

        def words(key: str, it: MetadataItem) -> list[str]:
            parts = (it.argument or "").split()
            if any("," in p for p in parts):
                raise MetadataValueError(key, it.name, "separate values inside '( )' with spaces, not ','")
            return parts

        requires: list[SkillRequirement] = []
        for it in items(KEY_REQUIRES, argument=True):
            with _item_errors(KEY_REQUIRES, it.name):
                requires.append(SkillRequirement(name=it.name, version=it.argument or ">=0"))
        platforms: list[PlatformMatch] = []
        for it in items(KEY_PLATFORMS, argument=True):
            with _item_errors(KEY_PLATFORMS, it.name):
                platforms.append(PlatformMatch(package=it.name, devices=words(KEY_PLATFORMS, it)))
        scripts: list[ScriptPermission] = []
        for it in items(KEY_SCRIPT_PERMISSIONS, argument=True):
            with _item_errors(KEY_SCRIPT_PERMISSIONS, it.name):
                perms = [HookPermission(p) for p in words(KEY_SCRIPT_PERMISSIONS, it)]
                scripts.append(ScriptPermission(script=it.name, permissions=perms))
        conflicts = [it.name for it in items(KEY_CONFLICTS_WITH, argument=False)]
        for name in conflicts:
            if not re.match(SKILL_NAME_PATTERN, name):
                raise MetadataValueError(KEY_CONFLICTS_WITH, name, "not a valid skill name")
        tools: list[ToolName] = []
        for it in items(KEY_RECOMMENDED_TOOLS, argument=False):
            with _item_errors(KEY_RECOMMENDED_TOOLS, it.name):
                tools.append(ToolName(it.name))
        version = metadata.get(KEY_VERSION, DEFAULT_SKILL_VERSION)
        try:
            Version(version)
        except InvalidVersion as exc:
            raise MetadataValueError(KEY_VERSION, version, "not a valid version") from exc
        return cls(
            version=version,
            requires=requires,
            conflicts_with=conflicts,
            platforms=platforms,
            recommended_tools=tools,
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
