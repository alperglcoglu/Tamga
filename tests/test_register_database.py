"""MergedRegisterDatabase: multi-source merge, SOURCE_CONFLICT records, identity-only lookup."""

from __future__ import annotations

import json
from pathlib import Path

from tamga.core.enums import RecognitionMethod, SourceKind
from tamga.core.identifiers import IdentifierRules
from tamga.core.parsers import ParseContext
from tamga.core.platform_package import SourceEntry
from tamga.core.registers import RegisterDatabase
from tamga.sources.registers.adi_header import AdiBitpBitmHeaderParser
from tamga.sources.registers.database import MergedRegisterDatabase
from tamga.sources.registers.register_json import RegisterJsonParser
from tamga.sources.registers.svd import SvdParser
from tests.test_register_parsers import FIX, register_json_doc

RULES = IdentifierRules(vendor_prefixes=("REG_FKAFE_",))


def entry(path: str, kind: SourceKind) -> SourceEntry:
    return SourceEntry(path=Path(path), sha256="cd" * 32, kind=kind, recognition=RecognitionMethod.PARSER_SCORE)


def ctx(rel: str) -> ParseContext:
    return ParseContext(package_id="fake", device_id="FAKE-AFE1", source_hash="cd" * 32, relative_path=rel)


def header_db() -> MergedRegisterDatabase:
    db = MergedRegisterDatabase()
    db.set_rules("fake", RULES)
    result, hints = AdiBitpBitmHeaderParser().parse_with_hints(FIX / "fake_afe.h", ctx("headers/fake_afe.h"))
    relabel = [
        r.model_copy(update={"address": r.address.model_copy(update={"kind": "device_register"})})
        for r in result.registers
    ]
    db.add_source(
        "fake", entry("headers/fake_afe.h", SourceKind.C_HEADER), relabel, hints.aliases, [b.name for b in hints.blocks]
    )
    return db


def add_json(db: MergedRegisterDatabase, tmp_path: Path, address: int) -> None:
    path = tmp_path / "regs.json"
    path.write_text(json.dumps(register_json_doc(address), indent=2), encoding="utf-8")
    regs = RegisterJsonParser().parse(path, ctx("headers/regs.json")).registers
    db.add_source("fake", entry("headers/regs.json", SourceKind.REGISTER_JSON), regs)


def test_protocol_and_vocabulary() -> None:
    db = header_db()
    assert isinstance(db, RegisterDatabase)
    vocab = db.identifier_vocabulary("fake")
    assert {"FKAFECON", "FKSEQ_TRIGSEL", "FKDACEN", "FKAFE", "FKGPIO"} <= vocab.names
    assert vocab.rules == RULES


def test_lookup_identity_only() -> None:
    db = header_db()
    assert [r.name for r in db.lookup("FKAFECON").registers] == ["FKAFECON"]
    assert [r.name for r in db.lookup("reg_fkafe.fkafecon").registers] == ["FKAFECON"]  # prefix stripped
    assert db.lookup("FKLPDAC1").registers[0].name == "FKLPDAC1"
    assert db.lookup("FKLPDAC2").registers == []  # index never dropped
    assert db.lookup("TRIGSEL").registers == []  # a partial match is not the register


def test_agreeing_sources_do_not_conflict(tmp_path: Path) -> None:
    db = header_db()
    add_json(db, tmp_path, 0x2000)
    result = db.lookup("FKAFECON")
    assert len(result.registers) == 2  # one definition per source, nothing merged away
    assert result.conflicts == [] and db.conflicts() == []


def test_disagreeing_sources_record_a_conflict(tmp_path: Path) -> None:
    db = header_db()
    add_json(db, tmp_path, 0x2004)
    conflicts = db.conflicts()
    assert [(c.key.name, c.attribute, [v.value for v in c.values]) for c in conflicts] == [
        ("FKAFECON", "address.value", ["0x2000", "0x2004"])
    ]
    files = [v.provenance.file for v in conflicts[0].values]  # type: ignore[union-attr]
    assert files == ["headers/fake_afe.h", "headers/regs.json"]
    assert db.lookup("FKAFECON").conflicts == conflicts


def test_svd_aliases_are_exposed() -> None:
    db = MergedRegisterDatabase()
    result, hints = SvdParser().parse_with_hints(FIX / "fake_mcu.svd", ctx("svd/fake_mcu.svd"))
    db.add_source("fake", entry("svd/fake_mcu.svd", SourceKind.SVD), result.registers, hints.aliases)
    assert [a.alias for a in db.aliases("fake")] == ["FKCCR[0]", "FKCCR[1]", "FKCCR[2]"]
    assert {r.name for r in db.lookup("FKCCR[1]").registers} == {"FKCCR1"}  # source-defined alias
    assert db.identifier_vocabulary("fake").aliases == tuple(db.aliases("fake"))
