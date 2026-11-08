"""register_lookup and register_generate_header on synthetic packages and on the real AD5941 header.

Layer: tests. The real-header tests read ``platforms/ad5941`` (header and vendor code are kept out of git,
see its README) and run when those files are present; the expected addresses and masks are read from the
header text itself, independently of the parser.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from tamga.core.tool_names import ToolName
from tamga.tools import models as m
from tamga.tools.context import ToolContext, load_context
from tamga.tools.server import run_tool
from tests import tool_project as tp

REPO = Path(__file__).resolve().parents[1]
AD5941 = REPO / "platforms" / "ad5941"
AD5941_HEADER = AD5941 / "headers" / "ad5940.h"
DEMO_CONFIG = REPO / "examples" / "ad5941_demo" / "tamga.yaml"
HAVE_AD5941 = AD5941_HEADER.is_file() and (AD5941 / ".index" / "search.sqlite").is_file()
HAVE_ARM = shutil.which("arm-none-eabi-gcc") is not None
HAVE_GCC = shutil.which("gcc") is not None

MODELS: dict[ToolName, Any] = {
    ToolName.PLATFORM_INFO: m.PlatformInfoInput,
    ToolName.REGISTER_LOOKUP: m.RegisterLookupInput,
    ToolName.REGISTER_GENERATE_HEADER: m.RegisterGenerateHeaderInput,
    ToolName.DOC_SEARCH: m.DocSearchInput,
    ToolName.COMPILE_CHECK: m.CompileCheckInput,
    ToolName.STATIC_ANALYZE: m.StaticAnalyzeInput,
}


def call(ctx: ToolContext, tool: ToolName, **kwargs: Any) -> dict[str, Any]:
    """Run a tool and return its structured payload."""
    result = run_tool(ctx, tool, MODELS[tool].model_validate(kwargs))
    payload = result.structured_content
    assert isinstance(payload, dict)
    return dict(payload)


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    return tp.spi_and_mcu_context(tmp_path)


# --- register_lookup ----------------------------------------------------------------------------
def test_lookup_returns_sourced_facts_and_access_model(ctx: ToolContext) -> None:
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="fkctrl", package="fake_spi")
    assert out["status"] == "ok" and out["confidence"] == "exact"
    item = out["items"][0]
    assert item["match_tier"] == "normalized_identifier"
    d = item["definition"]
    assert (d["address"]["value"], d["address"]["kind"], d["access"], d["reset_value"]) == (
        0x20,
        "device_register",
        "read-write",
        0x10,
    )
    assert [(f["name"], f["bit_offset"], f["bit_width"]) for f in d["fields"]] == [
        ("FKEN", 0, 1),
        ("FKMODE", 4, 3),
        ("FKREV", 28, 4),
    ]
    assert item["access_model"]["value"] == "spi" and item["access_model"]["provenance"]["origin"] == "user_input"
    assert item["data_width"]["value"] == 32
    assert item["provenance"]["file"] == "regs/fake_spi.json" and item["provenance"]["lines"]["start"] >= 1


def test_lookup_without_width_warns_fact_missing(ctx: ToolContext) -> None:
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKNOWID", package="fake_spi")
    assert out["status"] == "ok"
    assert out["items"][0]["data_width"] is None
    assert [w["code"] for w in out["warnings"]] == ["FACT_MISSING"]


def test_missing_register_is_not_answered_with_another(ctx: ToolContext) -> None:
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL_EXT", package="fake_spi")
    assert out["status"] == "error" and out["items"] == []
    err = out["error"]
    assert err["code"] == "REGISTER_NOT_FOUND"
    assert "doc_search" in err["hint"] and err["details"]["suggested_tool"] == "doc_search"
    assert err["details"]["closest_candidates"] == [{"name": "FKCTRL", "match_kind": "partial_reverse"}]
    numbered = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL2", package="fake_spi")  # rule 3: never FKCTRL
    assert numbered["error"]["details"]["closest_candidates"] == []


def test_svd_dim_alias_and_derived_from(ctx: ToolContext) -> None:
    dim = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCCR[1]", package="fake_mcu")
    regs = {(i["definition"]["block"], i["definition"]["name"]): i for i in dim["items"]}
    tim1 = regs[("FKTIM1", "FKCCR1")]
    assert tim1["match_kind"] == "alias"
    assert tim1["definition"]["address"]["value"] == 0x4A000014  # base 0x4A000000 + 0x10 + 1 × 4
    assert tim1["definition"]["access"] == "read-only" and tim1["data_width"]["value"] == 16
    assert tim1["provenance"]["svd_path"] == "FKTIM1/FKCCR1"
    derived = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL", package="fake_mcu", block="FKTIM2")
    item = derived["items"][0]
    assert item["definition"]["address"]["value"] == 0x4A000400  # FKTIM2 base + offset 0
    assert item["provenance"]["origin"] == "derived" and "derivedFrom FKTIM1" in item["provenance"]["rule"]
    assert item["access_model"]["value"] == "memory_mapped"


def test_compact_profile_keeps_one_line_provenance(ctx: ToolContext) -> None:
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL", package="fake_spi", profile="compact")
    item = out["items"][0]
    assert isinstance(item["provenance"], str) and item["provenance"].startswith("[fake_spi.json:")
    assert item["definition"]["fields"] == []
    assert isinstance(out["provenance"][0], str)


def test_conflicting_sources_are_both_returned(tmp_path: Path) -> None:
    import json

    root = tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    second = root / "regs" / "fake_spi_b.json"
    regs = [dict(r) for r in tp.SPI_REGISTERS if r["name"] == "FKCTRL"]
    regs[0]["reset_value"] = 0x11
    second.write_text(json.dumps({"device_id": tp.SPI_DEVICE, "registers": regs}), encoding="utf-8")
    import hashlib

    import yaml

    manifest = yaml.safe_load((root / "platform.yaml").read_text())
    manifest["sources"].append(
        {
            "path": "regs/fake_spi_b.json",
            "sha256": hashlib.sha256(second.read_bytes()).hexdigest(),
            "kind": "register_json",
            "recognition": "user_declared",
        }
    )
    (root / "platform.yaml").write_text(yaml.safe_dump(manifest))
    ctx = load_context(tp.project(tmp_path, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}]))
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKCTRL")
    assert len(out["items"]) == 2
    conflict = out["items"][0]["conflicts"][0]
    assert conflict["attribute"] == "reset_value"
    assert {v["value"] for v in conflict["values"]} == {"0x10", "0x11"}
    assert {v["provenance"]["file"] for v in conflict["values"]} == {"regs/fake_spi.json", "regs/fake_spi_b.json"}
    assert "SOURCE_CONFLICT" in [w["code"] for w in out["warnings"]]
    gen = call(
        ctx,
        ToolName.REGISTER_GENERATE_HEADER,
        package="fake_spi",
        device=tp.SPI_DEVICE,
        registers=["FKCTRL", "FKSTAT"],
        header_name="fk.h",
    )
    assert gen["items"][0]["registers"] == ["FKSTAT"]  # the conflicting register gets no code
    assert "FK_FKCTRL_ADDR" not in gen["items"][0]["content"]


# --- register_generate_header -------------------------------------------------------------------
def _gen(ctx: ToolContext, **kw: Any) -> dict[str, Any]:
    args = {"package": "fake_spi", "device": tp.SPI_DEVICE, "blocks": ["FKCORE"], "header_name": "fk_regs.h"}
    args.update(kw)
    return call(ctx, ToolName.REGISTER_GENERATE_HEADER, **args)


def test_spi_header_rules(ctx: ToolContext) -> None:
    out = _gen(ctx)
    assert out["status"] == "partial"
    regs, port = out["items"]
    assert (regs["header_name"], port["header_name"]) == ("fk_regs.h", "fk_regs_port.h")
    c = regs["content"]
    assert "#include <stdint.h>" in c and '#include "fk_regs_port.h"' in c
    # every #define is preceded by its provenance comment
    lines = c.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#define FK_") and not line.startswith("#define FK_REGS_H_"):
            assert lines[i - 1].startswith("/* [") and "*/" in lines[i - 1], line
    assert "/* [fake_spi.json:" in c
    # read-only register and read-only field: no write helper
    assert "fk_fkstat_read(" in c and "fk_fkstat_write(" not in c
    assert "fk_fkctrl_set_fkrev" not in c
    assert re.search(r"/\* FKREV is read-only per \[fake_spi\.json:\d+\]: no write helper \*/", c)
    assert "fk_fkctrl_set_fkmode(" in c and "fk_fkctrl_set_fken(" in c
    # write-1-to-clear: own prefix, writes only its mask (no read first)
    w1c = re.search(r"static inline int32_t fk_fkirq_w1c_fkdone\(struct fk_port \* ctx\)\n\{\n(.*?)\n\}", c, re.S)
    assert w1c is not None and "fk_fkirq_read" not in w1c.group(1) and "FK_FKIRQ_FKDONE_MSK" in w1c.group(1)
    assert "fk_fkirq_set_fkdone" not in c and "write-1-to-clear" in c
    # read-to-clear: own prefix and comment
    assert "fk_fkirq_rc_fkerr(" in c and "read-to-clear" in c
    # status propagated
    assert "if (status != (0)) {" in c and "return status;" in c
    # unknown width: constants only and a warning
    assert "FK_FKNOWID_ADDR" in c and "fk_fknowid_read" not in c
    assert any(w["code"] == "FACT_MISSING" and "FKNOWID" in w["message"] for w in out["warnings"])
    # port API: prototypes only
    p = port["content"]
    assert (
        "int32_t fk_port_read_reg(struct fk_port * ctx, uint32_t addr, uint8_t addr_width_bits, uint32_t *value," in p
    )
    assert "struct fk_port;" in p and re.search(r"\)\s*\{", p) is None  # no function bodies


def test_spi_header_without_address_width_has_no_accessors(tmp_path: Path) -> None:
    tp.write_spi_package(tmp_path / "pkgs" / "fake_spi", address_width=False)
    ctx = load_context(tp.project(tmp_path, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}]))
    out = _gen(ctx)
    c = out["items"][0]["content"]
    assert "FK_FKCTRL_ADDR" in c and "static inline" not in c
    assert any("address width" in w["message"] for w in out["warnings"])


def test_memory_mapped_header(ctx: ToolContext) -> None:
    out = call(
        ctx,
        ToolName.REGISTER_GENERATE_HEADER,
        package="fake_mcu",
        device=tp.MCU_DEVICE,
        blocks=["FKTIM1"],
        header_name="fk_mcu.h",
    )
    assert len(out["items"]) == 1 and out["items"][0]["mode"] == "memory_mapped"
    c = out["items"][0]["content"]
    assert "#define FK_FKCTRL (*(volatile uint32_t *)FK_FKCTRL_ADDR)" in c
    assert "#define FK_FKCTRL_FKEN_MSK (1UL << 0U)" in c
    assert "#define FK_FKCCR1 (*(volatile uint16_t *)FK_FKCCR1_ADDR)" in c
    assert "FK_FKCCR1_WRITE" not in c  # read-only register
    assert "FK_FKCTRL_W1C_FKFLAG()" in c and "FK_FKCTRL_FKFLAG_SET" not in c
    assert "/* [fake_mcu.svd: FKTIM1/FKCTRL] */" in c


def test_mode_must_fit_the_device(ctx: ToolContext) -> None:
    out = _gen(ctx, mode="memory_mapped")
    assert out["status"] == "error" and out["error"]["code"] == "INVALID_ARGUMENT"


@pytest.mark.skipif(not (HAVE_GCC and HAVE_ARM), reason="needs gcc and arm-none-eabi-gcc")
def test_generated_spi_header_compiles_without_warnings_on_both_toolchains(ctx: ToolContext) -> None:
    gen = _gen(ctx)
    files = [{"path": i["header_name"], "content": i["content"]} for i in gen["items"]]
    files.append(
        {"path": "use.c", "content": '#include "fk_regs.h"\nint fk_use(void);\nint fk_use(void) { return 0; }\n'}
    )
    out = call(ctx, ToolName.COMPILE_CHECK, files=files, extra_flags=["-Wall", "-Wextra"], profile="full")
    assert out["status"] == "ok", out["warnings"]
    assert {i["toolchain_id"] for i in out["items"]} == {"host", "target"}
    for item in out["items"]:
        assert item["success"] is True and item["diagnostics"] == [], item
        cmd = item["provenance"]["command_line"]
        assert "-Wall" in cmd and "-Wextra" in cmd and item["provenance"]["version"]
    target = next(i for i in out["items"] if i["toolchain_id"] == "target")
    assert "-mcpu=cortex-m4" in target["provenance"]["command_line"]


# --- real AD5941 header -------------------------------------------------------------------------
def _header_value(macro: str) -> tuple[int, int]:
    """(value, 1-based line) of ``#define macro value`` read straight from the vendor header."""
    for n, line in enumerate(AD5941_HEADER.read_text(encoding="utf-8").splitlines(), start=1):
        mt = re.match(rf"#define\s+{re.escape(macro)}\s+(0x[0-9A-Fa-f]+|\d+)\b", line)
        if mt:
            return int(mt.group(1), 0), n
    raise AssertionError(macro)


@pytest.mark.skipif(not HAVE_AD5941, reason="AD5941 vendor header / index not present (see platforms/ad5941)")
@pytest.mark.parametrize(
    ("name", "block", "field"),
    [("AFECON", "AFE", "ADCEN"), ("ADCCON", "AFE", "GNPGA"), ("CHIPID", "AFECON", "PARTID")],
)
def test_ad5941_address_and_mask_match_the_header(name: str, block: str, field: str) -> None:
    ctx = load_context(DEMO_CONFIG)
    out = call(ctx, ToolName.REGISTER_LOOKUP, name=name)
    item = out["items"][0]
    address, line = _header_value(f"REG_{block}_{name}")
    assert item["definition"]["address"]["value"] == address
    prov = item["provenance"]
    assert prov["file"] == "headers/ad5940.h" and prov["lines"]["start"] <= line <= prov["lines"]["end"]
    pos, pos_line = _header_value(f"BITP_{block}_{name}_{field}")
    mask, mask_line = _header_value(f"BITM_{block}_{name}_{field}")
    f = next(x for x in item["definition"]["fields"] if x["name"] == field)
    assert f["bit_offset"] == pos and ((1 << f["bit_width"]) - 1) << f["bit_offset"] == mask
    lines = {b["lines"]["start"] for b in f["provenance"]["based_on"]}
    assert {pos_line, mask_line} <= lines
    assert item["access_model"]["value"] == "spi"


@pytest.mark.skipif(not HAVE_AD5941, reason="AD5941 vendor header / index not present (see platforms/ad5941)")
def test_ad5941_device_specific_and_cited_only() -> None:
    ctx = load_context(DEMO_CONFIG)
    adccon = call(ctx, ToolName.REGISTER_LOOKUP, name="ADCCON")
    assert adccon["status"] == "ok"
    notes = [w for w in adccon["warnings"] if w["code"] == "DEVICE_SPECIFIC"]
    assert notes and all("AD5940" in w["message"] for w in notes)
    assert any("s. 62" in w["message"] for w in notes)
    cited = call(ctx, ToolName.REGISTER_LOOKUP, name="HSOSCCON")
    assert cited["status"] == "error" and cited["items"] == []
    assert cited["error"]["details"]["cited_only"] == [
        {"identifier": "HSOSCCON", "citation": "[AD5940/AD5941 datasheet Rev. G, s. 135, Tablo 178]"}
    ]
    assert "s. 135" in cited["error"]["hint"] and "doc_search" in cited["error"]["hint"]


def test_read_only_in_any_source_wins_over_a_silent_one(tmp_path: Path) -> None:
    """One source states read-only, another states nothing: no write helper, whatever the merge order."""
    import hashlib
    import json

    import yaml

    root = tp.write_spi_package(tmp_path / "pkgs" / "fake_spi")
    silent = [dict(r) for r in tp.SPI_REGISTERS if r["name"] == "FKCTRL"]
    silent[0] = {**silent[0], "access": None, "fields": [dict(f) for f in silent[0]["fields"]]}
    for f in silent[0]["fields"]:
        f.pop("access", None)
    # the silent source comes FIRST in platform.yaml, the read-only statements second
    first = root / "regs" / "a_silent.json"
    first.write_text(json.dumps({"device_id": tp.SPI_DEVICE, "registers": silent}), encoding="utf-8")
    ro = [dict(r) for r in tp.SPI_REGISTERS if r["name"] == "FKCTRL"]
    ro[0] = {**ro[0], "access": "read-only"}
    second = root / "regs" / "fake_spi.json"
    data = json.loads(second.read_text())
    data["registers"] = [r for r in data["registers"] if r["name"] != "FKCTRL"] + ro
    second.write_text(json.dumps(data), encoding="utf-8")
    manifest = yaml.safe_load((root / "platform.yaml").read_text())
    manifest["sources"] = [
        {
            "path": f"regs/{p.name}",
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "kind": "register_json",
            "recognition": "user_declared",
        }
        for p in (first, second)
    ]
    (root / "platform.yaml").write_text(yaml.safe_dump(manifest))
    ctx = load_context(tp.project(tmp_path, [{"path": "pkgs/fake_spi", "device": tp.SPI_DEVICE}]))
    out = _gen(ctx, blocks=[], registers=["FKCTRL"])
    c = out["items"][0]["content"]
    assert "fk_fkctrl_read(" in c
    assert "fk_fkctrl_write(" not in c and "fk_fkctrl_set_fken(" not in c and "fk_fkctrl_set_fkrev(" not in c
    assert re.search(r"/\* FKCTRL is read-only per \[fake_spi\.json:\d+\]: no write function \*/", c)
