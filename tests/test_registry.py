"""Tests of plugin discovery: directory scan, protocol check and best-parser choice."""

from __future__ import annotations

from pathlib import Path

import pytest

from tamga.constants import DIRECTORY_PLUGIN_ATTRIBUTE
from tamga.core.enums import SourceKind
from tamga.core.registry import best_parser, document_parser_registry, register_parser_registry

PLUGIN_SOURCE = f'''
"""Fake register parser plugin."""
from pathlib import Path
from tamga.core.enums import SourceKind
from tamga.core.parsers import RegisterParseResult


class FakeHeaderParser:
    parser_id = "fake_header"
    source_kinds = frozenset({{SourceKind.C_HEADER}})

    def can_parse(self, path: Path) -> float:
        return 0.9 if path.suffix == ".h" else 0.0

    def parse(self, path, context):
        return RegisterParseResult()


class FakeLowParser(FakeHeaderParser):
    parser_id = "fake_low"

    def can_parse(self, path: Path) -> float:
        return 0.2


{DIRECTORY_PLUGIN_ATTRIBUTE} = [FakeHeaderParser, FakeLowParser()]
'''


def test_directory_scan_registers_plugins(tmp_path: Path) -> None:
    (tmp_path / "fake_plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    reg = register_parser_registry()
    assert reg.discover_directory(tmp_path) == 2
    assert reg.ids() == ["fake_header", "fake_low"]
    best = best_parser(reg.all(), Path("x.h"))
    assert best is not None and best[0].parser_id == "fake_header"
    other = best_parser(reg.all(), Path("x.svd"))
    assert other is not None and other[0].parser_id == "fake_low"


def test_registries_are_separate_and_type_checked(tmp_path: Path) -> None:
    (tmp_path / "fake_plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    docs = document_parser_registry()
    with pytest.raises(TypeError):
        docs.discover_directory(tmp_path)  # register parsers claim structural kinds only


def test_entry_point_discovery_finds_exactly_the_builtin_parsers() -> None:
    reg = register_parser_registry()
    assert reg.discover_entry_points() == 4
    assert sorted(reg.ids()) == ["c_header.adi_bitp_bitm", "c_header.cmsis", "register_json", "svd"]
    assert all(SourceKind(k).is_structural for p in reg.all() for k in p.source_kinds)
    docs = document_parser_registry()
    assert docs.discover_entry_points() == 1 and docs.ids() == ["pdf"]
    assert all(SourceKind(k).is_pdf for p in docs.all() for k in p.source_kinds)


def test_object_without_protocol_rejected() -> None:
    with pytest.raises(TypeError):
        register_parser_registry().register("x", object())


def test_duplicate_id_rejected(tmp_path: Path) -> None:
    (tmp_path / "fake_plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    reg = register_parser_registry()
    reg.discover_directory(tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        reg.discover_directory(tmp_path)


def test_document_parser_must_claim_pdf_kinds() -> None:
    from tamga.core.enums import SourceKind

    class FakePdfParser:
        parser_id = "fake_pdf"
        source_kinds = frozenset({SourceKind.PDF_DATASHEET})

        def can_parse(self, path: Path) -> float:
            return 1.0

        def parse(self, path: Path, identifiers: object, context: object) -> object:
            return None

    reg = document_parser_registry()
    reg.register("fake_pdf", FakePdfParser())
    assert reg.ids() == ["fake_pdf"]
    with pytest.raises(TypeError):
        register_parser_registry().register("fake_pdf", FakePdfParser())
