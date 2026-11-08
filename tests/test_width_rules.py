"""Register width evidence: vendor code rule (fail-closed), datasheet layout, init proposal, provenance methods.

Layer: tests. Vendor files under ``tests/fixtures/vendor`` are synthetic. The optional test at the end
checks the real AD5941 files when ``TAMGA_AD5941_SOURCE`` (ad5940.c), ``TAMGA_AD5941_HEADER`` and
``TAMGA_AD5941_DATASHEET`` point at local copies.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from tamga.core.enums import Confidence, RecognitionMethod, SourceKind
from tamga.core.exit_codes import ExitCode
from tamga.core.platform_package import SourceEntry
from tamga.core.provenance import (
    DerivationMethod,
    DerivedProvenance,
    DocumentProvenance,
    LineRange,
    PdfPageRange,
    confidence_of,
    format_provenance,
)
from tamga.core.registers import AddressKind, RegisterAddress, RegisterDefinition
from tamga.platform.build import load_package
from tamga.platform.init import InitOutcome
from tamga.platform.widths import LayoutEntry, datasheet_layout, propose_widths
from tamga.sources.c_source import extract_width_rule, recognize_c_source
from tests import fake_package
from tests.factories import header_prov, pdf_prov, user_prov
from tests.pdf_synth import write_pdf

VENDOR = Path(__file__).parent / "fixtures" / "vendor"


# --- vendor code extractor ----------------------------------------------------------------------
def test_vendor_rule_is_read_with_its_lines() -> None:
    res = extract_width_rule(VENDOR / "fake_vendor.c")
    assert res.rule is not None, res.reason
    r = res.rule
    assert (r.variable, r.low, r.high, r.inside_bits, r.outside_bits) == ("RegAddr", 0x1000, 0x2FFF, 32, 16)
    assert r.lines == (12, 26)
    assert r.functions == ("Fake_SpiWriteReg", "Fake_SpiReadReg")
    assert recognize_c_source(VENDOR / "fake_vendor.c") >= 0.8


def test_changed_vendor_code_yields_no_rule() -> None:
    """Fail-closed: one width test of a different shape cancels the rule, no partial derivation."""
    res = extract_width_rule(VENDOR / "fake_vendor_changed.c")
    assert res.rule is None
    assert res.reason is not None and "line 26" in res.reason


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (lambda t: t.replace("0x2FFF)))", "0x2FFE)))"), "disagree"),
        (lambda t: t.replace("Fake_SpiReadReg", "Fake_SpiFetch"), "read and a write"),
        (lambda t: t.replace("    data = Fake_ReadWrite16B(0);", "    data = 0;"), "else branch"),
        (lambda t: t.replace("&&", "||"), "no address range test"),
    ],
)
def test_vendor_rule_variants_fail_closed(tmp_path: Path, edit: object, reason: str) -> None:
    src = tmp_path / "v.c"
    src.write_text(edit((VENDOR / "fake_vendor.c").read_text()), encoding="utf-8")  # type: ignore[operator]
    res = extract_width_rule(src)
    assert res.rule is None
    assert reason in (res.reason or "")


# --- provenance methods -------------------------------------------------------------------------
def _c_prov(line: int = 12) -> DocumentProvenance:
    return DocumentProvenance(
        source_kind=SourceKind.C_SOURCE, file="src/fake_vendor.c", lines=LineRange(start=line, end=line)
    )


def test_each_derivation_method_has_its_confidence_and_short_form() -> None:
    computed = DerivedProvenance(rule="r", based_on=[header_prov(), pdf_prov()])
    assert confidence_of(computed) is Confidence.CITED
    assert format_provenance(computed).startswith("[türetilmiş: fake_ic.h:11 + FAKE-IC datasheet")
    heuristic = DerivedProvenance(rule="r", based_on=[header_prov(), pdf_prov()], method=DerivationMethod.HEURISTIC)
    assert confidence_of(heuristic) is Confidence.HEURISTIC
    assert format_provenance(heuristic).startswith("[heuristic türetme: ")
    corroborated = DerivedProvenance(
        rule="r", based_on=[_c_prov(), pdf_prov(), user_prov("confirm")], method=DerivationMethod.CORROBORATED
    )
    assert confidence_of(corroborated) is Confidence.EXACT
    assert format_provenance(corroborated) == "[doğrulanmış türetme: fake_vendor.c:12 + FAKE-IC datasheet Rev. Z, s. 2]"


@pytest.mark.parametrize(
    ("based", "conflicts", "message"),
    [
        ([_c_prov(12), _c_prov(26), user_prov()], [], "two different files"),
        ([_c_prov(), pdf_prov()], [], "user_input confirmation"),
        ([_c_prov(), pdf_prov(), user_prov()], ["FKX: 16 vs 32"], "conflicts"),
    ],
)
def test_corroborated_is_rejected_without_two_sources_confirmation_or_with_conflict(
    based: list[object], conflicts: list[str], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        DerivedProvenance.model_validate(
            {"rule": "r", "based_on": based, "method": "corroborated", "conflicts": conflicts}
        )


def test_c_source_is_reference_code_not_a_register_source() -> None:
    assert SourceKind.C_SOURCE.is_reference_code
    assert not SourceKind.C_SOURCE.is_structural and not SourceKind.C_SOURCE.is_pdf


# --- proposal -----------------------------------------------------------------------------------
def _reg(name: str, address: int, line: int) -> RegisterDefinition:
    return RegisterDefinition(
        name=name,
        package_id="fake_ic",
        device_id="FAKE-IC",
        address=RegisterAddress(kind=AddressKind.DEVICE_REGISTER, value=address),
        provenance=header_prov(line),
    )


def _layout(name: str, address: int, bits: int, page: int = 5) -> LayoutEntry:
    return LayoutEntry(name, address, bits, pdf_prov(page))


VENDOR_SRC = SourceEntry(
    path=Path("src/fake_vendor.c"),
    sha256="0" * 64,
    kind=SourceKind.C_SOURCE,
    recognition=RecognitionMethod.CONTENT_SIGNATURE,
    in_repo=False,
)
REGS = [_reg("FKLOW", 0x0400, 3), _reg("FKWIDE", 0x2000, 4), _reg("FKNOTABLE", 0x2100, 5), _reg("FKHIGH", 0x4000, 6)]


def test_vendor_and_datasheet_agreeing_are_corroborated_one_source_is_heuristic() -> None:
    layout = [_layout("FKLOW", 0x0400, 16), _layout("FKWIDE", 0x2000, 32)]
    p = propose_widths(REGS, [(VENDOR_SRC, VENDOR / "fake_vendor.c")], layout)
    assert not p.withdrawn
    got = {name: (bits, prov.method) for name, bits, prov in p.overrides}
    assert got == {
        "FKLOW": (16, DerivationMethod.CORROBORATED),
        "FKWIDE": (32, DerivationMethod.CORROBORATED),
        "FKNOTABLE": (32, DerivationMethod.HEURISTIC),  # vendor rule only, no datasheet table
    }
    assert "FKHIGH" not in got  # above the vendor's closed range: no width (the code's else is open-ended)
    confirmed = p.confirmed(user_prov("accept register data widths -> yes"))
    by_name = {o.register_name: o.data_width_bits for o in confirmed}
    assert confidence_of(by_name["FKWIDE"].provenance) is Confidence.EXACT
    assert confidence_of(by_name["FKNOTABLE"].provenance) is Confidence.HEURISTIC


def test_one_disagreeing_register_withdraws_the_whole_proposal() -> None:
    layout = [_layout("FKLOW", 0x0400, 16), _layout("FKWIDE", 0x2000, 16)]
    p = propose_widths(REGS, [(VENDOR_SRC, VENDOR / "fake_vendor.c")], layout)
    assert p.withdrawn and p.overrides == []
    assert "FKWIDE" in p.conflicts[0] and "vendor rule 32 bit" in p.conflicts[0]


def test_datasheet_layout_alone_is_heuristic_inside_observed_spans_only() -> None:
    layout = [_layout("FKLOW", 0x0400, 16), _layout("FKWIDE", 0x2000, 32), _layout("FKOTHER", 0x2200, 32)]
    p = propose_widths(REGS, [], layout)
    got = {name: (bits, prov.method) for name, bits, prov in p.overrides}
    assert got == {
        "FKLOW": (16, DerivationMethod.HEURISTIC),
        "FKWIDE": (32, DerivationMethod.HEURISTIC),
        "FKNOTABLE": (32, DerivationMethod.HEURISTIC),  # 0x2100 lies in the observed 32-bit span 0x2000–0x2200
    }
    notable = next(prov for name, _, prov in p.overrides if name == "FKNOTABLE")
    assert sum(getattr(b, "source_kind", None) is SourceKind.PDF_DATASHEET for b in notable.based_on) == 2


def test_overlapping_datasheet_spans_withdraw_the_proposal() -> None:
    layout = [_layout("FKLOW", 0x2100, 16), _layout("FKWIDE", 0x2000, 32), _layout("FKOTHER", 0x2200, 32)]
    p = propose_widths(REGS, [], layout)
    assert p.withdrawn and "share addresses" in p.conflicts[0]


def test_datasheet_layout_reads_reset_digits() -> None:
    text = "Address 0x00000400, Reset: 0x4144, Name: FKID Address: 0x0000206C, Reset: 0x00000000, Name: FKFIFO"
    entries = datasheet_layout([("c1", text, pdf_prov(7), [])])
    assert [(e.name, e.address, e.bits) for e in entries] == [("FKID", 0x400, 16), ("FKFIFO", 0x206C, 32)]


# --- init integration ---------------------------------------------------------------------------
def _package_with_vendor(root: Path, *, nonconforming: bool) -> Path:
    fake_package.write_fake_package(root)
    shutil.copy(VENDOR / "fake_vendor.c", root / "fake_vendor.c")
    if nonconforming:  # a 16-bit reset printed for a register inside the vendor's 32-bit range
        pdf = fake_package.rev_b_pdf()
        pdf.pages[8] = [
            ln.replace("Address 0x00002040, Name", "Address 0x00002040, Reset: 0x0000, Name") for ln in pdf.pages[8]
        ]
        write_pdf(root / "docs" / "fake_ds_revB.pdf", pdf)
    return root


def _init(root: Path) -> InitOutcome:
    from tamga.core.device import AccessModel, DeviceKind
    from tamga.platform.init import InitOptions, run_init
    from tamga.platform.prompter import ScriptedPrompter

    answers = {**fake_package.CONFIRMING_ANSWERS, "register data widths": "yes", "address_width_bits": "no"}
    return run_init(
        InitOptions(
            folder=root, device_id=fake_package.DEVICE, kind=DeviceKind.PERIPHERAL_IC, access_model=AccessModel.SPI
        ),
        ScriptedPrompter(answers),
    )


def test_init_records_corroborated_widths_from_vendor_code_and_datasheet(tmp_path: Path) -> None:
    root = _package_with_vendor(tmp_path / "pkg", nonconforming=False)
    outcome = _init(root)
    assert outcome.exit_code is ExitCode.OK, outcome.report
    pkg = load_package(root)
    assert any(s.kind is SourceKind.C_SOURCE and s.path == Path("fake_vendor.c") for s in pkg.manifest.sources)
    addressing = pkg.manifest.devices[0].register_addressing
    assert addressing is not None
    widths = {o.register_name: o.data_width_bits for o in addressing.data_width_overrides}
    afecon = widths["FKAFECON"]  # 0x2000, datasheet "Reset: 0x00080000" (8 digits) + vendor 0x1000..0x2FFF
    assert afecon.value == 32 and confidence_of(afecon.provenance) is Confidence.EXACT
    assert isinstance(afecon.provenance, DerivedProvenance)
    # stored: own bases + one reference to the single decision record (no repeated confirmation / vendor lines)
    stored = {getattr(b, "source_kind", None) or b.origin for b in afecon.provenance.based_on}
    assert stored == {SourceKind.C_HEADER, SourceKind.PDF_DATASHEET, "decision"}
    [decision] = [d for d in pkg.manifest.decisions if any(a.endswith("data_width_overrides") for a in d.applies_to)]
    assert decision.answer == "yes" and [b.lines.start for b in decision.shared_bases] == [12, 26]  # type: ignore[union-attr]
    assert all(
        any(getattr(b, "decision_id", None) == decision.id for b in o.data_width_bits.provenance.based_on)  # type: ignore[union-attr]
        for o in addressing.data_width_overrides
    )
    # resolved: header + vendor code + data sheet + the user's confirmation, as before
    resolved = pkg.manifest.resolve(afecon.provenance)
    assert isinstance(resolved, DerivedProvenance) and confidence_of(resolved) is Confidence.EXACT
    kinds = {getattr(b, "source_kind", None) for b in resolved.based_on}
    assert {SourceKind.C_HEADER, SourceKind.C_SOURCE, SourceKind.PDF_DATASHEET} <= kinds
    assert any(b.origin == "user_input" and decision.id in b.context for b in resolved.based_on)
    trig = widths["FKSEQ_TRIGSEL"]  # no reset printed in the datasheet: vendor rule only
    assert trig.value == 32 and confidence_of(trig.provenance) is Confidence.HEURISTIC


def test_init_withdraws_widths_when_one_register_contradicts(tmp_path: Path) -> None:
    root = _package_with_vendor(tmp_path / "pkg", nonconforming=True)
    outcome = _init(root)
    assert outcome.exit_code is ExitCode.OK
    addressing = load_package(root).manifest.devices[0].register_addressing
    assert addressing is None or addressing.data_width_overrides == []
    withdrawn = [w for w in outcome.report.warnings if "withdrawn" in w]
    assert withdrawn and "FKSEQ_TRIGSEL" in withdrawn[0]
    assert not any("register data widths" in q.question for q in outcome.report.questions)


def test_non_interactive_init_only_proposes_widths(tmp_path: Path) -> None:
    from tamga.core.device import AccessModel, DeviceKind
    from tamga.platform.init import InitOptions, run_init
    from tamga.platform.prompter import NonInteractivePrompter

    root = _package_with_vendor(tmp_path / "pkg", nonconforming=False)
    outcome = run_init(
        InitOptions(root, True, fake_package.DEVICE, None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI),
        NonInteractivePrompter(),
    )
    assert outcome.exit_code is ExitCode.OK
    assert any("register data widths" in p and "not written" in p for p in outcome.report.proposals)
    addressing = load_package(root).manifest.devices[0].register_addressing
    assert addressing is None or addressing.data_width_overrides == []


# --- real AD5941 (optional) ---------------------------------------------------------------------
AD5941_SOURCE = os.environ.get("TAMGA_AD5941_SOURCE")
AD5941_HEADER = os.environ.get("TAMGA_AD5941_HEADER")
AD5941_DATASHEET = os.environ.get("TAMGA_AD5941_DATASHEET")


@pytest.mark.skipif(
    not (AD5941_SOURCE and AD5941_HEADER and AD5941_DATASHEET),
    reason="set TAMGA_AD5941_SOURCE, TAMGA_AD5941_HEADER and TAMGA_AD5941_DATASHEET",
)
def test_real_ad5941_every_datasheet_register_fits_the_vendor_rule() -> None:
    from tamga.sources.documents.pdfium_backend import PdfiumBackend

    res = extract_width_rule(Path(str(AD5941_SOURCE)))
    assert res.rule is not None, res.reason
    assert (res.rule.low, res.rule.high, res.rule.inside_bits, res.rule.outside_bits) == (0x1000, 0x3014, 32, 16)
    h = PdfiumBackend().open(Path(str(AD5941_DATASHEET)))
    try:  # one chunk over the whole document: some detail lines straddle a page break
        text = "\n".join(h.page_text(i) for i in range(1, h.page_count + 1))
        pages = PdfPageRange(start=1, end=h.page_count)
    finally:
        h.close()
    prov = DocumentProvenance(source_kind=SourceKind.PDF_DATASHEET, file="docs/ds.pdf", pdf_pages=pages)
    chunks: list[tuple[str, str, DocumentProvenance, list[str]]] = [("all", text, prov, [])]
    layout = datasheet_layout(chunks)
    assert len(layout) == 154  # detail lines; CALDATLOCK and RSTCONKEY are described twice
    assert len({e.name for e in layout}) == 152
    for e in layout:
        expected = 32 if res.rule.low <= e.address <= res.rule.high else 16
        assert e.bits == expected, e
