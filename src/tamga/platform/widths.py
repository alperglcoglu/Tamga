"""Register data widths proposed by ``platform init`` from two independent kinds of evidence.

Layer: application. Some vendors' structural sources (e.g. ADI-style headers) give register
addresses but no widths. Two kinds of evidence can still state them:

* **vendor code** (``c_source``): an address-range rule in the vendor driver
  (:func:`tamga.sources.c_source.extract_width_rule`, fail-closed);
* **datasheet layout**: register detail lines ``Address 0x…, Reset: 0x…, Name: X`` whose reset value
  is printed with 4 or 8 hex digits (16 or 32 bits).

The proposal is per register (``register_addressing.data_width_overrides``) and covers only what was
observed: the vendor rule's closed range for the wide width; for the narrow width (the code's
open ``else`` branch) only header registers *below* the range; the datasheet layout only inside the
``[min, max]`` address span observed for each width. Any address outside stays without width
(``FACT_MISSING`` downstream).

Confidence: when vendor code and datasheet layout both state a register's width and agree, the
override is ``corroborated`` (``exact`` after the user confirms: two independent sources plus the
confirmation). When only one of them states it, the override is ``heuristic``. A single register on
which the two disagree, or a datasheet layout whose two address spans overlap, withdraws the whole
proposal and is reported as a conflict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from tamga.core.device import DataWidthOverride
from tamga.core.enums import SourceKind
from tamga.core.platform_package import SourceEntry
from tamga.core.provenance import (
    DecisionRefProvenance,
    DerivationMethod,
    DerivedProvenance,
    DocumentProvenance,
    LineRange,
    Provenance,
    Sourced,
    UserInputProvenance,
    format_provenance,
)
from tamga.core.registers import RegisterDefinition
from tamga.sources.c_source import WidthRule, extract_width_rule

_LAYOUT = re.compile(r"Address:?\s*0x([0-9A-Fa-f]{4,8}),\s*Reset:\s*0x([0-9A-Fa-f]+),\s*Name:\s*([A-Za-z_]\w*)")
_DIGIT_WIDTHS = {4: 16, 8: 32}


@dataclass(frozen=True)
class LayoutEntry:
    """One ``Address/Reset/Name`` line of a datasheet."""

    name: str
    address: int
    bits: int
    provenance: DocumentProvenance


@dataclass
class WidthProposal:
    """Overrides to propose, or why there are none."""

    overrides: list[tuple[str, int, DerivedProvenance]] = field(default_factory=list)
    corroborated: int = 0
    heuristic: int = 0
    conflicts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def withdrawn(self) -> bool:
        """True when a conflict cancelled the proposal."""
        return bool(self.conflicts)

    def confirmed(self, confirmation: UserInputProvenance) -> list[DataWidthOverride]:
        """Overrides with the user's confirmation added to every provenance."""
        out: list[DataWidthOverride] = []
        for name, bits, prov in self.overrides:
            confirmed = prov.model_copy(update={"based_on": [*prov.based_on, confirmation]})
            confirmed = DerivedProvenance.model_validate(confirmed.model_dump())
            width = Sourced[int](value=bits, provenance=confirmed)
            out.append(DataWidthOverride(register_name=name, data_width_bits=width))
        return out

    def shared(self) -> tuple[list[DocumentProvenance], str | None]:
        """Bases and rule every override shares (the vendor code lines of the width rule), to record once."""
        bases: list[DocumentProvenance] = []
        rule: str | None = None
        for _, _, prov in self.overrides:
            for b in prov.based_on:
                if isinstance(b, DocumentProvenance) and b.source_kind is SourceKind.C_SOURCE and b not in bases:
                    bases.append(b)
            for part in prov.rule.split("; "):
                if part.startswith("vendor code:"):
                    rule = part
        return bases, rule

    def confirmed_by(self, decision_id: str) -> list[DataWidthOverride]:
        """Overrides that refer to one recorded decision instead of repeating its confirmation and shared bases."""
        shared, shared_rule = self.shared()
        out: list[DataWidthOverride] = []
        for name, bits, prov in self.overrides:
            own = [b for b in prov.based_on if b not in shared]
            rule = "; ".join(p for p in prov.rule.split("; ") if p != shared_rule)
            ref = DecisionRefProvenance(decision_id=decision_id)
            derived = DerivedProvenance.model_validate({"rule": rule, "based_on": [*own, ref], "method": prov.method})
            out.append(
                DataWidthOverride(register_name=name, data_width_bits=Sourced[int](value=bits, provenance=derived))
            )
        return out


def datasheet_layout(chunks: list[tuple[str, str, DocumentProvenance, list[str]]]) -> list[LayoutEntry]:
    """Every ``Address 0x…, Reset: 0x…, Name: X`` line of the visible chunks, repeats included."""
    out: list[LayoutEntry] = []
    for _, text, prov, _ in chunks:
        flat = " ".join(text.split())
        for m in _LAYOUT.finditer(flat):
            bits = _DIGIT_WIDTHS.get(len(m.group(2)))
            if bits is None:
                continue
            out.append(LayoutEntry(m.group(3), int(m.group(1), 16), bits, prov))
    return out


def _c_provs(src: SourceEntry, rule: WidthRule) -> list[DocumentProvenance]:
    """One provenance per line of the vendor code that states the rule."""
    return [
        DocumentProvenance(
            source_kind=SourceKind.C_SOURCE,
            file=src.path.as_posix(),
            source_hash=src.sha256,
            lines=LineRange(start=line, end=line),
        )
        for line in rule.lines
    ]


def _vendor_bits(rule: WidthRule, address: int, lowest_header: int) -> int | None:
    if rule.low <= address <= rule.high:
        return rule.inside_bits
    if lowest_header <= address < rule.low:
        return rule.outside_bits  # the code's open else branch, limited to observed addresses below the range
    return None


def propose_widths(
    registers: list[RegisterDefinition],
    c_sources: list[tuple[SourceEntry, Path]],
    layout: list[LayoutEntry],
) -> WidthProposal:
    """Per-register width proposal (see module docstring)."""
    proposal = WidthProposal()
    rule: tuple[SourceEntry, WidthRule] | None = None
    for src, path in c_sources:
        result = extract_width_rule(path)
        if result.rule is None:
            proposal.notes.append(f"{src.path.as_posix()}: no width rule derived ({result.reason})")
            continue
        if rule is not None and (rule[1].low, rule[1].high) != (result.rule.low, result.rule.high):
            proposal.conflicts.append(f"vendor files disagree on the width rule ({rule[0].path} vs {src.path})")
            return proposal
        rule = rule or (src, result.rule)
    by_name: dict[str, LayoutEntry] = {}
    for e in layout:
        first = by_name.setdefault(e.name, e)
        if (first.address, first.bits) != (e.address, e.bits):
            proposal.conflicts.append(
                f"{e.name}: the datasheet describes it twice differently ({format_provenance(first.provenance)}, "
                f"{format_provenance(e.provenance)})"
            )
    if proposal.conflicts:
        return proposal
    spans: dict[int, tuple[int, int]] = {}
    for e in layout:
        lo, hi = spans.get(e.bits, (e.address, e.address))
        spans[e.bits] = (min(lo, e.address), max(hi, e.address))
    if len(spans) == 2:
        (_, (alo, ahi)), (_, (blo, bhi)) = sorted(spans.items())
        if not (ahi < blo or bhi < alo):
            names = sorted(e.name for e in layout if blo <= e.address <= bhi and e.bits == min(spans))[:5]
            proposal.conflicts.append(
                f"datasheet layout: {min(spans)}-bit and {max(spans)}-bit registers share addresses "
                f"0x{max(alo, blo):04X}–0x{min(ahi, bhi):04X} (e.g. {', '.join(names)})"
            )
            return proposal
    if not registers:
        return proposal
    lowest = min(r.address.value for r in registers)
    for reg in sorted(registers, key=lambda r: r.address.value):
        if reg.data_width_bits is not None:
            continue
        address = reg.address.value
        vendor = _vendor_bits(rule[1], address, lowest) if rule is not None else None
        sheet = by_name.get(reg.name)
        sheet_bits = sheet.bits if sheet is not None and sheet.address == address else None
        if sheet is not None and sheet.address != address:
            proposal.conflicts.append(
                f"{reg.name}: header address 0x{address:04X} {format_provenance(reg.provenance)}, datasheet "
                f"0x{sheet.address:04X} {format_provenance(sheet.provenance)}"
            )
            continue
        if vendor is not None and sheet_bits is not None and vendor != sheet_bits:
            assert rule is not None and sheet is not None
            proposal.conflicts.append(
                f"{reg.name} (0x{address:04X}): vendor rule {vendor} bit {format_provenance(_c_provs(*rule)[0])}, "
                f"datasheet reset printed as {sheet_bits} bit {format_provenance(sheet.provenance)}"
            )
            continue
        span_ends: list[DocumentProvenance] = []
        if sheet_bits is None and rule is None and layout:
            for span_bits, (slo, shi) in spans.items():
                if slo <= address <= shi:
                    sheet_bits = span_bits
                    ends = [e for e in layout if e.bits == span_bits and e.address in (slo, shi)]
                    span_ends = [ends[0].provenance, ends[-1].provenance]
        based: list[Provenance] = [reg.provenance]
        parts: list[str] = []
        if vendor is not None:
            assert rule is not None
            based += _c_provs(*rule)
            parts.append(
                f"vendor code: 0x{rule[1].low:04X}..0x{rule[1].high:04X} -> {rule[1].inside_bits} bit, "
                f"addresses below -> {rule[1].outside_bits} bit"
            )
        if sheet_bits is not None:
            if sheet is not None:
                based.append(sheet.provenance)
                parts.append(f"datasheet reset value printed with {sheet_bits // 4} hex digits")
            else:
                based += span_ends
                parts.append(f"inside the datasheet's observed {sheet_bits}-bit address span (no own table)")
        width = vendor if vendor is not None else sheet_bits
        if width is None:
            continue
        both = vendor is not None and sheet is not None and sheet_bits is not None
        method = DerivationMethod.CORROBORATED if both else DerivationMethod.HEURISTIC
        rule_text = "; ".join([f"data width of {reg.name}", *parts])
        proposal.overrides.append((reg.name, width, _unconfirmed(rule_text, based, method)))
        if both:
            proposal.corroborated += 1
        else:
            proposal.heuristic += 1
    if proposal.conflicts:
        proposal.overrides.clear()
        proposal.corroborated = proposal.heuristic = 0
    return proposal


def _unconfirmed(rule: str, based: list[Provenance], method: DerivationMethod) -> DerivedProvenance:
    # A corroborated derivation is only valid once the confirmation is among its bases; until then it
    # is held without validation and re-validated by WidthProposal.confirmed().
    return DerivedProvenance.model_construct(rule=rule, based_on=based, method=method, conflicts=[])
