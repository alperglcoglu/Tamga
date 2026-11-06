"""Device applicability in documents covering several devices (synthetic, fake names only)."""

from __future__ import annotations

import shutil
from pathlib import Path

from tamga.core.device import AccessModel, DeviceKind
from tamga.core.enums import ResultStatus
from tamga.core.errors import WarningCode
from tamga.core.exit_codes import ExitCode
from tamga.core.search import SearchFilters
from tamga.platform.build import load_package
from tamga.platform.check import check_package
from tamga.platform.init import InitOptions, run_init
from tamga.platform.prompter import ScriptedPrompter
from tamga.platform.search_service import search_packages
from tamga.sources.documents.applicability import RestrictionKind, covered_devices, device_restrictions
from tests.fake_package import FIXTURES
from tests.pdf_synth import Bookmark, SyntheticPdf, write_pdf

DEVS = ["FKX1", "FKX2"]


def test_covered_devices_from_doc_id() -> None:
    assert covered_devices("FKX1/FKX2") == ["FKX1", "FKX2"]
    assert covered_devices("FKX1") == [] and covered_devices(None) == []


def test_explicit_and_inferred_restrictions() -> None:
    text = (
        "Inputs: FKIN0, FKIN1 and FKIN6 (FKX1 only). Pin FKP5 is available on FKX2 only. "
        "The FKX1 features eight pins. The FKX2 has three pins. The FKX1/FKX2 has a sequencer. "
        "The FKX1 and FKX2 support SPI."
    )
    found = {(r.device, r.kind) for r in device_restrictions(text, DEVS)}
    assert found == {
        ("FKX1", RestrictionKind.ONLY),
        ("FKX2", RestrictionKind.ONLY),
        ("FKX1", RestrictionKind.NAMES_ONE_DEVICE),
        ("FKX2", RestrictionKind.NAMES_ONE_DEVICE),
    }
    assert all(r.heuristic == (r.kind is RestrictionKind.NAMES_ONE_DEVICE) for r in device_restrictions(text, DEVS))
    assert device_restrictions(text, ["FKX1"]) == []  # a single-device document restricts nothing
    assert device_restrictions("FKX10 only.", DEVS) == []  # FKX10 is not FKX1


def test_device_specific_content_is_flagged_in_check_and_search(tmp_path: Path) -> None:
    root = tmp_path / "fkx2"
    (root / "headers").mkdir(parents=True)
    shutil.copy(FIXTURES / "fake_afe.h", root / "headers" / "fake_afe.h")
    filler = "Filler text that gives the page a realistic length for the parser. " * 3
    write_pdf(
        root / "docs" / "ds.pdf",
        SyntheticPdf(
            pages=[
                ["FKX1/FKX2 Data Sheet", "Rev. A", filler],
                [
                    "1 Register Details",
                    "Table 5. FKADCCON Register Bit Descriptions",
                    "Name: FKADCCON",
                    "0x06 FKIN6 (FKX1 only)",
                    filler,
                ],
                ["2 Clocking", "The FKX2 has an external clock input.", filler],
            ],
            outline=[Bookmark("1 Register Details", 1), Bookmark("2 Clocking", 2)],
            metadata={"/Title": "FKX1/FKX2 Data Sheet"},
        ),
    )
    answers: dict[str, str | None] = {"document id": "FKX1/FKX2", "naming prefixes": "yes", "accept bus_protocol": "no"}
    out = run_init(
        InitOptions(root, False, "FKX2", None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI), ScriptedPrompter(answers)
    )
    assert out.exit_code is ExitCode.OK
    report = check_package(root)
    assert report.errors == []
    [warning] = [i for i in report.issues if i.code is WarningCode.DEVICE_SPECIFIC]
    assert warning.severity == "warning" and "FKX1 only, not FKX2 (defines FKADCCON)" in warning.message
    assert warning.location == "FKX1/FKX2 datasheet Rev. A, PDF s. 2, Bölüm 1, Tablo 5"  # no page labels: PDF page
    notes = report.coverage_details["device_specific"]
    assert [(n["device"], n["applies_to_package"], n["defines"]) for n in notes] == [
        ("FKX1", False, ["FKADCCON"]),
        ("FKX2", True, []),
    ]
    pkg = load_package(root)
    result = search_packages([pkg], "FKADCCON", SearchFilters(), 5)
    env = result.envelope
    first = env.items[0]
    assert [(n.device, n.applies_to_package, n.heuristic) for n in first.device_notes] == [("FKX1", False, False)]
    # a warning code: carried in warnings, the status stays ok
    assert env.status is ResultStatus.OK
    assert [(w.code, w.component) for w in env.warnings] == [(WarningCode.DEVICE_SPECIFIC, first.chunk_id)]
    other = search_packages([pkg], "external clock input", SearchFilters(), 5).envelope
    assert [(n.device, n.applies_to_package, n.heuristic) for n in other.items[0].device_notes] == [
        ("FKX2", True, True)
    ]
    assert other.warnings == []  # content for the package's own device is a note, not a warning
