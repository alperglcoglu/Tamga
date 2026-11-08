"""Cited register facts from data sheet detail tables: parsing, reset conflicts, read-only in the generator.

Layer: tests. The table texts are synthetic (FAKE names) but follow the layout of real ADI data sheets; the real
AD5941 counts are checked when its files are present.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tamga.core.enums import SourceKind
from tamga.core.provenance import DocumentProvenance, PdfPageRange
from tamga.core.tool_names import ToolName
from tamga.platform.datasheet_registers import read_datasheet_registers
from tamga.tools.context import ToolContext
from tests import tool_project as tp
from tests.test_tool_registers import HAVE_AD5941, call


def _prov(page: int) -> DocumentProvenance:
    return DocumentProvenance(
        source_kind=SourceKind.PDF_DATASHEET,
        file="docs/fake.pdf",
        doc_id="FAKE-SPI-DS",
        revision="A",
        pdf_pages=PdfPageRange(start=page, end=page),
    )


def chunks(*texts: str) -> list[tuple[str, str, DocumentProvenance, list[str]]]:
    return [(f"c{i}", t, _prov(i + 1), []) for i, t in enumerate(texts)]


STAT = (
    "Fake Status Register—FKSTAT Address 0x00000010, Reset: 0x0000, Name: FKSTAT "
    "Table 21. Bit Descriptions for FKSTAT Register Bits Bit Name Settings Description Reset Access "
    "[15:3] Reserved Reserved. 0x0 R 2 FKDRDY Data ready. 0x0 R 0 Not ready. 1 Ready. "
    "[1:0] FKSTATE State. 0x0 R 00 Idle. 01 Busy."
)
CTRL = (
    "Fake Control Register—FKCTRL Address 0x00000020, Reset: 0x00000011, Name: FKCTRL "
    "Table 22. Bit Descriptions for FKCTRL Register Bits Bit Name Settings Description Reset Access "
    "[31:28] FKREV Revision. 0x0 R [27:7] Reserved Reserved. 0x0 R [6:4] FKMODE Mode. 0x1 R 0 Off. 1 On. "
)
CTRL_CONTINUED = (
    "Data Sheet FAKE-SPI1 analog.com Rev. A | 9 of 20 Table 22. Bit Descriptions for FKCTRL Register (Continued) "
    "Bits Bit Name Settings Description Reset Access [3:1] Reserved Reserved. 0x0 R/W 0 FKEN Enable. 0x1 R/W"
)
GROUP = (
    "Fake Timer Registers—FKTMRx Address 0x00000040, Reset: 0xFFFF, Name: FKTMR0 "
    "Address 0x00000044, Reset: 0xFFFF, Name: FKTMR1 "
    "Table 23. Bit Descriptions for FKTMRx Registers Bits Bit Name Settings Description Reset Access "
    "[15:0] FKCOUNT[15:0] Count. 0xFFFF R/W"
)
GAP = (
    "Fake Gap Register—FKGAP Address 0x00000050, Reset: 0x0000, Name: FKGAP "
    "Table 24. Bit Descriptions for FKGAP Register Bits Bit Name Settings Description Reset Access "
    "[15:8] Reserved Reserved. 0x0 R [5:0] FKLOW Low. 0x0 R"
)
ODD = (
    "Fake Odd Register—FKODD Address 0x00000054, Reset: 0x0000, Name: FKODD "
    "Table 25. Bit Descriptions for FKODD Register Bits Bit Name Settings Description Reset Access "
    "[15:0] Count Count. 0x0 R/W1"
)


def test_complete_table_settings_lines_and_read_only() -> None:
    facts = read_datasheet_registers(chunks(STAT))
    stat = facts["FKSTAT"]
    assert stat.complete and stat.read_only
    assert [(r.name, r.bit_offset, r.bit_width, r.access) for r in stat.rows] == [
        ("Reserved", 3, 13, "R"),
        ("FKDRDY", 2, 1, "R"),  # "0 Not ready. 1 Ready." are settings, not rows 0 and 1
        ("FKSTATE", 0, 2, "R"),
    ]
    assert stat.reset_value == 0 and stat.reset_digits == 4
    assert stat.table_provenance is not None and stat.table_provenance.table == "21"


def test_continued_table_across_chunks_and_mixed_access() -> None:
    facts = read_datasheet_registers(chunks(CTRL, CTRL_CONTINUED))
    ctrl = facts["FKCTRL"]
    assert ctrl.complete and not ctrl.read_only
    assert ctrl.row_access(4, 3) is not None and ctrl.row_access(4, 3).access == "R"  # type: ignore[union-attr]
    assert ctrl.row_access(0, 1).access == "R/W"  # type: ignore[union-attr]
    assert ctrl.reset_value == 0x11 and ctrl.reset_provenance.pdf_pages == PdfPageRange(start=1, end=1)


def test_one_table_for_several_registers() -> None:
    facts = read_datasheet_registers(chunks(GROUP))
    assert {facts["FKTMR0"].address, facts["FKTMR1"].address} == {0x40, 0x44}
    assert facts["FKTMR0"].rows == facts["FKTMR1"].rows and facts["FKTMR1"].complete
    assert facts["FKTMR0"].rows[0].name == "FKCOUNT[15:0]"


def test_gaps_and_unknown_access_leave_the_table_incomplete() -> None:
    facts = read_datasheet_registers(chunks(GAP, ODD))
    assert not facts["FKGAP"].complete and not facts["FKGAP"].read_only  # bits 7:6 missing
    assert not facts["FKODD"].complete and facts["FKODD"].rows == []  # "R/W1" is not an access value


# --- tools ---------------------------------------------------------------------------------------
@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    context = tp.spi_and_mcu_context(tmp_path)
    pkg = next(d.package for d in context.packages if d.package.id == "fake_spi")
    irq_all_read = (
        "Fake IRQ Register—FKIRQ Address 0x00000014, Reset: 0x0000, Name: FKIRQ "
        "Table 26. Bit Descriptions for FKIRQ Register Bits Bit Name Settings Description Reset Access "
        "[15:2] Reserved Reserved. 0x0 R 1 FKERR Error. 0x0 R 0 FKDONE Done. 0x0 R"
    )
    context._sheets[pkg.id] = read_datasheet_registers(chunks(STAT, CTRL, CTRL_CONTINUED, irq_all_read))
    return context


def _gen(ctx: ToolContext, *registers: str) -> dict[str, Any]:
    return call(
        ctx,
        ToolName.REGISTER_GENERATE_HEADER,
        package="fake_spi",
        device=tp.SPI_DEVICE,
        registers=list(registers),
        header_name="fk_regs.h",
    )


def test_reset_conflict_is_returned_by_lookup(ctx: ToolContext) -> None:
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL", package="fake_spi")
    conflict = next(c for c in out["items"][0]["conflicts"] if c["attribute"] == "reset_value")
    assert [v["value"] for v in conflict["values"]] == ["0x10", "0x11"]
    assert conflict["values"][0]["provenance"]["file"] == "regs/fake_spi.json"
    assert conflict["values"][1]["provenance"]["pdf_pages"] == {"start": 2, "end": 2}  # CTRL is the 2nd chunk
    assert "SOURCE_CONFLICT" in [w["code"] for w in out["warnings"]]
    same = call(ctx, ToolName.REGISTER_LOOKUP, name="FKSTAT", package="fake_spi")  # 0x0 in both
    assert same["items"][0]["conflicts"] == []


def test_generator_shows_both_resets_and_no_constant(ctx: ToolContext) -> None:
    out = _gen(ctx, "FKCTRL", "FKSTAT")
    c = out["items"][0]["content"]
    assert "#define FK_FKCTRL_RESET" not in c
    assert "/* reset value of FKCTRL: sources disagree, no FK_FKCTRL_RESET constant is generated: */" in c
    assert re.search(r"/\*   0x10 \[fake_spi\.json:\d+\] \*/", c)
    assert "/*   0x11 [FAKE-SPI-DS datasheet Rev. A, PDF s. 2] */" in c
    assert "#define FK_FKSTAT_RESET 0x0UL" in c  # no conflict: constant kept
    assert any(w["code"] == "SOURCE_CONFLICT" and "FKCTRL reset value" in w["message"] for w in out["warnings"])


def test_cited_read_only_suppresses_write_code(ctx: ToolContext) -> None:
    out = _gen(ctx, "FKCTRL", "FKIRQ")
    c = out["items"][0]["content"]
    # field FKMODE: row [6:4] is R in the data sheet, the register_json states nothing for it
    assert "fk_fkctrl_set_fkmode(" not in c and "fk_fkctrl_set_fken(" in c
    assert "/* FKMODE is read-only per [FAKE-SPI-DS datasheet Rev. A, PDF s. 2, Tablo 22]: no write helper */" in c
    # register FKIRQ: read-write in register_json, every row R in the data sheet -> read-only wins
    assert "fk_fkirq_read(" in c and "fk_fkirq_write(" not in c and "fk_fkirq_w1c_fkdone(" not in c
    assert any(w["code"] == "SOURCE_CONFLICT" and "FKIRQ: access read-write" in w["message"] for w in out["warnings"])


# --- real AD5941 ---------------------------------------------------------------------------------
@pytest.mark.skipif(not HAVE_AD5941, reason="AD5941 files not present")
def test_ad5941_access_column_counts_and_id_registers() -> None:
    from tamga.tools.context import load_context
    from tests.test_tool_registers import DEMO_CONFIG

    ctx = load_context(DEMO_CONFIG)
    pkg = ctx.packages[0].package
    facts = ctx.datasheet_registers(pkg)
    unreadable = sorted(n for n, f in facts.items() if not f.complete)
    assert len(facts) == 152 and len(unreadable) == 12
    assert facts["ADIID"].read_only and facts["CHIPID"].read_only
    assert facts["ADIID"].table_provenance is not None and facts["ADIID"].table_provenance.table == "12"
    lookup = call(ctx, ToolName.REGISTER_LOOKUP, name="ADIID")
    conflict = next(c for c in lookup["items"][0]["conflicts"] if c["attribute"] == "reset_value")
    assert [v["value"] for v in conflict["values"]] == ["0x0", "0x4144"]
    assert conflict["values"][1]["provenance"]["printed_pages"]["start"] == "28"
