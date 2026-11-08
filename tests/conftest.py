"""Shared pytest fixtures: one initialized fake package per session, copied for mutating tests.

Layer: tests. Building the fake package (PDF generation, init, indexing) once keeps the suite
fast; tests that change files get their own copy through ``fresh_fake_package``.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tamga.core.exit_codes import ExitCode
from tamga.platform.build import Package, load_package
from tests.fake_package import init_fake_package, write_fake_package


@pytest.fixture(scope="session")
def fake_package_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An initialized fake package (do not modify; use ``fresh_fake_package``)."""
    root = write_fake_package(tmp_path_factory.mktemp("pkgs") / "fake_afe")
    outcome = init_fake_package(root)
    assert outcome.exit_code is ExitCode.OK, outcome.report
    return root


@pytest.fixture(scope="session")
def fake_package(fake_package_root: Path) -> Package:
    """The loaded fake package."""
    return load_package(fake_package_root)


@pytest.fixture
def fresh_fake_package(fake_package_root: Path, tmp_path: Path) -> Iterator[Path]:
    """A private copy of the initialized fake package."""
    dst = tmp_path / "fake_afe"
    shutil.copytree(fake_package_root, dst)
    yield dst
