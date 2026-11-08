"""``platform init``: recognition, questions, assumptions, provenance of user answers, outputs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from tamga.constants import PLATFORM_MANIFEST_FILENAME
from tamga.core.device import AccessModel, DeviceKind, SpiMode
from tamga.core.enums import Confidence, RecognitionMethod, SourceKind, SourceSubFormat
from tamga.core.exit_codes import ExitCode
from tamga.core.platform_package import PlatformManifest
from tamga.core.provenance import DocumentProvenance, UserInputProvenance, confidence_of
from tamga.platform import store
from tamga.platform.build import load_package
from tamga.platform.init import InitOptions, revision_order_key, run_init
from tamga.platform.prompter import NonInteractivePrompter, ScriptedPrompter
from tests.fake_package import DEVICE, DS_ID, FIXTURES, init_fake_package_non_interactive, write_fake_package
from tests.pdf_synth import SyntheticPdf, write_pdf

OPTS = {"device_id": DEVICE, "kind": DeviceKind.PERIPHERAL_IC, "access_model": AccessModel.SPI}


def test_not_a_folder_is_invalid_input(tmp_path: Path) -> None:
    out = run_init(InitOptions(tmp_path / "missing", True), NonInteractivePrompter())
    assert out.exit_code is ExitCode.INVALID_INPUT and "not a directory" in out.report.errors[0]


def test_missing_mandatory_facts_exit_4_and_write_nothing(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    out = run_init(InitOptions(root, True), NonInteractivePrompter())
    assert out.exit_code is ExitCode.REQUIRED_INFO_UNRECOGNIZED
    assert out.report.missing_required == ["device id (--device)", "kind (--kind)", "access_model (--access-model)"]
    assert not (root / PLATFORM_MANIFEST_FILENAME).exists()


@pytest.fixture(scope="module")
def noninteractive_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = write_fake_package(tmp_path_factory.mktemp("ni") / "fake_afe")
    assert init_fake_package_non_interactive(root).exit_code is ExitCode.OK
    return root


def test_non_interactive_package(noninteractive_root: Path) -> None:
    fake_package_root = noninteractive_root
    manifest = load_package(fake_package_root).manifest
    device = manifest.devices[0]
    assert (device.id, device.kind.value, device.access_model.value) == (
        DEVICE,
        DeviceKind.PERIPHERAL_IC,
        AccessModel.SPI,
    )
    for fact in (device.kind, device.access_model):
        assert isinstance(fact.provenance, UserInputProvenance)
        assert confidence_of(fact.provenance) is Confidence.USER_ASSERTED
    assert isinstance(device.kind.provenance, UserInputProvenance)
    assert device.kind.provenance.context == "platform init: --kind"
    # facts from the header are exact, with file:line
    assert [b.name for b in device.blocks] == ["FKAFE", "FKGPIO"]
    assert device.bus_protocol is not None
    codes = {c.name: c.value for c in device.bus_protocol.command_codes}
    assert {n: v.value for n, v in codes.items()} == {"SETADDR": 0x11, "READREG": 0x12, "WRITEREG": 0x13}
    prov = codes["READREG"].provenance
    assert isinstance(prov, DocumentProvenance) and prov.file == "headers/fake_afe.h" and prov.lines is not None
    assert confidence_of(prov) is Confidence.EXACT
    # datasheet-only facts are proposed, not written, without a user's confirmation
    assert device.bus_protocol.spi_mode is None and device.bus_protocol.max_clock_hz is None
    # the header's naming prefixes are only proposed: without confirmation they are not rules
    assert manifest.package.vendor_prefixes == []
    sources = {s.path.as_posix(): s for s in manifest.sources}
    assert set(sources) == {"headers/fake_afe.h", "docs/fake_ds_revB.pdf", "docs/fake_ds_revA.pdf", "docs/fake_an.pdf"}
    header = sources["headers/fake_afe.h"]
    assert (header.kind, header.sub_format, header.recognition, header.recognition_score) == (
        SourceKind.C_HEADER,
        SourceSubFormat.ADI_BITP_BITM,
        RecognitionMethod.PARSER_SCORE,
        0.9,
    )
    b, a, an = sources["docs/fake_ds_revB.pdf"], sources["docs/fake_ds_revA.pdf"], sources["docs/fake_an.pdf"]
    assert (b.kind, b.doc_id, b.revision, b.supersedes, b.recognition) == (
        SourceKind.PDF_DATASHEET,
        DS_ID,
        "B",
        ["A"],
        RecognitionMethod.PDF_METADATA,
    )
    assert b.supersedes_provenance is None  # assumed, not decided by anyone
    assert (a.revision, a.supersedes) == ("A", [])
    assert (an.kind, an.revision) == (SourceKind.PDF_APP_NOTE, "0")
    for s in manifest.sources:
        assert s.sha256 == store.sha256_of(fake_package_root / s.path)
    assert (manifest.coverage.exact, manifest.coverage.cited_only) == (7, 1)


def test_non_interactive_report_comments_and_index_files(noninteractive_root: Path) -> None:
    fake_package_root = noninteractive_root
    text = (fake_package_root / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8")
    assert "ASSUMPTIONS (made with --non-interactive" in text
    assert f"{DS_ID} has revisions A, B; which one is the latest? -> assumed 'B'" in text
    assert "bus_protocol.spi_mode = 0 [FAKE-DS-0042 datasheet Rev. B, s. 5, Bölüm 5]" in text
    assert (
        "vendor_prefixes = REG_FKAFE_, REG_FKGPIO_ from REG_FKAFE_ [fake_afe.h:9], REG_FKGPIO_ [fake_afe.h:39]" in text
    )
    PlatformManifest.model_validate(yaml.safe_load(text))
    report = json.loads((store.index_dir(fake_package_root) / store.INIT_REPORT).read_text(encoding="utf-8"))
    assert report["unrecognized"] == ["docs/notes.txt"]
    assert report["missing_required"] == [] and report["errors"] == []
    coverage = json.loads((store.index_dir(fake_package_root) / store.COVERAGE).read_text(encoding="utf-8"))
    assert coverage["cited_only"] == [
        {"identifier": "FKTEMPCON", "citation": "[FAKE-DS-0042 datasheet Rev. B, s. 10, Bölüm 6.2, Tablo 17]"}
    ]
    assert len(coverage["registers_without_width"]) == 7
    assert (store.index_dir(fake_package_root) / store.SEARCH_DB).is_file()


def test_interactive_answers_and_confirmed_cited_proposal(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg")
    prompter = ScriptedPrompter(
        {
            "Device id": "FAKE-AFE1",
            "Device name": "Fake AFE",
            "Device kind": "peripheral_ic",
            "Device access-model": "spi",
            "which one is the latest": "B",
            "accept bus_protocol.spi_mode": "yes",
            "accept bus_protocol.max_clock_hz": "no",
        }
    )
    out = run_init(InitOptions(root), prompter)
    assert out.exit_code is ExitCode.OK and out.manifest is not None
    device = out.manifest.devices[0]
    assert device.name is not None and device.name.value == "Fake AFE"
    assert isinstance(device.name.provenance, UserInputProvenance)
    assert device.name.provenance.context == "platform init: device name"
    assert isinstance(device.kind.provenance, UserInputProvenance)
    assert device.kind.provenance.context == "platform init: kind"
    assert out.report.assumptions == []
    bp = device.bus_protocol
    assert bp is not None and bp.spi_mode is not None and bp.max_clock_hz is None
    assert bp.spi_mode.value is SpiMode.MODE0
    cited = bp.spi_mode.provenance
    assert isinstance(cited, DocumentProvenance) and confidence_of(cited) is Confidence.CITED
    assert (cited.doc_id, cited.revision, cited.printed_pages and cited.printed_pages.start) == (DS_ID, "B", "5")
    asked = [q.question for q in prompter.log]
    assert any("which one is the latest" in q for q in asked)
    assert load_package(root).manifest.devices[0].bus_protocol == bp  # written to platform.yaml


def test_uncertain_pdf_identity_assumed_or_user_declared(tmp_path: Path) -> None:
    pages = [["FKX9000", "this data sheet also cites an application note", "body"]]
    root = tmp_path / "pkg"
    write_pdf(root / "docs" / "odd.pdf", SyntheticPdf(pages=pages))
    shutil.copy(FIXTURES / "fake_afe.h", root / "fake_afe.h")
    out = run_init(InitOptions(root, True, **OPTS), NonInteractivePrompter())  # type: ignore[arg-type]
    assert out.exit_code is ExitCode.OK and out.manifest is not None
    src = next(s for s in out.manifest.sources if s.kind.is_pdf)
    assert (src.recognition, src.recognition_score, src.doc_id, src.revision) == (
        RecognitionMethod.PDF_METADATA,
        0.4,
        "FKX9000",
        None,
    )
    assert any("odd.pdf: document id?" in a for a in out.report.assumptions)
    assert any("odd.pdf: document kind?" in a for a in out.report.assumptions)
    again = run_init(
        InitOptions(root),
        ScriptedPrompter({"document kind": "pdf_datasheet", "document id": "FAKE-DS-0100", "document revision": "D"}),
    )
    assert again.manifest is not None
    src = next(s for s in again.manifest.sources if s.kind.is_pdf)
    assert (src.recognition, src.recognition_score, src.doc_id, src.revision) == (
        RecognitionMethod.USER_DECLARED,
        None,
        "FAKE-DS-0100",
        "D",
    )


def test_low_score_structural_file(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "regs_only.h").write_text("#define REG_FKX_FKREGA 0x10\n#define REG_FKX_FKREGB 0x14\n", encoding="utf-8")
    out = run_init(InitOptions(root, True, **OPTS), NonInteractivePrompter())  # type: ignore[arg-type]
    assert out.exit_code is ExitCode.OK and out.manifest is not None
    src = out.manifest.sources[0]
    assert (src.kind, src.recognition, src.recognition_score) == (
        SourceKind.C_HEADER,
        RecognitionMethod.PARSER_SCORE,
        0.3,
    )
    assert any("low confidence" in a for a in out.report.assumptions)
    skipped = run_init(InitOptions(root, **OPTS), ScriptedPrompter({"low confidence": "skip"}))  # type: ignore[arg-type]
    assert skipped.manifest is not None and skipped.manifest.sources == []
    assert skipped.report.unrecognized == ["regs_only.h"]


def test_reinit_keeps_previous_answers(fresh_fake_package: Path) -> None:
    out = run_init(InitOptions(fresh_fake_package, True), NonInteractivePrompter())
    assert out.exit_code is ExitCode.OK and out.manifest is not None
    assert (
        out.manifest.devices[0].kind.provenance == load_package(fresh_fake_package).manifest.devices[0].kind.provenance
    )


def test_incompatible_kind_and_access_is_invalid_input(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    opts = InitOptions(root, True, DEVICE, None, DeviceKind.MCU, AccessModel.SPI)
    out = run_init(opts, NonInteractivePrompter())
    assert out.exit_code is ExitCode.INVALID_INPUT
    assert "memory_mapped" in out.report.errors[0]


def test_two_files_with_the_same_revision_cannot_be_told_apart(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    shutil.copy(root / "docs" / "fake_ds_revB.pdf", root / "docs" / "copy.pdf")
    out = run_init(InitOptions(root, True, **OPTS), NonInteractivePrompter())  # type: ignore[arg-type]
    assert out.exit_code is ExitCode.REQUIRED_INFO_UNRECOGNIZED
    assert any("share revision" in m for m in out.report.missing_required)


def test_revision_order_proposal() -> None:
    assert sorted(["B", "0", "A", "10", "2"], key=revision_order_key) == ["0", "2", "10", "A", "B"]


def test_confirmed_prefixes_and_latest_revision(fake_package_root: Path) -> None:
    """The shared package was initialized with the engineer confirming prefixes and Rev. B."""
    manifest = load_package(fake_package_root).manifest
    assert manifest.package.vendor_prefixes == ["REG_FKAFE_", "REG_FKGPIO_"]
    b = next(s for s in manifest.sources if s.revision == "B")
    assert b.supersedes == ["A"]
    assert isinstance(b.supersedes_provenance, UserInputProvenance)
    assert (
        b.supersedes_provenance.context == f"platform init: {DS_ID} has revisions A, B; which one is the latest? -> B"
    )
    assert "ASSUMPTIONS" not in (fake_package_root / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8")


def test_rejected_prefixes_are_not_written(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    out = run_init(InitOptions(root, **OPTS), ScriptedPrompter({"naming prefixes": "no", "accept bus_protocol": "no"}))  # type: ignore[arg-type]
    assert out.manifest is not None and out.manifest.package.vendor_prefixes == []
    assert any("naming prefixes REG_FKAFE_ [fake_afe.h:9]" in q.question for q in out.report.questions)


def test_previous_revision_decision_is_kept(fresh_fake_package: Path) -> None:
    before = next(s for s in load_package(fresh_fake_package).manifest.sources if s.revision == "B")
    prompter = NonInteractivePrompter()
    out = run_init(InitOptions(fresh_fake_package, True), prompter)
    assert out.manifest is not None
    after = next(s for s in out.manifest.sources if s.revision == "B")
    assert (after.supersedes, after.supersedes_provenance) == (before.supersedes, before.supersedes_provenance)
    assert not any("which one is the latest" in q.question for q in prompter.log)
    assert out.manifest.package.vendor_prefixes == ["REG_FKAFE_", "REG_FKGPIO_"]  # earlier confirmation kept


def test_reinit_on_a_clone_without_the_external_header_drops_what_rests_on_it(fresh_fake_package: Path) -> None:
    """Vendor headers kept out of git (in_repo: false) are absent on a fresh clone.

    The source entry (path, sha256) stays so the file can be put back, but nothing that rests on it is carried
    over from the previous platform.yaml: blocks, command codes and naming prefixes are dropped and reported.
    """
    path = fresh_fake_package / PLATFORM_MANIFEST_FILENAME
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for s in data["sources"]:
        if s["path"] == "headers/fake_afe.h":
            s["in_repo"] = False
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    before = load_package(fresh_fake_package).manifest
    assert [b.name for b in before.devices[0].blocks] == ["FKAFE", "FKGPIO"]
    (fresh_fake_package / "headers" / "fake_afe.h").unlink()
    out = run_init(InitOptions(fresh_fake_package, True), NonInteractivePrompter())
    assert out.exit_code is ExitCode.OK, out.report.errors
    assert out.manifest is not None
    header = next(s for s in out.manifest.sources if s.path.as_posix() == "headers/fake_afe.h")
    assert header == next(s for s in before.sources if s.path.as_posix() == "headers/fake_afe.h")
    assert any("its entry (path, sha256) is kept, but no fact" in w for w in out.report.warnings)
    device = out.manifest.devices[0]
    assert device.blocks == []
    assert device.bus_protocol is None or device.bus_protocol.command_codes == []
    assert out.manifest.package.vendor_prefixes == []
    dropped = next(w for w in out.report.warnings if "not carried over because their source is missing" in w)
    assert "headers/fake_afe.h (not present)" in dropped and "2 block(s)" in dropped
    assert any(w.startswith("vendor_prefixes REG_FKAFE_, REG_FKGPIO_ not carried over") for w in out.report.warnings)


def test_missing_in_repo_source_is_not_kept(fresh_fake_package: Path) -> None:
    (fresh_fake_package / "headers" / "fake_afe.h").unlink()
    out = run_init(InitOptions(fresh_fake_package, True), NonInteractivePrompter())
    assert out.manifest is not None
    assert "headers/fake_afe.h" not in {s.path.as_posix() for s in out.manifest.sources}


def test_package_readme_is_a_note_not_a_source(tmp_path: Path) -> None:
    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    (root / "README.md").write_text("where to get the vendor header\n", encoding="utf-8")
    (root / "docs" / "README.md").write_text("not at the root: still reported\n", encoding="utf-8")
    out = run_init(InitOptions(root, True, **OPTS), NonInteractivePrompter())  # type: ignore[arg-type]
    assert sorted(out.report.unrecognized) == ["docs/README.md", "docs/notes.txt"]


def test_manifest_source_paths_are_written_with_forward_slashes(tmp_path: Path) -> None:
    """A platform.yaml written on Windows must not contain ``docs\\x.pdf`` (seen in a real package)."""
    from pathlib import PureWindowsPath

    from tamga.platform.manifest_io import write_manifest

    root = write_fake_package(tmp_path / "pkg", with_rev_a=False, with_app_note=False)
    out = run_init(InitOptions(root, True, **OPTS), NonInteractivePrompter())  # type: ignore[arg-type]
    assert out.manifest is not None
    data = out.manifest.model_dump(mode="json")
    for i, src in enumerate(data["sources"]):  # as a Windows machine would hand them over
        win = src["path"].replace("/", "\\")
        data["sources"][i]["path"] = win if i % 2 else PureWindowsPath(win)
    manifest = type(out.manifest).model_validate(data)
    text = write_manifest(root, manifest, []).read_text(encoding="utf-8")
    paths = [s["path"] for s in yaml.safe_load(text)["sources"]]
    assert sorted(paths) == ["docs/fake_ds_revB.pdf", "headers/fake_afe.h"]
