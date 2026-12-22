"""Conformance suite, parametrized over every package, plus three deliberately broken packages.

Packages: the repo's ``platforms/*``, the fake package and (optionally) a real package at ``TAMGA_REAL_PACKAGE``.
Layer: tests. A real vendor package may keep its vendor files out of the repository
(``in_repo: false``); such files are allowed to be absent, everything else must hold.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tamga.cli import app
from tamga.constants import CORE_API_VERSION, PLATFORM_MANIFEST_FILENAME
from tamga.core.device import AccessModel, DeviceDefinition, DeviceKind
from tamga.core.errors import ErrorCode
from tamga.core.exit_codes import ExitCode
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, Provenance
from tamga.core.search import SearchFilters
from tamga.platform import store
from tamga.platform.build import build_register_database, load_package, open_provider
from tamga.platform.check import check_package
from tamga.platform.discovery import discover
from tamga.platform.init import InitOptions, run_init
from tamga.platform.prompter import NonInteractivePrompter
from tamga.platform.registries import default_registries
from tamga.platform.search_service import search_packages
from tests.fake_package import DEVICE, FIXTURES
from tests.test_register_parsers import register_json_doc

REPO_PLATFORMS = Path(__file__).resolve().parents[1] / "platforms"
REPO_PACKAGES = sorted(p.name for p in REPO_PLATFORMS.iterdir() if (p / PLATFORM_MANIFEST_FILENAME).is_file())
REAL_PACKAGE = os.environ.get("TAMGA_REAL_PACKAGE")
runner = CliRunner()


@pytest.fixture(params=[f"repo:{n}" for n in REPO_PACKAGES] + ["fake"] + (["real:env"] if REAL_PACKAGE else []))
def package_root(request: pytest.FixtureRequest, fake_package_root: Path) -> Path:
    param = str(request.param)
    if param == "fake":
        return fake_package_root
    if param.startswith("real:"):
        return Path(str(REAL_PACKAGE))
    return REPO_PLATFORMS / param.split(":", 1)[1]


def _roots(p: Provenance) -> list[DocumentProvenance]:
    if isinstance(p, DocumentProvenance):
        return [p]
    if isinstance(p, DerivedProvenance):
        return [r for b in p.based_on for r in _roots(b)]
    return []


def test_manifest_valid_and_compatible(package_root: Path) -> None:
    pkg = load_package(package_root)
    assert pkg.manifest.is_compatible_with(CORE_API_VERSION)
    raw = yaml.safe_load((package_root / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert pkg.manifest.model_dump(mode="json") == type(pkg.manifest).model_validate(raw).model_dump(mode="json")


def test_source_hashes(package_root: Path) -> None:
    for src in load_package(package_root).manifest.sources:
        path = package_root / src.path
        if not path.is_file():
            assert not src.in_repo, f"{src.path} is in_repo but missing"
            continue
        assert store.sha256_of(path) == src.sha256, src.path


def test_register_database_loads_with_provenance(package_root: Path) -> None:
    pkg = load_package(package_root)
    build = build_register_database(pkg, default_registries())
    external_missing = {
        s.path.as_posix() for s in pkg.manifest.sources if not s.in_repo and not (package_root / s.path).is_file()
    }
    assert [p for p in build.problems if p.path not in external_missing] == []
    files = {s.path.as_posix() for s in pkg.manifest.sources}
    devices = {d.id for d in pkg.manifest.devices}
    for key in build.database.register_keys():
        for reg in build.database.registers(package_id=key.package_id, device_id=key.device_id, block=key.block):
            roots = _roots(reg.provenance)
            assert roots and all(r.file in files for r in roots), reg.name
            assert reg.device_id in devices
            for f in reg.fields:
                if f.provenance is not None:
                    assert all(r.file in files for r in _roots(f.provenance))
    for device in pkg.manifest.devices:
        for code in device.bus_protocol.command_codes if device.bus_protocol else []:
            assert all(r.file in files for r in _roots(code.value.provenance))


def test_sample_search_has_page_information(package_root: Path) -> None:
    pkg = load_package(package_root)
    pdfs = [s for s in pkg.manifest.sources if s.kind.is_pdf and (package_root / s.path).is_file()]
    if not pdfs:  # a package without documents has nothing to search (e.g. platforms/example_ic)
        assert not any(s.kind.is_pdf for s in pkg.manifest.sources if (package_root / s.path).is_file())
        return
    provider = open_provider(pkg, create=False)
    sample = provider.defined_identifiers()[0][0]
    provider.close()
    items = search_packages([pkg], sample, SearchFilters(), 5).envelope.items
    assert items
    for item in items:
        assert item.provenance.pdf_pages is not None
        assert item.provenance.doc_id and item.provenance.file in {s.path.as_posix() for s in pdfs}


def test_device_board_references_and_kind_access(package_root: Path) -> None:
    manifest = load_package(package_root).manifest
    devices = {d.id for d in manifest.devices}
    assert all(b.device_id in devices for b in manifest.boards)
    assert all(dev in devices for s in manifest.sources for dev in s.devices)
    for d in manifest.devices:
        DeviceDefinition.model_validate(d.model_dump())  # re-validates kind/access compatibility
        if d.kind.value is DeviceKind.MCU:
            assert d.access_model.value is AccessModel.MEMORY_MAPPED
        else:
            assert d.access_model.value in (AccessModel.SPI, AccessModel.I2C)


def test_platform_check_passes(package_root: Path) -> None:
    report = check_package(package_root)
    assert report.errors == [], [i.render() for i in report.errors]


# --- error codes ----------------------------------------------------------------------------------
def make_invalid_yaml(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / PLATFORM_MANIFEST_FILENAME).write_text(
        "package: {id: broken_yaml, version: 0.1.0, core_api_version: '>=1.0,<2.0'}\n"
        "devices:\n  - id: FAKE-BAD\n    kind: {value: mcu, provenance: {origin: user_input, context: x,"
        " given_at: '2026-01-01T00:00:00Z'}}\n    access_model: {value: spi, provenance: {origin: user_input,"
        " context: x, given_at: '2026-01-01T00:00:00Z'}}\n",
        encoding="utf-8",
    )
    return root


def make_incompatible(root: Path) -> Path:
    root.mkdir(parents=True)
    shutil.copy(REPO_PLATFORMS / "example_ic" / PLATFORM_MANIFEST_FILENAME, root / PLATFORM_MANIFEST_FILENAME)
    text = (root / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8")
    text = text.replace("id: example_ic", "id: incompatible_api").replace("'>=1.0,<2.0'", "'>=2.0,<3.0'")
    text = text.replace('">=1.0,<2.0"', '">=2.0,<3.0"')
    (root / PLATFORM_MANIFEST_FILENAME).write_text(text, encoding="utf-8")
    return root


def make_conflicting(root: Path) -> Path:
    (root / "headers").mkdir(parents=True)
    shutil.copy(FIXTURES / "fake_afe.h", root / "headers" / "fake_afe.h")
    (root / "headers" / "regs.json").write_text(json.dumps(register_json_doc(0x2004), indent=2), encoding="utf-8")
    out = run_init(
        InitOptions(root, True, DEVICE, None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI), NonInteractivePrompter()
    )
    assert out.exit_code is ExitCode.OK
    return root


BROKEN = {
    "invalid_platform_yaml": (make_invalid_yaml, ErrorCode.PACKAGE_INVALID),
    "incompatible_core_api": (make_incompatible, ErrorCode.PACKAGE_INCOMPATIBLE),
    "header_vs_register_json": (make_conflicting, ErrorCode.SOURCE_CONFLICT),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_broken_packages_report_their_code(tmp_path: Path, name: str) -> None:
    make, code = BROKEN[name]
    root = make(tmp_path / name)
    report = check_package(root)
    assert report.codes() == {code}, [i.render() for i in report.issues]
    result = runner.invoke(app, ["platform", "check", str(root)])
    assert result.exit_code == ExitCode.CONFORMANCE_FAILED
    assert code.value in result.output


def test_conflict_shows_both_values_with_sources(tmp_path: Path) -> None:
    report = check_package(make_conflicting(tmp_path / "c"))
    [issue] = report.errors
    assert "FKAFE.FKAFECON address.value" in issue.message
    assert "0x2000 [fake_afe.h:" in issue.message and "0x2004 [regs.json:" in issue.message


def test_discovery_skips_broken_packages_without_crashing(tmp_path: Path, fake_package_root: Path) -> None:
    for name, (make, _) in BROKEN.items():
        make(tmp_path / name)
    shutil.copytree(fake_package_root, tmp_path / "good")
    found = {d.root.name: d for d in discover([tmp_path])}
    assert found["good"].package is not None
    assert found["invalid_platform_yaml"].error is not None
    assert found["invalid_platform_yaml"].error.code is ErrorCode.PACKAGE_INVALID
    assert found["incompatible_core_api"].error is not None
    assert found["incompatible_core_api"].error.code is ErrorCode.PACKAGE_INCOMPATIBLE
    assert found["header_vs_register_json"].package is not None  # loadable; its conflict is a check finding
    listing = runner.invoke(app, ["platform", "list", "--platforms-dir", str(tmp_path)])
    assert listing.exit_code == ExitCode.OK
    assert "skipped" in listing.output and "PACKAGE_INCOMPATIBLE" in listing.output
    assert "fake_afe" in listing.output
    search = runner.invoke(app, ["search", "FKAFECON", "--platforms-dir", str(tmp_path), "--package", "fake_afe"])
    assert search.exit_code == ExitCode.OK and "Tablo 11" in search.output


def test_missing_repo_source_and_hash_mismatch_and_stale_index(fresh_fake_package: Path) -> None:
    (fresh_fake_package / "docs" / "fake_an.pdf").write_bytes(b"%PDF-1.4 changed")
    report = check_package(fresh_fake_package)
    assert ErrorCode.PACKAGE_INVALID in report.codes()
    assert any("sha256" in i.message for i in report.errors)
    assert any("stale" in i.message for i in report.errors)
    (fresh_fake_package / "headers" / "fake_afe.h").unlink()
    assert ErrorCode.SOURCE_NOT_FOUND in check_package(fresh_fake_package).codes()


def test_absent_external_source_is_only_a_warning(fresh_fake_package: Path) -> None:
    path = fresh_fake_package / PLATFORM_MANIFEST_FILENAME
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for s in data["sources"]:
        if s["path"] == "docs/fake_an.pdf":
            s["in_repo"] = False
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    (fresh_fake_package / "docs" / "fake_an.pdf").unlink()
    report = check_package(fresh_fake_package)
    assert report.errors == [], [i.render() for i in report.errors]
    assert any(i.code is ErrorCode.SOURCE_NOT_FOUND and i.severity == "warning" for i in report.issues)


def test_coverage_shows_exact_and_cited_only(fake_package_root: Path) -> None:
    report = check_package(fake_package_root)
    assert report.coverage is not None
    levels = {(e.register_name, e.level.value) for e in report.coverage.entries}
    assert ("FKAFECON", "exact") in levels and ("FKTEMPCON", "cited_only") in levels
    assert report.coverage_details["blocks"]["FKAFE"]["exact"] == 6
    result = runner.invoke(app, ["platform", "check", str(fake_package_root)])
    assert result.exit_code == ExitCode.OK
    assert "cited only: FKTEMPCON [FAKE-DS-0042 datasheet Rev. B, s. 10, Bölüm 6.2, Tablo 17]" in result.output
    assert "bus_protocol facts not in any source: phases, spi_mode, max_clock_hz" in result.output


def test_cited_only_entry_explains_its_missing_block(fake_package_root: Path) -> None:
    from tamga.platform.check import DOCUMENT_ONLY

    report = check_package(fake_package_root)
    assert report.coverage is not None
    [cited] = [e for e in report.coverage.entries if e.level.value == "cited_only"]
    assert (cited.register_name, cited.block, cited.unassigned_reason) == ("FKTEMPCON", None, DOCUMENT_ONLY)
    assert all(
        e.block is not None and e.unassigned_reason is None for e in report.coverage.entries if e.level.value == "exact"
    )


def test_repo_manifests_use_portable_source_paths() -> None:
    for name in REPO_PACKAGES:
        raw = yaml.safe_load((REPO_PLATFORMS / name / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert all("\\" not in s["path"] for s in raw.get("sources", [])), name
