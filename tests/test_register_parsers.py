"""Register source parsers: ADI header, CMSIS header, SVD, register_json; macro evaluation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.identifiers import AliasRule
from tamga.core.parsers import ParseContext, RegisterSourceParser
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, LineRange
from tamga.core.registers import AddressKind, ModifiedWriteValues, ReadAction, RegisterAccess
from tamga.sources.registers.adi_header import AdiBitpBitmHeaderParser
from tamga.sources.registers.c_macros import eval_int, scan_banners, scan_macros
from tamga.sources.registers.cmsis_header import CmsisHeaderParser
from tamga.sources.registers.register_json import RegisterJsonParser
from tamga.sources.registers.svd import SvdParser

FIX = Path(__file__).parent / "fixtures"


def ctx(rel: str, device: str = "FAKE-AFE1") -> ParseContext:
    return ParseContext(package_id="fake", device_id=device, source_hash="cd" * 32, relative_path=rel)


def line_of(path: Path, needle: str) -> int:
    return next(i for i, ln in enumerate(path.read_text().splitlines(), start=1) if needle in ln)


@pytest.mark.parametrize(
    ("expr", "known", "value"),
    [
        ("0x00002000", {}, 0x2000),
        ("(0x3UL << 8)", {}, 0x300),
        ("(FKBASE + 0x0400UL)", {"FKBASE": 0x4C000000}, 0x4C000400),
        ("((uint32_t)0x10U)", {}, 0x10),
        ("(~0x1U & 0xF)", {}, 0xE),
        ("UNKNOWN_MACRO", {}, None),
        ('"text"', {}, None),
        ("(1 << 999)", {}, None),
    ],
)
def test_eval_int(expr: str, known: dict[str, int], value: int | None) -> None:
    assert eval_int(expr, known) == value


def test_macro_scanner_continuations_comments_and_banners() -> None:
    text = (
        "/* =====\n   BLK\n   ===== */\n#define A 0x1 /* first */\n"
        "#define B \\\n  (A + 1) // second\n#define F(x) (x)\n"
    )
    macros = scan_macros(text)
    assert [(m.name, m.value, m.comment, m.line, m.end_line, m.function_like) for m in macros] == [
        ("A", "0x1", "first", 4, 4, False),
        ("B", "(A + 1)", "second", 5, 6, False),
        ("F", "(x)", "", 7, 7, True),
    ]
    assert [(b.title, b.line) for b in scan_banners(text)] == [("BLK", 2)]


def test_adi_header_parser() -> None:
    path = FIX / "fake_afe.h"
    parser = AdiBitpBitmHeaderParser()
    assert isinstance(parser, RegisterSourceParser)
    assert parser.can_parse(path) == pytest.approx(0.9)
    assert CmsisHeaderParser().can_parse(path) == 0.0
    result = parser.parse(path, ctx("headers/fake_afe.h"))
    regs = {r.name: r for r in result.registers}
    assert set(regs) == {"FKAFECON", "FKADCCON", "FKSEQ_TRIGSEL", "FKLPDAC", "FKLPDAC0", "FKLPDAC1", "FKGP0CON"}
    con = regs["FKAFECON"]
    assert (con.block, con.address.kind, con.address.value, con.reset_value) == (
        "FKAFE",
        AddressKind.ABSOLUTE,
        0x2000,
        0x80000,
    )
    assert con.data_width_bits is None  # the header states no width
    assert con.description == "Fake AFE Configuration"
    assert isinstance(con.provenance, DocumentProvenance)
    assert con.provenance.lines == LineRange(
        start=line_of(path, "REG_FKAFE_FKAFECON_RESET"), end=line_of(path, "REG_FKAFE_FKAFECON ")
    )
    fields = {f.name: f for f in con.fields}
    assert {n: (f.bit_offset, f.bit_width) for n, f in fields.items()} == {
        "FKTIAEN": (11, 1),
        "FKADCEN": (7, 1),
        "FKDACEN": (6, 1),
    }
    dac = fields["FKDACEN"]
    assert [(v.name, v.value) for v in dac.enumerated_values] == [("DACOFF", 0), ("DACON", 1)]
    assert isinstance(dac.provenance, DerivedProvenance)
    assert {p.lines.start for p in dac.provenance.based_on if isinstance(p, DocumentProvenance) and p.lines} == {
        line_of(path, "BITP_FKAFE_FKAFECON_FKDACEN"),
        line_of(path, "BITM_FKAFE_FKAFECON_FKDACEN"),
        line_of(path, "ENUM_FKAFE_FKAFECON_DACOFF"),
        line_of(path, "ENUM_FKAFE_FKAFECON_DACON"),
    }
    assert (regs["FKADCCON"].fields[0].name, regs["FKADCCON"].fields[0].bit_width) == ("FKMUXSELP", 6)
    assert regs["FKSEQ_TRIGSEL"].fields[0].name == "FKSRC"  # register name containing '_'
    reasons = {u.excerpt.split()[1]: u.reason for u in result.unrecognized}
    assert "without a matching register" in reasons["BITP_FKAFE_FKGHOST_FKBIT"]
    assert "not a contiguous" in reasons["BITM_FKAFE_FKADCCON_FKBROKEN"]
    assert "does not follow" in reasons["FAKE_LIBRARY_CONSTANT"]
    assert reasons["FAKE_FN"] == "function-like macro"
    assert result.detected_sub_format is SourceSubFormat.ADI_BITP_BITM
    # prefixes are proposals with the line of the block's first REG_ macro, never rules by themselves
    assert [(c.prefix, c.provenance.lines.start) for c in result.prefix_candidates] == [  # type: ignore[union-attr]
        ("REG_FKAFE_", line_of(path, "REG_FKAFE_FKAFECON_RESET") + 1),
        ("REG_FKGPIO_", line_of(path, "REG_FKGPIO_FKGP0CON ")),
    ]
    assert [b.name for b in result.blocks] == ["FKAFE", "FKGPIO"]
    assert [(c.name, c.value.value) for c in result.command_codes] == [
        ("SETADDR", 0x11),
        ("READREG", 0x12),
        ("WRITEREG", 0x13),
    ]
    cmd_prov = result.command_codes[0].value.provenance
    assert isinstance(cmd_prov, DocumentProvenance) and cmd_prov.lines is not None
    assert cmd_prov.lines.start == line_of(path, "SPICMD_SETADDR")


def test_cmsis_header_parser() -> None:
    path = FIX / "fake_cmsis.h"
    parser = CmsisHeaderParser()
    assert parser.can_parse(path) == pytest.approx(0.9)
    assert AdiBitpBitmHeaderParser().can_parse(path) == 0.0
    result = parser.parse(path, ctx("headers/fake_cmsis.h", "FAKEMCU1"))
    regs = {r.name: r for r in result.registers}
    tim2 = {n: r for n, r in regs.items() if n.startswith("FKTIM2_")}
    assert {n: (hex(r.address.value), r.data_width_bits, r.access) for n, r in tim2.items()} == {
        "FKTIM2_FKCR1": ("0x4c000400", 32, RegisterAccess.READ_WRITE),
        "FKTIM2_FKCR2": ("0x4c000404", 16, RegisterAccess.READ_WRITE),
        "FKTIM2_FKSR": ("0x4c000408", 32, RegisterAccess.READ_ONLY),
        "FKTIM2_FKCCR": ("0x4c00040c", 32, RegisterAccess.READ_WRITE),
        "FKTIM2_FKDR": ("0x4c000418", 32, RegisterAccess.WRITE_ONLY),
    }
    assert (tim2["FKTIM2_FKCCR"].dim, tim2["FKTIM2_FKCCR"].dim_increment) == (3, 4)
    assert regs["FKTIM3_FKCR1"].address.value == 0x4C000800
    assert {f.name: (f.bit_offset, f.bit_width) for f in tim2["FKTIM2_FKCR1"].fields} == {
        "FKCEN": (0, 1),
        "FKCKD": (8, 2),
    }
    assert isinstance(tim2["FKTIM2_FKCR1"].provenance, DerivedProvenance)
    port = regs["FKPORT_FKODR"]  # a type without instances gives offset registers
    assert (port.address.kind, port.address.base_block, port.address.value) == (AddressKind.OFFSET, "FKPORT", 0)
    assert any("comment says offset 0x04" in u.reason for u in result.unrecognized)
    assert [b.name for b in result.blocks] == ["FKTIM2", "FKTIM3"]
    assert result.prefix_candidates == [] and result.command_codes == []


def test_svd_parser_derived_dim_cluster_and_aliases() -> None:
    path = FIX / "fake_mcu.svd"
    parser = SvdParser()
    assert parser.can_parse(path) == pytest.approx(0.95)
    result = parser.parse(path, ctx("svd/fake_mcu.svd", "FAKEMCU1"))
    regs = {(r.block, r.name): r for r in result.registers}
    ctrl = regs[("FKTIM1", "FKCTRL")]
    assert (ctrl.address.value, ctrl.data_width_bits, ctrl.reset_value) == (0x4A000000, 32, 0x10)
    fields = {f.name: f for f in ctrl.fields}
    assert fields["FKFLAG"].modified_write_values is ModifiedWriteValues.ONE_TO_CLEAR
    assert fields["FKFLAG"].read_action is ReadAction.CLEAR
    assert [e.name for e in fields["FKEN"].enumerated_values] == ["OFF", "ON"]
    assert isinstance(ctrl.provenance, DocumentProvenance) and ctrl.provenance.svd_path == "FKTIM1/FKCTRL"
    assert [regs[("FKTIM1", f"FKCCR{i}")].address.value for i in range(3)] == [0x4A000010, 0x4A000014, 0x4A000018]
    assert regs[("FKTIM1", "FKCCR1")].access is RegisterAccess.READ_ONLY
    assert regs[("FKTIM1", "FKCCR1")].reset_mask == 0xFFFF  # inherited mask limited to the 16-bit size
    cfg = regs[("FKTIM1", "FKCH_FKCHCFG")]
    assert (cfg.cluster, cfg.address.value) == ("FKCH", 0x4A000040)
    derived = regs[("FKTIM2", "FKCTRL")]
    assert derived.address.value == 0x4A000400
    assert isinstance(derived.provenance, DerivedProvenance)
    assert {p.svd_path for p in derived.provenance.based_on if isinstance(p, DocumentProvenance)} == {
        "FKTIM2",
        "FKTIM1/FKCTRL",
    }
    assert [(a.alias, a.canonical, a.rule) for a in result.aliases] == [
        (f"FKCCR[{i}]", f"FKCCR{i}", AliasRule.SVD_DIM_EXPANSION) for i in range(3)
    ]


def register_json_doc(address: int = 0x2004) -> dict[str, object]:
    return {
        "schema_version": "1",
        "device_id": "FAKE-AFE1",
        "registers": [
            {
                "name": "FKAFECON",
                "block": "FKAFE",
                "address": address,
                "address_kind": "device_register",
                "data_width_bits": 32,
                "fields": [{"name": "FKDACEN", "bit_offset": 6, "bit_width": 1}],
                "datasheet": {"doc_id": "FAKE-DS-0042", "revision": "B", "printed_page": "7", "table": "11"},
            }
        ],
    }


def test_register_json_parser(tmp_path: Path) -> None:
    path = tmp_path / "regs.json"
    path.write_text(json.dumps(register_json_doc(), indent=2), encoding="utf-8")
    parser = RegisterJsonParser()
    assert parser.can_parse(path) == pytest.approx(0.95)
    result = parser.parse(path, ctx("headers/regs.json"))
    reg = result.registers[0]
    assert (reg.name, reg.address.kind, reg.address.value, reg.data_width_bits) == (
        "FKAFECON",
        AddressKind.DEVICE_REGISTER,
        0x2004,
        32,
    )
    assert isinstance(reg.provenance, DocumentProvenance)
    assert reg.provenance.source_kind is SourceKind.REGISTER_JSON
    assert reg.provenance.lines == LineRange(start=line_of(path, '"FKAFECON"'), end=line_of(path, '"FKAFECON"'))
    assert (reg.provenance.doc_id, reg.provenance.revision, reg.provenance.table) == ("FAKE-DS-0042", "B", "11")


def test_register_json_rejects_missing_citation_and_wrong_device(tmp_path: Path) -> None:
    doc = register_json_doc()
    del doc["registers"][0]["datasheet"]  # type: ignore[index]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="datasheet"):
        RegisterJsonParser().parse(path, ctx("headers/bad.json"))
    good = tmp_path / "good.json"
    good.write_text(json.dumps(register_json_doc()), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match device"):
        RegisterJsonParser().parse(good, ctx("headers/good.json", device="OTHER"))
    assert RegisterJsonParser().can_parse(FIX / "fake_afe.h") == 0.0
