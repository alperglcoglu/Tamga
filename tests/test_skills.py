"""Tests of the SKILL.md frontmatter schema: Tamga keys under ``metadata`` (loader out of scope)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tamga.constants import SKILL_METADATA_PREFIX
from tamga.core.hooks import HookPermission
from tamga.core.skills import (
    TAMGA_METADATA_KEYS,
    MetadataSyntaxError,
    MetadataValueError,
    SkillFrontmatter,
    TamgaSkillMetadata,
    parse_list,
)
from tamga.core.tool_names import ToolName

FRONTMATTER = """
name: fake-ic-driver
description: Write a platform-independent driver for the fake IC using the port API.
license: Proprietary
metadata:
  author: someone-else            # non-Tamga key, kept untouched
  tamga-version: "0.2.0"
  tamga-requires: "c-style (>=1.0,<2.0), base-rules"
  tamga-conflicts-with: "legacy-fake-driver"
  tamga-platforms: "fake_ic (FAKE-IC FAKE-IC2), other_pkg"
  tamga-recommended-tools: "register_lookup, compile_check"
  tamga-script-permissions: "scripts/check.py (read_workspace run_subprocess), scripts/fmt.py"
"""


def _data() -> dict[str, Any]:
    data = yaml.safe_load(FRONTMATTER)
    assert isinstance(data, dict)
    return data


def _load(**metadata: str) -> SkillFrontmatter:
    data = _data()
    data["metadata"].update(metadata)
    return SkillFrontmatter.model_validate(data)


def test_valid_frontmatter_parses_tamga_metadata() -> None:
    fm = SkillFrontmatter.model_validate(_data())
    t = fm.tamga
    assert t.version == "0.2.0"
    assert [(r.name, r.version) for r in t.requires] == [("c-style", ">=1.0,<2.0"), ("base-rules", ">=0")]
    assert t.conflicts_with == ["legacy-fake-driver"]
    assert [(p.package, p.devices) for p in t.platforms] == [("fake_ic", ["FAKE-IC", "FAKE-IC2"]), ("other_pkg", [])]
    assert t.recommended_tools == [ToolName.REGISTER_LOOKUP, ToolName.COMPILE_CHECK]
    assert t.script_permissions[0].permissions == [HookPermission.READ_WORKSPACE, HookPermission.RUN_SUBPROCESS]
    assert t.script_permissions[1].permissions == []
    assert fm.metadata["author"] == "someone-else"


def test_keys_use_the_product_prefix() -> None:
    assert all(k.startswith(SKILL_METADATA_PREFIX) for k in TAMGA_METADATA_KEYS)


def test_defaults_without_tamga_metadata() -> None:
    fm = SkillFrontmatter.model_validate({"name": "plain", "description": "A plain skill."})
    assert fm.tamga == TamgaSkillMetadata()


def test_roundtrip_to_metadata() -> None:
    t = SkillFrontmatter.model_validate(_data()).tamga
    assert TamgaSkillMetadata.from_metadata(t.to_metadata()) == t
    assert all(isinstance(v, str) for v in t.to_metadata().values())


def test_extensions_at_top_level_are_rejected() -> None:
    data = _data()
    data["version"] = "0.2.0"
    with pytest.raises(ValidationError):
        SkillFrontmatter.model_validate(data)


@pytest.mark.parametrize("value", [["register_lookup"], 3, True])
def test_metadata_values_must_be_strings(value: object) -> None:
    data = _data()
    data["metadata"]["tamga-recommended-tools"] = value
    with pytest.raises(ValidationError):
        SkillFrontmatter.model_validate(data)


def test_unknown_tamga_key_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown"):
        _load(**{"tamga-colour": "blue"})


@pytest.mark.parametrize("name", ["Fake", "fake_ic", "-fake", "x" * 65])
def test_invalid_names(name: str) -> None:
    data = _data()
    data["name"] = name
    with pytest.raises(ValidationError):
        SkillFrontmatter.model_validate(data)


def test_unknown_tool_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(**{"tamga-recommended-tools": "guess_register"})


def test_script_outside_scripts_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(**{"tamga-script-permissions": "../evil.py (network)"})


def test_invalid_version_and_range_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(**{"tamga-version": "not-a-version"})
    with pytest.raises(ValidationError):
        _load(**{"tamga-requires": "c-style (soon)"})


def test_conflict_must_be_explicit_and_consistent() -> None:
    with pytest.raises(ValidationError, match="itself"):
        _load(**{"tamga-conflicts-with": "fake-ic-driver"})
    with pytest.raises(ValidationError, match="both required and conflicting"):
        _load(**{"tamga-conflicts-with": "c-style"})


def test_all_standard_frontmatter_keys_are_accepted() -> None:
    data = {
        "name": "fake-skill",
        "description": "Uses every standard Agent Skills frontmatter key.",
        "license": "Apache-2.0",
        "compatibility": "Requires a C99 host compiler.",
        "metadata": {"author": "someone-else", "tamga-version": "1.2.3"},
        "allowed-tools": "Bash(gcc:*) Read",
    }
    fm = SkillFrontmatter.model_validate(data)
    assert fm.name == "fake-skill"
    assert fm.license == "Apache-2.0"
    assert fm.compatibility == "Requires a C99 host compiler."
    assert fm.allowed_tools == "Bash(gcc:*) Read"
    assert fm.metadata == {"author": "someone-else", "tamga-version": "1.2.3"}
    assert fm.tamga.version == "1.2.3"
    assert set(fm.model_dump(by_alias=True)) == set(data)


def test_compatibility_length_limit() -> None:
    with pytest.raises(ValidationError):
        SkillFrontmatter.model_validate({"name": "x", "description": "d", "compatibility": "c" * 501})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", []),
        ("   ", []),
        ("a", [("a", None)]),
        ("a, b ,c", [("a", None), ("b", None), ("c", None)]),
        ("x (>=1.0,<2.0), y", [("x", ">=1.0,<2.0"), ("y", None)]),
        ("x(>=1.0)", [("x", ">=1.0")]),
        ("  pkg   (  DEV-A   DEV-B )  ", [("pkg", "DEV-A   DEV-B")]),
    ],
)
def test_parse_list_valid(value: str, expected: list[tuple[str, str | None]]) -> None:
    assert [(i.name, i.argument) for i in parse_list("tamga-requires", value)] == expected


@pytest.mark.parametrize(
    ("value", "column", "problem"),
    [
        ("c-style (>=1.0", 9, "unclosed parenthesis"),
        ("a (b", 3, "unclosed parenthesis"),
        ("a (b (c))", 6, "nested parenthesis"),
        ("a b)", 4, "')' without matching '('"),
        ("a,,b", 3, "empty item"),
        (",a", 1, "empty item"),
        ("a,", 2, "empty item"),
        ("a, ,b", 3, "empty item"),
        ("c style", 3, "whitespace inside a name"),
        ("a (b) c", 7, "unexpected text after ')'"),
        ("a ()", 3, "empty argument"),
        ("a (   )", 3, "empty argument"),
        ("(x)", 1, "missing name before '('"),
        ("a,\tb", 3, "tab or line break"),
        ("a\nb", 2, "tab or line break"),
    ],
)
def test_syntax_errors_name_key_column_and_problem(value: str, column: int, problem: str) -> None:
    with pytest.raises(MetadataSyntaxError) as info:
        parse_list("tamga-requires", value)
    err = info.value
    assert (err.key, err.column) == ("tamga-requires", column)
    assert problem in err.problem
    assert "'tamga-requires'" in str(err) and f"column {column}" in str(err)


@pytest.mark.parametrize(
    "key",
    [
        "tamga-requires",
        "tamga-conflicts-with",
        "tamga-platforms",
        "tamga-recommended-tools",
        "tamga-script-permissions",
    ],
)
def test_frontmatter_syntax_error_reports_the_key(key: str) -> None:
    with pytest.raises(ValidationError) as info:
        _load(**{key: "first (unclosed"})
    message = str(info.value)
    assert f"metadata key '{key}'" in message
    assert "unclosed parenthesis" in message


@pytest.mark.parametrize(
    ("key", "value", "problem"),
    [
        ("tamga-recommended-tools", "register_lookup, guess_register", "guess_register"),
        ("tamga-recommended-tools", "register_lookup (fast)", "takes no '(argument)'"),
        ("tamga-conflicts-with", "Legacy_Driver", "not a valid skill name"),
        ("tamga-requires", "c-style (soon)", "invalid version range"),
        ("tamga-platforms", "fake_ic (FAKE-IC, FAKE-IC2)", "spaces, not ','"),
        ("tamga-script-permissions", "scripts/a.py (teleport)", "teleport"),
        ("tamga-version", "not-a-version", "not a valid version"),
    ],
)
def test_value_errors_name_key_item_and_problem(key: str, value: str, problem: str) -> None:
    with pytest.raises(ValidationError) as info:
        _load(**{key: value})
    message = str(info.value)
    assert f"metadata key '{key}'" in message
    assert problem in message


def test_metadata_errors_are_value_errors() -> None:
    assert issubclass(MetadataSyntaxError, ValueError)
    assert issubclass(MetadataValueError, ValueError)
