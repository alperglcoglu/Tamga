"""Builder of a complete, obviously fake platform package for init/check/search tests.

Layer: tests. ``write_fake_package`` drops what an engineer would drop into a folder: an
ADI-style header (``tests/fixtures/fake_afe.h``), two revisions of a datasheet and an app note
(generated PDFs) and a stray text file. The documents are designed for the search quality tests:

* datasheet Rev. B (``FAKE-DS-0042``): ``/PageLabels`` (``i``, then ``1``…), outline, sections
  ``1 Overview`` … ``6.2 Register Details``, register tables 10–16, an identifier broken across a
  line end (``FKSEQ_`` / ``TRIGSEL``), a vendor-prefixed name (``REG_FKAFE_FKADCCON``) on page 2;
* datasheet Rev. A: printed page numbers only in the footer, an old register ``FKOLDREG``;
* ``FKTEMPCON`` is defined only by the datasheet (Table 17), never by the header (``cited_only``);
* app note ``FAKE-AN-0007``: no page labels and no page numbers, numbered headings, no outline.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from tamga.core.device import AccessModel, DeviceKind
from tamga.platform.init import InitOptions, InitOutcome, run_init
from tamga.platform.prompter import NonInteractivePrompter, ScriptedPrompter
from tests.pdf_synth import Bookmark, LabelRange, SyntheticPdf, write_pdf

FIXTURES = Path(__file__).parent / "fixtures"
DS_ID = "FAKE-DS-0042"
AN_ID = "FAKE-AN-0007"
DEVICE = "FAKE-AFE1"

FILLER = "This paragraph is filler text that only exists to give the page a realistic length for the parser."


def _rev_b_pages() -> list[list[str]]:
    footer = "Rev. B | Document Feedback"
    return [
        [
            "FAKE-AFE1 Data Sheet",
            f"Document Number: {DS_ID}",
            "Fake analog front end for tests. Every name in this document is fictitious.",
            "FEATURES",
            "Fake impedance engine, fake low power DAC, fake sequencer.",
            FILLER,
            footer,
        ],
        [
            "1 Overview",
            "The FAKE-AFE1 contains the FKAFE block and the FKGPIO block.",
            "The FKGPIO pins are shared. FKGPIO pins can wake the part.",
            "FKGPIO pins default to inputs after reset.",
            "FKAFECON enables the analog blocks; see the register details.",
            "The low power DAC has a common register FKLPDAC.",
            FILLER,
        ],
        [
            "2 Getting Started",
            "Write REG_FKAFE_FKADCCON to select the positive ADC input.",
            "Example: fake_write(REG_FKAFE_FKADCCON, 0x01);",
            "The conversion result is read after the measurement completes.",
            FILLER,
        ],
        [
            "3 FKGPIO Block",
            "The FKGPIO block drives the general purpose pins.",
            "Each pin function is selected with FKGP0CON.",
            FILLER,
        ],
        [
            "4 Sequencer",
            "The sequencer executes command words stored in SRAM.",
            "The sequencer clock is derived from the internal high frequency oscillator.",
            "Trigger sources of the sequencer are selected in FKSEQ_TRIGSEL.",
            FILLER,
        ],
        [
            "5 Serial Interface",
            "The FAKE-AFE1 uses SPI mode 0 (CPOL = 0, CPHA = 0).",
            "The SCLK frequency must not exceed 16 MHz.",
            "Each register access starts with a command byte.",
            FILLER,
        ],
        [
            "6 Register Map",
            "6.1 Register Summary",
            "Table 10. Register Summary",
            "0x00002000 FKAFECON Fake AFE configuration",
            "0x000021A8 FKADCCON Fake ADC configuration",
            "0x00002040 FKSEQ_TRIGSEL Fake trigger select",
            "0x00002100 FKLPDAC Fake LPDAC common",
            "0x00002104 FKLPDAC0 Fake LPDAC channel 0",
            "0x00002108 FKLPDAC1 Fake LPDAC channel 1",
            "0x00000000 FKGP0CON Fake GPIO port 0 configuration",
        ],
        [
            "6.2 Register Details",
            "Fake AFE Configuration Register",
            "Address 0x00002000, Reset: 0x00080000, Name: FKAFECON",
            "Table 11. FKAFECON Register Bit Descriptions",
            "Bit 11 FKTIAEN Fake TIA enable.",
            "Bit 7 FKADCEN Fake ADC power enable.",
            "Bit 6 FKDACEN Fake DAC enable. The trigger of a measurement is set in FKSEQ_",
            "TRIGSEL, see Table 13.",
        ],
        [
            "Table 12. FKADCCON Register Bit Descriptions",
            "Address 0x000021A8, Reset: 0x00000000, Name: FKADCCON",
            "Bits 5:0 FKMUXSELP Fake positive mux select.",
            "Table 13. FKSEQ_TRIGSEL Register Bit Descriptions",
            "Address 0x00002040, Name: FKSEQ_TRIGSEL",
            "Bits 1:0 FKSRC Fake trigger source.",
        ],
        [
            "Table 14. FKLPDAC0 Register Bit Descriptions",
            "Address 0x00002104, Name: FKLPDAC0",
            "Bits 11:0 FKDATA Fake channel 0 code.",
            FILLER,
        ],
        [
            "Table 15. FKLPDAC1 Register Bit Descriptions",
            "Address 0x00002108, Name: FKLPDAC1",
            "Bits 11:0 FKDATA Fake channel 1 code.",
            "Table 16. FKGP0CON Register Bit Descriptions",
            "Name: FKGP0CON",
            "Table 17. FKTEMPCON Register Bit Descriptions",
            "Name: FKTEMPCON",
        ],
    ]


def rev_b_pdf() -> SyntheticPdf:
    """Datasheet Rev. B with page labels and an outline."""
    return SyntheticPdf(
        pages=_rev_b_pages(),
        labels=[LabelRange(0, 0, "/r", 1), LabelRange(1, 10, "/D", 1)],
        outline=[
            Bookmark("1 Overview", 1),
            Bookmark("2 Getting Started", 2),
            Bookmark("3 FKGPIO Block", 3),
            Bookmark("4 Sequencer", 4),
            Bookmark("5 Serial Interface", 5),
            Bookmark("6 Register Map", 6, (Bookmark("6.1 Register Summary", 6), Bookmark("6.2 Register Details", 7))),
        ],
        metadata={"/Title": "FAKE-AFE1 Data Sheet", "/Subject": "Fake analog front end"},
    )


def rev_a_pdf() -> SyntheticPdf:
    """Datasheet Rev. A: printed numbers only in the footer, an old register."""
    pages = [
        [
            "FAKE-AFE1 Data Sheet",
            f"Document Number: {DS_ID}",
            "Preliminary fake data sheet.",
            FILLER,
            "Rev. A | Page 1 of 3",
        ],
        [
            "1 Overview",
            "FKAFECON enables the analog blocks.",
            "FKOLDREG was used for calibration.",
            FILLER,
            "Rev. A | Page 2 of 3",
        ],
        [
            "2 Register Details",
            "Table 9. FKAFECON Register Bit Descriptions",
            "Name: FKAFECON",
            "Table 8. FKOLDREG Register Bit Descriptions",
            "Name: FKOLDREG",
            "Rev. A | Page 3 of 3",
        ],
    ]
    return SyntheticPdf(
        pages=pages,
        outline=[Bookmark("1 Overview", 1), Bookmark("2 Register Details", 2)],
        metadata={"/Title": "FAKE-AFE1 Data Sheet"},
    )


def app_note_pdf(mention: str = "FKAFECON") -> SyntheticPdf:
    """App note without page labels, page numbers or outline."""
    return SyntheticPdf(
        pages=[
            [
                "FAKE-AN-0007 Application Note",
                f"Document Number: {AN_ID}",
                "Rev. 0",
                "1 Introduction",
                f"This fake note shows how {mention} powers the analog blocks of the FAKE-AFE1.",
                FILLER,
            ],
            [
                "2 Powering Up",
                f"Set the enable bits in {mention} before starting a measurement.",
                FILLER,
            ],
        ],
        metadata={"/Title": "Fake Application Note"},
    )


def write_fake_package(root: Path, *, with_rev_a: bool = True, with_app_note: bool = True) -> Path:
    """Write the fake package's raw files into ``root`` (no platform.yaml)."""
    (root / "headers").mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / "fake_afe.h", root / "headers" / "fake_afe.h")
    write_pdf(root / "docs" / "fake_ds_revB.pdf", rev_b_pdf())
    if with_rev_a:
        write_pdf(root / "docs" / "fake_ds_revA.pdf", rev_a_pdf())
    if with_app_note:
        write_pdf(root / "docs" / "fake_an.pdf", app_note_pdf())
    (root / "docs" / "notes.txt").write_text("loose engineering notes, not a source\n", encoding="utf-8")
    return root


CONFIRMING_ANSWERS: dict[str, str | None] = {
    "naming prefixes": "yes",
    "which one is the latest": "B",
    "accept bus_protocol": "no",
}
"""What the engineer answers in the shared fake package: confirm the header's prefixes and Rev. B,
leave the datasheet-only bus facts empty."""


def init_fake_package(root: Path) -> InitOutcome:
    """Run ``platform init`` interactively (scripted answers) with the device facts as options."""
    return run_init(
        InitOptions(folder=root, device_id=DEVICE, kind=DeviceKind.PERIPHERAL_IC, access_model=AccessModel.SPI),
        ScriptedPrompter(dict(CONFIRMING_ANSWERS)),
    )


def init_fake_package_non_interactive(root: Path) -> InitOutcome:
    """Run ``platform init --non-interactive`` with the mandatory device facts as options."""
    return run_init(
        InitOptions(
            folder=root,
            non_interactive=True,
            device_id=DEVICE,
            kind=DeviceKind.PERIPHERAL_IC,
            access_model=AccessModel.SPI,
        ),
        NonInteractivePrompter(),
    )
