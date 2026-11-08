"""Synthetic projects for the Phase 3 tool tests: an SPI IC (register_json) and an MCU (SVD).

Layer: tests. Every name, address and page is FAKE. The SPI package has a read-only register, a
write-1-to-clear field, a read-to-clear field, a read-only field and a register whose width no source
states; the MCU package uses ``tests/fixtures/fake_mcu.svd`` (one ``dim`` array, one ``derivedFrom``).
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import yaml

from tamga.constants import CONFIG_FILENAME, PLATFORM_MANIFEST_FILENAME
from tamga.tools.context import ToolContext, load_context
from tests.factories import mcu_device, sourced

FIXTURES = Path(__file__).parent / "fixtures"
SPI_DEVICE = "FAKE-SPI1"
MCU_DEVICE = "FAKEMCU1"


def _ds(page: int) -> dict[str, Any]:
    return {"doc_id": "FAKE-SPI-DS", "revision": "A", "pdf_page": page, "table": str(page)}


SPI_REGISTERS: list[dict[str, Any]] = [
    {
        "name": "FKSTAT",
        "block": "FKCORE",
        "address": 0x010,
        "address_kind": "device_register",
        "data_width_bits": 16,
        "access": "read-only",
        "reset_value": 0,
        "fields": [
            {"name": "FKBUSY", "bit_offset": 0, "bit_width": 1, "access": "read-only"},
            {"name": "FKOVF", "bit_offset": 1, "bit_width": 1, "modified_write_values": "oneToClear"},
            {"name": "FKDRDY", "bit_offset": 2, "bit_width": 1, "read_action": "clear"},
        ],
        "datasheet": _ds(3),
    },
    {
        "name": "FKIRQ",
        "block": "FKCORE",
        "address": 0x014,
        "address_kind": "device_register",
        "data_width_bits": 16,
        "access": "read-write",
        "fields": [
            {"name": "FKDONE", "bit_offset": 0, "bit_width": 1, "modified_write_values": "oneToClear"},
            {"name": "FKERR", "bit_offset": 1, "bit_width": 1, "read_action": "clear"},
        ],
        "datasheet": _ds(4),
    },
    {
        "name": "FKCTRL",
        "block": "FKCORE",
        "address": 0x020,
        "address_kind": "device_register",
        "data_width_bits": 32,
        "access": "read-write",
        "reset_value": 0x10,
        "fields": [
            {"name": "FKEN", "bit_offset": 0, "bit_width": 1},
            {"name": "FKMODE", "bit_offset": 4, "bit_width": 3},
            {"name": "FKREV", "bit_offset": 28, "bit_width": 4, "access": "read-only"},
        ],
        "datasheet": _ds(5),
    },
    {
        "name": "FKNOWID",
        "block": "FKCORE",
        "address": 0x030,
        "address_kind": "device_register",
        "fields": [{"name": "FKX", "bit_offset": 0, "bit_width": 4}],
        "datasheet": _ds(6),
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_spi_package(root: Path, *, address_width: bool = True) -> Path:
    """SPI peripheral IC package with one register_json source."""
    root.mkdir(parents=True, exist_ok=True)
    src = root / "regs" / "fake_spi.json"
    src.parent.mkdir(exist_ok=True)
    src.write_text(json.dumps({"device_id": SPI_DEVICE, "registers": SPI_REGISTERS}, indent=1), encoding="utf-8")
    device: dict[str, Any] = {
        "id": SPI_DEVICE,
        "kind": sourced("peripheral_ic"),
        "access_model": sourced("spi"),
        "bus_protocol": {},
    }
    if address_width:
        device["register_addressing"] = {"address_width_bits": sourced(12)}
    manifest = {
        "package": {"id": "fake_spi", "version": "0.0.1", "core_api_version": ">=1.0,<2.0"},
        "devices": [device],
        "sources": [
            {
                "path": "regs/fake_spi.json",
                "sha256": _sha(src),
                "kind": "register_json",
                "recognition": "user_declared",
            }
        ],
    }
    (root / PLATFORM_MANIFEST_FILENAME).write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return root


def write_mcu_package(root: Path) -> Path:
    """Memory-mapped MCU package with the synthetic SVD."""
    (root / "svd").mkdir(parents=True, exist_ok=True)
    svd = root / "svd" / "fake_mcu.svd"
    shutil.copy(FIXTURES / "fake_mcu.svd", svd)
    manifest = {
        "package": {"id": "fake_mcu", "version": "0.0.1", "core_api_version": ">=1.0,<2.0"},
        "devices": [mcu_device(MCU_DEVICE)],
        "sources": [{"path": "svd/fake_mcu.svd", "sha256": _sha(svd), "kind": "svd", "recognition": "user_declared"}],
    }
    (root / PLATFORM_MANIFEST_FILENAME).write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return root


PORT = {
    "read_fn": "fk_port_read_reg",
    "write_fn": "fk_port_write_reg",
    "context_type": "struct fk_port *",
    "status_type": "int32_t",
    "status_ok": "0",
    "read_signature": "{status_type} {read_fn}({context_type} ctx, uint32_t addr, uint8_t addr_width_bits, "
    "uint32_t *value, uint8_t data_width_bits)",
    "write_signature": "{status_type} {write_fn}({context_type} ctx, uint32_t addr, uint8_t addr_width_bits, "
    "uint32_t value, uint8_t data_width_bits)",
}


def project(root: Path, packages: list[dict[str, Any]], **overrides: Any) -> Path:
    """Write ``tamga.yaml`` (host gcc + optional arm target, both analyzers, rules) under ``root``."""
    (root / "inc").mkdir(parents=True, exist_ok=True)
    cfg: dict[str, Any] = {
        "profile": "standard",
        "packages": packages,
        "toolchains": [
            {"id": "host", "kind": "gcc", "role": "host", "version": ">=9"},
            {
                "id": "target",
                "kind": "arm_none_eabi_gcc",
                "role": "target",
                "arch_flags": ["-mcpu=cortex-m4", "-mthumb"],
                "required": False,
            },
        ],
        "build": {"include_dirs": ["inc"], "defines": ["FAKE_BUILD=1"], "c_standard": "c99"},
        "codegen": {"macro_prefix": "FK_", "function_prefix": "fk_", "port": PORT},
        "analysis": {
            "analyzers": [
                {"kind": "cppcheck", "rule_sets": ["misra-c2012"], "required": False},
                {"kind": "clang_tidy", "rule_sets": ["bugprone-*"], "required": False},
            ]
        },
        "rules": {"forbid_dynamic_alloc": True, "forbid_recursion": True, "max_function_lines": 40},
        "limits": {"subprocess_timeout_s": 60, "max_output_bytes": 400000},
    }
    cfg.update(overrides)
    path = root / CONFIG_FILENAME
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def spi_and_mcu_context(tmp: Path, **overrides: Any) -> ToolContext:
    """Context over a project with both synthetic packages."""
    write_spi_package(tmp / "pkgs" / "fake_spi")
    write_mcu_package(tmp / "pkgs" / "fake_mcu")
    cfg = project(
        tmp,
        [{"path": "pkgs/fake_spi", "device": SPI_DEVICE}, {"path": "pkgs/fake_mcu", "device": MCU_DEVICE}],
        **overrides,
    )
    return load_context(cfg, session_dir=tmp / "session")
