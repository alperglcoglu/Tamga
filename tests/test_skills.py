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
    SkillFrontmatter,
    TamgaSkillMetadata,
    split_list,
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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", []),
        ("a, b ,c", ["a", "b", "c"]),
        ("x (>=1.0,<2.0), y", ["x (>=1.0,<2.0)", "y"]),
    ],
)
def test_split_list(value: str, expected: list[str]) -> None:
    assert split_list(value) == expected


@pytest.mark.parametrize("value", ["a,,b", "a (b", "a b)", "a,"])
def test_split_list_rejects_malformed(value: str) -> None:
    with pytest.raises(ValueError):
        split_list(value)
