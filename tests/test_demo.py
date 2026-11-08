"""Phase 3 end-to-end demo (examples/ad5941_demo): tool order over MCP stdio, both toolchains, host run.

Layer: tests. Needs the AD5941 vendor files (see platforms/ad5941/README.md) and both compilers. The demo runs
against a temporary copy of the package whose init proposals were confirmed with scripted test answers; the
real package is confirmed by the engineer interactively, never by the agent.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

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


def confirmed_copy(tmp: Path) -> Path:
    """A copy of platforms/ad5941 whose init proposals were confirmed with scripted TEST answers.

    Scripted answers are allowed in tests only; the real package is confirmed by the engineer interactively.
    Returns the path of a project config pointing at the copy.
    """
    import shutil

    import yaml

    from tamga.platform.init import InitOptions, run_init
    from tamga.platform.prompter import ScriptedPrompter

    root = tmp / "platforms" / "ad5941"
    shutil.copytree(DEMO.parents[1] / "platforms" / "ad5941", root, ignore=shutil.ignore_patterns(".index"))
    answers: dict[str, str | None] = {"register data widths": "yes", "address_width_bits": "yes", "spi_mode": "no"}
    outcome = run_init(InitOptions(root), ScriptedPrompter(answers))
    assert outcome.exit_code == 0, outcome.report
    cfg = yaml.safe_load((DEMO / "tamga.yaml").read_text(encoding="utf-8"))
    cfg["package_paths"] = [str(tmp / "platforms")]
    cfg["build"]["include_dirs"] = [str(DEMO / "include")]
    path = tmp / "tamga.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


NEEDS = pytest.mark.skipif(
    not (HAVE_AD5941 and HAVE_GCC and HAVE_ARM), reason="needs AD5941 files, gcc, arm-none-eabi-gcc"
)


@pytest.fixture(scope="module")
def demo_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, object]]:
    """Run the demo once against a confirmed copy; returns (generated include dir, transcript)."""
    tmp = tmp_path_factory.mktemp("demo")
    config = confirmed_copy(tmp)
    transcript = tmp / "transcript.json"
    include = tmp / "include"
    include.mkdir()
    cmd = [sys.executable, str(DEMO / "run_demo.py"), "--config", str(config), "--include-dir", str(include)]
    proc = subprocess.run([*cmd, "--transcript", str(transcript)], capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return include, json.loads(transcript.read_text(encoding="utf-8"))


@NEEDS
def test_demo_replay_over_stdio(demo_run: tuple[Path, dict[str, Any]]) -> None:
    include, t = demo_run
    assert [c["tool"] for c in t["calls"]] == EXPECTED_ORDER
    assert "#define AD5941_ADIID_WIDTH 16U" in (include / "ad5941_regs.h").read_text(encoding="utf-8")
    assert (include / "ad5941_regs_port.h").is_file()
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


@NEEDS
def test_demo_driver_runs_against_the_simulated_port(demo_run: tuple[Path, dict[str, Any]], tmp_path: Path) -> None:
    include, _ = demo_run
    exe = tmp_path / "demo_test"
    sources = [str(DEMO / "src" / "ad5941.c"), str(DEMO / "test" / "sim_port.c"), str(DEMO / "test" / "test_main.c")]
    flags = ["-std=c99", "-Wall", "-Wextra", "-Werror", f"-I{include}", f"-I{DEMO / 'include'}"]
    build = subprocess.run(["gcc", *flags, *sources, "-o", str(exe)], capture_output=True, text=True, check=False)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
    assert run.returncode == 0 and "OK" in run.stdout, run.stdout


@NEEDS
def test_real_id_registers_get_no_write_code_and_show_both_resets(demo_run: tuple[Path, dict[str, Any]]) -> None:
    """ADIID and CHIPID are read-only in the data sheet (s. 28, Tables 12-13); the header states no access."""
    include, t = demo_run
    c = (include / "ad5941_regs.h").read_text(encoding="utf-8")
    for reg, table in (("adiid", "12"), ("chipid", "13")):
        assert f"ad5941_{reg}_read(" in c
        assert f"ad5941_{reg}_write(" not in c and f"ad5941_{reg}_set_" not in c
        name = reg.upper()
        assert (
            f"/* {name} is read-only per [AD5940/AD5941 datasheet Rev. G, s. 28, Tablo {table}]: no write function */"
            in c
        )
        assert f"#define AD5941_{name}_RESET" not in c
    assert "/*   0x0 [ad5940.h:176–177] */" in c and "/*   0x4144 [AD5940/AD5941 datasheet Rev. G, s. 28" in c
    assert "/*   0x0 [ad5940.h:178–179] */" in c and "/*   0x5502 [AD5940/AD5941 datasheet Rev. G, s. 28" in c
    warnings = t["register_generate_header"]["warnings"]
    assert sum(w["code"] == "SOURCE_CONFLICT" and "reset value" in w["message"] for w in warnings) == 2
    assert not any("access (read-only / read-write)" in w["message"] for w in warnings)
