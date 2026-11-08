"""Phase 3 end-to-end demo (examples/ad5941_demo): tool order over MCP stdio, both toolchains, host run.

Layer: tests. Needs the AD5941 vendor files (see platforms/ad5941/README.md) and both compilers; the host
test of the driver logic needs gcc only.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_tool_registers import HAVE_AD5941, HAVE_ARM, HAVE_GCC

DEMO = Path(__file__).resolve().parents[1] / "examples" / "ad5941_demo"
EXPECTED_ORDER = [
    "platform_info",
    "register_lookup",
    "register_lookup",
    "doc_search",
    "doc_search",
    "doc_search",
    "doc_search",
    "doc_search",
    "register_generate_header",
    "compile_check",
    "static_analyze",
]
"""The call sequence documented in the README (Phase 3 demo)."""


@pytest.mark.skipif(not (HAVE_AD5941 and HAVE_GCC and HAVE_ARM), reason="needs AD5941 files, gcc, arm-none-eabi-gcc")
def test_demo_replay_over_stdio(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.json"
    proc = subprocess.run(
        [sys.executable, str(DEMO / "run_demo.py"), "--check", "--transcript", str(transcript)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    t = json.loads(transcript.read_text(encoding="utf-8"))
    assert [c["tool"] for c in t["calls"]] == EXPECTED_ORDER
    assert t["headers_changed"] == []  # the committed generated headers are what the tool produces
    assert {i["toolchain_id"]: i["success"] for i in t["compile_check"]["items"]} == {"host": True, "target": True}
    assert all(i["diagnostics"] == [] for i in t["compile_check"]["items"])
    pages = {k: v["items"][0]["provenance"]["printed_pages"]["start"] for k, v in t["doc_search"].items()}
    assert pages == {
        "register access protocol": "104",
        "CS high time between transactions": "17",
        "reset pulse": "14",
        "interrupt output pins": "112",
        "GPIO pins of the AD5941": "122",
    }
    for name in ("ADIID", "CHIPID"):
        item = t["register_lookup"][name]["items"][0]
        assert item["data_width"]["value"] == 16 and item["access_model"]["value"] == "spi"


@pytest.mark.skipif(not HAVE_GCC, reason="needs gcc")
def test_demo_driver_runs_against_the_simulated_port(tmp_path: Path) -> None:
    exe = tmp_path / "demo_test"
    build = subprocess.run(
        [
            "gcc",
            "-std=c99",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{DEMO / 'include'}",
            str(DEMO / "src" / "ad5941.c"),
            str(DEMO / "test" / "sim_port.c"),
            str(DEMO / "test" / "test_main.c"),
            "-o",
            str(exe),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
    assert run.returncode == 0 and "OK" in run.stdout, run.stdout
