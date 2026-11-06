"""Tests of the SKILL.md frontmatter schema (loader is out of scope)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tamga.core.skills import SkillFrontmatter

FRONTMATTER = """
name: fake-ic-driver
description: Write a platform-independent driver for the fake IC using the port API.
version: 0.2.0
requires:
  - name: c-style
    version: ">=1.0"
conflicts_with: [legacy-fake-driver]
platforms:
  - package: fake_ic
    devices: [FAKE-IC]
recommended_tools: [register_lookup, compile_check]
script_permissions:
  - script: scripts/check.py
    permissions: [read_workspace]
"""


def _load(**overrides: Any) -> SkillFrontmatter:
    data = yaml.safe_load(FRONTMATTER)
    data.update(overrides)
    return SkillFrontmatter.model_validate(data)


def test_valid_frontmatter() -> None:
    fm = _load()
    assert fm.platforms[0].devices == ["FAKE-IC"]


@pytest.mark.parametrize("name", ["Fake", "fake_ic", "-fake", "x" * 65])
def test_invalid_names(name: str) -> None:
    with pytest.raises(ValidationError):
        _load(name=name)


def test_unknown_tool_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(recommended_tools=["guess_register"])


def test_script_outside_scripts_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(script_permissions=[{"script": "../evil.py", "permissions": []}])


def test_conflict_must_be_explicit_and_consistent() -> None:
    with pytest.raises(ValidationError):
        _load(conflicts_with=["fake-ic-driver"])
    with pytest.raises(ValidationError):
        _load(conflicts_with=["c-style"])
