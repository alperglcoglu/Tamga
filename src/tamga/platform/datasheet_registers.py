"""Register facts quoted from datasheet register detail tables (``cited``, never ``exact``).

Layer: application. ADI-style data sheets describe each register as

    <title>—NAME Address 0x00002000, Reset: 0x00080000, Name: AFECON
    Table 9. Bit Descriptions for AFECON Register
    Bits Bit Name Settings Description Reset Access
    [31:22] Reserved Reserved. 0x0 R
    21 DACBUFEN Enables the dc DAC buffer. … 0x0 R/W 0 Disables … 1 Enables …

This module reads, from the indexed document chunks, the reset value of every ``Address/Reset/Name`` line and
the bit rows of the following ``Bit Descriptions`` table (bits, name, reset, access). Several ``Address`` lines
before one table (``SEQ0WUPL`` … ``SEQ3WUPL``) share the table; ``(Continued)`` tables continue the same rows.
A table is **complete** when its rows cover every bit from the top row down to bit 0 without gap or overlap
(each accepted row starts at the bit below the previous one; candidates that break the sequence are skipped);
only then is register-level access derived (read-only when every row says ``R``). Field-level access is given
per row and matched to structural fields by bit position and width, never by name. Nothing here becomes a
register definition: these are citations used to check and restrict what structural sources say.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from tamga.core.provenance import DocumentProvenance
from tamga.core.registers import ConflictingValue, RegisterConflict, RegisterDefinition

ACCESS_VALUES = ("R/W1C", "R/W", "R", "W")
_ADDRESS = re.compile(r"Address:?\s*0x([0-9A-Fa-f]{4,8}),\s*Reset:\s*0x([0-9A-Fa-f]+),\s*Name:\s*([A-Za-z_]\w*)")
_CAPTION = re.compile(r"Table (\d+)\. Bit Descriptions for (\S+) Registers?( \(Continued\))?")
_ROW = re.compile(
    r"(?:\[(?P<hi>\d+):(?P<lo>\d+)\]|(?<![\w\[])(?P<bit>\d{1,2}))\s+"
    r"(?P<name>Reserved|[A-Z][A-Za-z0-9_]*(?:\[\d+(?::\d+)?\])?(?: [A-Z]{2,})?)\s+"
    r"(?P<rest>.{0,1500}?)\s(?P<reset>0x[0-9A-Fa-f]+)\s+(?P<access>R/W1C|R/W|R|W)(?![\w/])",
    re.S,
)


@dataclass(frozen=True)
class BitRow:
    """One row of a bit description table."""

    name: str
    bit_offset: int
    bit_width: int
    access: str


@dataclass
class DatasheetRegister:
    """What the data sheet states about one register (all ``cited``)."""

    name: str
    address: int
    reset_value: int
    reset_digits: int
    reset_provenance: DocumentProvenance
    rows: list[BitRow] = field(default_factory=list)
    table_provenance: DocumentProvenance | None = None
    complete: bool = False

    @property
    def read_only(self) -> bool:
        """True when the table is complete and every row is read-only."""
        return self.complete and bool(self.rows) and all(r.access == "R" for r in self.rows)

    def row_access(self, bit_offset: int, bit_width: int) -> BitRow | None:
        """Row with exactly this position and width."""
        return next((r for r in self.rows if (r.bit_offset, r.bit_width) == (bit_offset, bit_width)), None)


def _rows(body: str) -> tuple[list[BitRow], bool]:
    """Rows from the top bit down; a candidate whose top bit does not continue the previous row is skipped.

    Settings lines inside a row (``0 Disables … 1 Enables …``) look like single-bit rows; the bit continuity
    check rejects them, and the search restarts just after a rejected candidate so it cannot swallow a real row.
    """
    rows: list[BitRow] = []
    pos = 0
    expected: int | None = None
    while True:
        m = _ROW.search(body, pos)
        if m is None:
            break
        if m.group("bit") is not None:
            hi = lo = int(m.group("bit"))
        else:
            hi, lo = int(m.group("hi")), int(m.group("lo"))
        if hi < lo or (expected is not None and hi != expected):
            pos = m.start() + 1
            continue
        rows.append(BitRow(m.group("name").replace(" ", ""), lo, hi - lo + 1, m.group("access")))
        if lo == 0:
            return rows, True
        expected = lo - 1
        pos = m.end()
    return rows, False


def read_datasheet_registers(
    chunks: list[tuple[str, str, DocumentProvenance, list[str]]],
) -> dict[str, DatasheetRegister]:
    """Register facts of the visible chunks (document order); first description wins per name."""
    parts: list[str] = []
    starts: list[int] = []
    provs: list[DocumentProvenance] = []
    pos = 0
    for _, text, prov, _ in chunks:
        flat = " ".join(text.split())
        starts.append(pos)
        provs.append(prov)
        parts.append(flat)
        pos += len(flat) + 1
    doc = " ".join(parts)

    def prov_at(offset: int, table: str | None = None) -> DocumentProvenance:
        p = provs[max(bisect_right(starts, offset) - 1, 0)]
        return p.model_copy(update={"table": table}) if table is not None else p

    events = sorted(
        [(m.start(), "a", m) for m in _ADDRESS.finditer(doc)] + [(m.start(), "c", m) for m in _CAPTION.finditer(doc)],
        key=lambda e: e[0],
    )
    addresses = [m.start() for m in _ADDRESS.finditer(doc)]
    out: dict[str, DatasheetRegister] = {}
    pending: list[DatasheetRegister] = []
    for start, kind, m in events:
        if kind == "a":
            reg = DatasheetRegister(
                name=m.group(3),
                address=int(m.group(1), 16),
                reset_value=int(m.group(2), 16),
                reset_digits=len(m.group(2)),
                reset_provenance=prov_at(start),
            )
            pending.append(reg)
            out.setdefault(reg.name, reg)
            continue
        if m.group(3):  # "(Continued)": the rows run on through it
            continue
        after = bisect_right(addresses, m.end())
        nxt = addresses[after] if after < len(addresses) else len(doc)
        rows, complete = _rows(doc[m.end() : nxt])
        table_prov = prov_at(start, m.group(1))
        for reg in pending:
            if out.get(reg.name) is reg:
                reg.rows, reg.complete, reg.table_provenance = rows, complete, table_prov
        pending = []
    return out


def reset_conflict(reg: RegisterDefinition, sheet: DatasheetRegister | None) -> RegisterConflict | None:
    """A ``reset_value`` conflict when the structural source and the data sheet state different values.

    Only compared when the data sheet line is for the same address (a different address is another register
    or another conflict). The data sheet value keeps its ``cited`` provenance; nothing is chosen.
    """
    if sheet is None or reg.reset_value is None or sheet.address != reg.address.value:
        return None
    if sheet.reset_value == reg.reset_value:
        return None
    return RegisterConflict(
        key=reg.key(),
        attribute="reset_value",
        values=[
            ConflictingValue.model_validate({"value": hex(reg.reset_value), "provenance": reg.provenance}),
            ConflictingValue.model_validate(
                {"value": hex(sheet.reset_value), "provenance": sheet.reset_provenance.model_dump()}
            ),
        ],
    )
