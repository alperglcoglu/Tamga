"""CLI end to end for phase 2: platform init (both modes), check, reindex, list and search."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from tamga.cli import app
from tamga.constants import PLATFORM_MANIFEST_FILENAME
from tamga.core.exit_codes import ExitCode
from tamga.platform.build import load_package
from tests.fake_package import DEVICE, write_fake_package

runner = CliRunner()


def test_init_non_interactive_without_facts_exits_4(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    result = runner.invoke(app, ["platform", "init", str(root), "--non-interactive"])
    assert result.exit_code == ExitCode.REQUIRED_INFO_UNRECOGNIZED
    assert "required information not recognized" in result.output and "--kind" in result.output


def test_init_check_reindex_search_end_to_end(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "fake_afe")
    args = ["platform", "init", str(root), "--non-interactive", "--device", DEVICE]
    result = runner.invoke(app, [*args, "--kind", "peripheral_ic", "--access-model", "spi"])
    assert result.exit_code == ExitCode.OK, result.output
    assert "source headers/fake_afe.h: c_header/adi_bitp_bitm (parser_score, score 0.9)" in result.output
    assert "warning: unrecognized file docs/notes.txt" in result.output
    assert "assumption: FAKE-DS-0042 has revisions A, B" in result.output
    assert "proposal: bus_protocol.max_clock_hz = 16000000" in result.output
    assert "proposal: vendor_prefixes = REG_FKAFE_, REG_FKGPIO_" in result.output
    assert "coverage: exact=7 cited_only=1 none=0" in result.output
    assert (root / PLATFORM_MANIFEST_FILENAME).is_file()

    check = runner.invoke(app, ["platform", "check", str(root)])
    assert check.exit_code == ExitCode.OK and "conformance OK" in check.output

    reindex = runner.invoke(app, ["platform", "reindex", str(root)])
    assert reindex.exit_code == ExitCode.OK
    assert "indexed 0 document(s) (0 chunks), unchanged 3" in reindex.output

    search = runner.invoke(app, ["search", "FKAFECON", "--platforms-dir", str(tmp_path)])
    assert search.exit_code == ExitCode.OK
    first = search.output.splitlines()[0]
    assert first == "1. [exact_identifier/exact] [FAKE-DS-0042 datasheet Rev. B, s. 7, Bölüm 6.2, Tablo 11]"
    # unconfirmed prefixes are not rules: the prefixed spelling is no normalized match of FKAFECON
    prefixed = runner.invoke(app, ["search", "REG_FKAFE_FKAFECON", "--platforms-dir", str(tmp_path), "--json"])
    tiers = {i["match_tier"] for i in json.loads(prefixed.output)["envelope"]["items"]}
    assert tiers == {"partial_identifier"}

    as_json = runner.invoke(app, ["search", "FKAFECOM", "--platforms-dir", str(tmp_path), "--json"])
    payload = json.loads(as_json.output)
    assert payload["envelope"]["status"] == "ok" and payload["envelope"]["items"] == []
    assert payload["closest_candidates"][0] == {"name": "FKAFECON", "reason": "similar_spelling"}

    filtered = runner.invoke(
        app, ["search", "FKAFECON", "--platforms-dir", str(tmp_path), "--doc-type", "pdf_app_note", "--json"]
    )
    items = json.loads(filtered.output)["envelope"]["items"]
    assert {i["provenance"]["doc_id"] for i in items} == {"FAKE-AN-0007"}

    listing = runner.invoke(app, ["platform", "list", "--platforms-dir", str(tmp_path)])
    assert listing.exit_code == ExitCode.OK and f"fake_afe\t0.1.0\t{DEVICE}" in listing.output


def test_init_interactive_prompts(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    answers = "\n".join(
        [
            DEVICE,  # device id
            "-",  # device name skipped
            "peripheral_ic",  # kind
            "spi",  # access model
            "yes",  # confirm the header's naming prefixes
            "yes",  # accept the cited SPI mode
            "no",  # reject the cited max clock
            "no",  # reject the heuristic register widths (datasheet layout only)
        ]
    )
    result = runner.invoke(app, ["platform", "init", str(root)], input=answers + "\n")
    assert result.exit_code == ExitCode.OK, result.output
    assert "Device kind? [mcu | peripheral_ic]" in result.output
    manifest = load_package(root).manifest
    assert manifest.package.vendor_prefixes == ["REG_FKAFE_", "REG_FKGPIO_"]
    device = manifest.devices[0]
    assert device.name is None and device.bus_protocol is not None
    assert device.bus_protocol.spi_mode is not None and device.bus_protocol.max_clock_hz is None
    assert device.register_addressing is None or not device.register_addressing.data_width_overrides


def test_interactive_invalid_choice_is_asked_again(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    answers = "\n".join([DEVICE, "-", "chip", "peripheral_ic", "spi", "no", "no", "no", "no"])
    result = runner.invoke(app, ["platform", "init", str(root)], input=answers + "\n")
    assert result.exit_code == ExitCode.OK, result.output
    assert "please answer one of: mcu, peripheral_ic" in result.output


def test_search_degrades_to_partial_when_one_index_is_missing(tmp_path: Path, fake_package_root: Path) -> None:
    import shutil

    shutil.copytree(fake_package_root, tmp_path / "a")
    shutil.copytree(fake_package_root, tmp_path / "b")
    manifest = tmp_path / "b" / PLATFORM_MANIFEST_FILENAME
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("id: fake_afe", "id: fake_b"), encoding="utf-8")
    shutil.rmtree(tmp_path / "b" / ".index")
    result = runner.invoke(app, ["search", "FKAFECON", "--platforms-dir", str(tmp_path), "--json"])
    assert result.exit_code == ExitCode.OK
    env = json.loads(result.output)["envelope"]
    assert env["status"] == "partial"
    assert [(w["code"], w["component"]) for w in env["warnings"]] == [("PROVIDER_FAILED", "fts5:fake_b")]
    assert env["items"] and {f["provider_id"] for i in env["items"] for f in i["found_by"]} == {"fts5:fake_afe"}
