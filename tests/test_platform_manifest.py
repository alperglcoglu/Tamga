"""Tests of the ``platform.yaml`` schema: valid, missing field, incompatible core API, references."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from tamga.constants import CORE_API_VERSION, PLATFORM_MANIFEST_FILENAME
from tamga.core.config_loader import load_manifest
from tamga.core.platform_package import CoverageEntry, CoverageLevel, CoverageReport, PlatformManifest, SourceEntry
from tests.factories import manifest, mcu_device, spi_device, ui

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_valid_manifest() -> None:
    m = PlatformManifest.model_validate(manifest())
    assert m.package.id == "fake_ic"
    assert m.is_compatible_with(CORE_API_VERSION)


def test_example_package_skeleton_is_valid() -> None:
    m = load_manifest(REPO_ROOT / "platforms" / "example_ic" / PLATFORM_MANIFEST_FILENAME)
    dev = m.devices[0]
    assert dev.bus_protocol is not None
    assert dev.bus_protocol.spi_mode is None
    assert dev.bus_protocol.max_clock_hz is None


@pytest.mark.parametrize("missing", ["package", "devices"])
def test_missing_required_section(missing: str) -> None:
    data = manifest()
    del data[missing]
    with pytest.raises(ValidationError):
        PlatformManifest.model_validate(data)


@pytest.mark.parametrize("missing", ["id", "version", "core_api_version"])
def test_missing_package_field(missing: str) -> None:
    data = manifest()
    del data["package"][missing]
    with pytest.raises(ValidationError):
        PlatformManifest.model_validate(data)


def test_incompatible_core_api_version() -> None:
    m = PlatformManifest.model_validate(manifest(core_range=">=2.0,<3.0"))
    assert not m.is_compatible_with(CORE_API_VERSION)


def test_invalid_core_api_range_rejected() -> None:
    with pytest.raises(ValidationError):
        PlatformManifest.model_validate(manifest(core_range="not a range"))


def test_board_references_device_by_id() -> None:
    data = manifest(devices=[mcu_device()])
    data["boards"] = [
        {"id": "fake-board", "device_id": "FAKE-MCU", "clock_source": {"value": "HSE", "provenance": ui()}}
    ]
    m = PlatformManifest.model_validate(data)
    assert m.board("fake-board") is not None
    data["boards"][0]["device_id"] = "MISSING"
    with pytest.raises(ValidationError, match="unknown device"):
        PlatformManifest.model_validate(data)


def test_duplicate_device_ids_rejected() -> None:
    with pytest.raises(ValidationError):
        PlatformManifest.model_validate(manifest(devices=[spi_device(), spi_device()]))


def test_source_entry_fields() -> None:
    entry = SourceEntry.model_validate(
        {
            "path": "headers/fake_ic.h",
            "sha256": "A" * 64,
            "kind": "c_header",
            "sub_format": "adi_bitp_bitm",
            "recognition": "content_signature",
            "in_repo": False,
        }
    )
    assert entry.sha256 == "a" * 64
    with pytest.raises(ValidationError):
        SourceEntry.model_validate({**entry.model_dump(mode="json"), "kind": "pdf_datasheet"})
    with pytest.raises(ValidationError):
        SourceEntry.model_validate({**entry.model_dump(mode="json"), "sha256": "zz"})


def test_coverage_summary() -> None:
    report = CoverageReport(
        entries=[
            CoverageEntry(device_id="FAKE-IC", block="B0", level=CoverageLevel.EXACT),
            CoverageEntry(device_id="FAKE-IC", block="B0", register_name="R1", level=CoverageLevel.CITED_ONLY),
            CoverageEntry(device_id="FAKE-IC", block="B1", level=CoverageLevel.NONE),
        ]
    )
    s = report.summary()
    assert (s.exact, s.cited_only, s.none) == (1, 1, 1)


def test_manifest_yaml_roundtrip(tmp_path: Path) -> None:
    m = PlatformManifest.model_validate(manifest())
    path = tmp_path / PLATFORM_MANIFEST_FILENAME
    path.write_text(yaml.safe_dump(m.model_dump(mode="json")), encoding="utf-8")
    assert load_manifest(path) == m


def _src(rev: str, supersedes: list[str] | None = None, doc_id: str = "FAKE-DS") -> dict[str, object]:
    return {
        "path": f"docs/fake_{rev}.pdf",
        "sha256": f"{ord(rev[0]):064x}",
        "kind": "pdf_datasheet",
        "doc_id": doc_id,
        "revision": rev,
        "recognition": "pdf_metadata",
        "supersedes": supersedes or [],
    }


def _with_sources(*sources: dict[str, object]) -> PlatformManifest:
    data = manifest()
    data["sources"] = list(sources)
    return PlatformManifest.model_validate(data)


def test_supersedes_declares_latest_revision() -> None:
    m = _with_sources(_src("A"), _src("B", ["A"]), _src("C", ["B"]))
    assert [s.supersedes for s in m.sources] == [[], ["A"], ["B"]]


def test_single_revision_needs_no_supersedes() -> None:
    _with_sources(_src("A"), _src("A", doc_id="OTHER-DS"))


def test_multiple_revisions_without_supersedes_are_ambiguous() -> None:
    with pytest.raises(ValidationError, match="ambiguous"):
        _with_sources(_src("A"), _src("B"))


def test_two_heads_are_ambiguous() -> None:
    with pytest.raises(ValidationError, match="ambiguous"):
        _with_sources(_src("A"), _src("B", ["A"]), _src("C", ["A"]))


def test_supersedes_cycle_rejected() -> None:
    with pytest.raises(ValidationError, match="cycle"):
        _with_sources(_src("A", ["B"]), _src("B", ["A"]))


def test_supersedes_self_and_missing_revision_rejected() -> None:
    with pytest.raises(ValidationError, match="own revision"):
        SourceEntry.model_validate(_src("A", ["A"]))
    bad = _src("A", ["Z"])
    del bad["revision"]
    with pytest.raises(ValidationError, match="requires doc_id and revision"):
        SourceEntry.model_validate(bad)


def test_duplicate_revision_rejected() -> None:
    with pytest.raises(ValidationError, match="twice"):
        _with_sources(_src("A"), _src("A"))
