"""Register source parser for CMSIS-style device headers (``cmsis`` dialect).

Layer: sources/registers. Recognized patterns (no full C parsing):

| Pattern | Meaning |
|---|---|
| ``typedef struct { __IO uint32_t CR1; ... } TIM_TypeDef;`` | register layout of a peripheral type; offsets follow member order and type sizes (``uint8/16/32/64_t``), arrays (``[n]``) and ``RESERVED`` members advance the offset |
| ``__I``/``__IM`` → read-only, ``__O``/``__OM`` → write-only, ``__IO``/``__IOM`` → read-write | register access |
| ``#define TIM2_BASE (APB1PERIPH_BASE + 0x0000UL)`` | base address (integer expression over earlier macros) |
| ``#define TIM2 ((TIM_TypeDef *) TIM2_BASE)`` | peripheral instance |
| ``#define TIM_CR1_CEN_Pos (0U)`` / ``#define TIM_CR1_CEN_Msk (0x1UL << TIM_CR1_CEN_Pos)`` | field position and mask of register ``CR1`` of type ``TIM`` |

An instance register is named ``<INSTANCE>_<MEMBER>`` (``TIM2_CR1``) with block ``<INSTANCE>``
and an absolute address derived from base + offset; a type without instances yields offset
registers (``TIM_CR1``, base block ``TIM``). The register width is the member type width, which
the header states explicitly. An ``Address offset: 0x..`` comment that disagrees with the computed
offset is reported, never silently preferred. Nested structs/unions and unknown member types are
reported as unrecognized.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from tamga.core.device import DeviceBlock
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.parsers import ParseContext, RegisterParseResult, UnrecognizedContent
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, LineRange, Provenance
from tamga.core.registers import (
    AddressKind,
    FieldDefinition,
    RegisterAccess,
    RegisterAddress,
    RegisterDefinition,
)
from tamga.core.structured_log import log_source_access
from tamga.sources.registers.adi_header import read_text
from tamga.sources.registers.c_macros import Macro, eval_int, scan_macros
from tamga.sources.registers.hints import SourceHints

_STRUCT = re.compile(r"typedef\s+struct\s*\{(?P<body>.*?)\}\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)_TypeDef\s*;", re.S)
_MEMBER = re.compile(
    r"^\s*(?P<qual>__IOM|__IM|__OM|__IO|__I|__O|volatile\s+const|volatile|const)?\s*"
    r"(?P<type>u?int(?:8|16|32|64)_t)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?:\[(?P<dim>[^\]]+)\])?\s*;"
    r"(?P<comment>.*)$"
)
_OFFSET_COMMENT = re.compile(r"Address offset:\s*(0[xX][0-9A-Fa-f]+)")
_INSTANCE = re.compile(r"^\(\s*\(\s*(?P<type>[A-Za-z_][A-Za-z0-9_]*)_TypeDef\s*\*\s*\)\s*(?P<base>[^)]+?)\s*\)$")
_SIZES = {
    "uint8_t": 1,
    "int8_t": 1,
    "uint16_t": 2,
    "int16_t": 2,
    "uint32_t": 4,
    "int32_t": 4,
    "uint64_t": 8,
    "int64_t": 8,
}
_ACCESS = {
    "__I": RegisterAccess.READ_ONLY,
    "__IM": RegisterAccess.READ_ONLY,
    "volatile const": RegisterAccess.READ_ONLY,
    "__O": RegisterAccess.WRITE_ONLY,
    "__OM": RegisterAccess.WRITE_ONLY,
    "__IO": RegisterAccess.READ_WRITE,
    "__IOM": RegisterAccess.READ_WRITE,
}


@dataclass(frozen=True)
class _Member:
    name: str
    size: int
    offset: int
    dim: int | None
    access: RegisterAccess | None
    line: int


def _layout(name: str, body: str, first_line: int, unrecognized: list[UnrecognizedContent]) -> list[_Member]:
    members: list[_Member] = []
    offset = 0
    for i, raw in enumerate(body.splitlines()):
        line = raw.strip()
        if not line or line.startswith(("/*", "*", "//")):
            continue
        m = _MEMBER.match(line)
        lineno = first_line + i
        if m is None:
            unrecognized.append(
                UnrecognizedContent(
                    lines=LineRange(start=lineno, end=lineno),
                    excerpt=line[:500],
                    reason=f"struct member of {name}_TypeDef not understood",
                )
            )
            return members
        size = _SIZES[m.group("type")]
        offset = (offset + size - 1) // size * size
        dim = eval_int(m.group("dim")) if m.group("dim") else None
        claimed = _OFFSET_COMMENT.search(m.group("comment") or "")
        if claimed is not None and int(claimed.group(1), 16) != offset:
            unrecognized.append(
                UnrecognizedContent(
                    lines=LineRange(start=lineno, end=lineno),
                    excerpt=line[:500],
                    reason=f"comment says offset {claimed.group(1)}, layout gives {offset:#x}",
                )
            )
        if not m.group("name").upper().startswith("RESERVED"):
            qual = " ".join((m.group("qual") or "").split())
            members.append(_Member(m.group("name"), size, offset, dim, _ACCESS.get(qual), lineno))
        offset += size * (dim or 1)
    return members


class CmsisHeaderParser:
    """CMSIS device header parser (see module docstring)."""

    parser_id = "c_header.cmsis"
    source_kinds = frozenset({SourceKind.C_HEADER})
    sub_format = SourceSubFormat.CMSIS

    def can_parse(self, path: Path) -> float:
        """Score by content: ``_TypeDef`` structs plus ``_Pos``/``_Msk`` field macros."""
        text = read_text(path)
        if text is None:
            return 0.0
        structs = len(_STRUCT.findall(text))
        fields = len(re.findall(r"#\s*define\s+\w+_Pos\b", text))
        if structs and fields:
            return 0.9
        return 0.4 if structs else 0.0

    def parse(self, path: Path, context: ParseContext) -> RegisterParseResult:
        """Registers of ``path`` with ``file:line`` provenance."""
        return self.parse_with_hints(path, context)[0]

    def _prov(self, context: ParseContext, first: int, last: int | None = None) -> DocumentProvenance:
        return DocumentProvenance(
            source_kind=SourceKind.C_HEADER,
            file=context.relative_path,
            source_hash=context.source_hash,
            lines=LineRange(start=first, end=last or first),
        )

    def parse_with_hints(self, path: Path, context: ParseContext) -> tuple[RegisterParseResult, SourceHints]:
        """Parse types, instances, base addresses and fields."""
        text = read_text(path)
        if text is None:
            raise ValueError(f"{context.relative_path}: not a text file")
        log_source_access(context.relative_path, lines=(1, text.count("\n") + 1))
        unrecognized: list[UnrecognizedContent] = []
        types: dict[str, tuple[list[_Member], int]] = {}
        for m in _STRUCT.finditer(text):
            first = text.count("\n", 0, m.start("body")) + 1
            types[m.group("name")] = (_layout(m.group("name"), m.group("body"), first, unrecognized), first)
        macros = [m for m in scan_macros(text) if not m.function_like]
        values: dict[str, int] = {}
        by_name: dict[str, Macro] = {}
        instances: list[tuple[str, str, Macro]] = []
        for mac in macros:
            by_name[mac.name] = mac
            v = eval_int(mac.value, values)
            if v is not None:
                values[mac.name] = v
                continue
            inst = _INSTANCE.match(mac.value)
            if inst is not None and inst.group("type") in types:
                instances.append((mac.name, inst.group("type"), mac))
        fields_by_type: dict[tuple[str, str], list[FieldDefinition]] = {}
        for tname, (members, _) in types.items():
            for member in members:
                prefix = f"{tname}_{member.name}_"
                found: list[FieldDefinition] = []
                for mac in macros:
                    if not (mac.name.startswith(prefix) and mac.name.endswith("_Msk")):
                        continue
                    fname = mac.name[len(prefix) : -len("_Msk")]
                    mask = values.get(mac.name)
                    pos_mac = by_name.get(f"{prefix}{fname}_Pos")
                    if mask is None or mask <= 0 or fname in {f.name for f in found}:
                        continue
                    offset = (mask & -mask).bit_length() - 1
                    width = (mask >> offset).bit_length()
                    if (mask >> offset) & ((mask >> offset) + 1) or (
                        pos_mac is not None and values.get(pos_mac.name) != offset
                    ):
                        unrecognized.append(
                            UnrecognizedContent(
                                lines=LineRange(start=mac.line, end=mac.end_line),
                                excerpt=f"#define {mac.name} {mac.value}"[:500],
                                reason="_Msk is not a contiguous run starting at _Pos",
                            )
                        )
                        continue
                    based: list[Provenance] = [self._prov(context, mac.line, mac.end_line)]
                    if pos_mac is not None:
                        based.insert(0, self._prov(context, pos_mac.line, pos_mac.end_line))
                    found.append(
                        FieldDefinition(
                            name=fname,
                            bit_offset=offset,
                            bit_width=width,
                            description=mac.comment or None,
                            provenance=DerivedProvenance(rule="field from _Pos/_Msk macros", based_on=based),
                        )
                    )
                width_bits = member.size * 8
                for f in [f for f in found if f.bit_offset + f.bit_width > width_bits]:
                    found.remove(f)
                    unrecognized.append(
                        UnrecognizedContent(
                            lines=LineRange(start=member.line, end=member.line),
                            excerpt=f"{tname}_{member.name}_{f.name}",
                            reason=f"field exceeds the {width_bits}-bit member type",
                        )
                    )
                fields_by_type[(tname, member.name)] = found
        registers: list[RegisterDefinition] = []
        blocks: list[DeviceBlock] = []
        used_types: set[str] = set()
        for inst_name, tname, inst_mac in instances:
            members, _ = types[tname]
            base_expr = _INSTANCE.match(inst_mac.value)
            assert base_expr is not None
            base = eval_int(base_expr.group("base"), values)
            base_mac = by_name.get(base_expr.group("base").strip())
            if base is None:
                unrecognized.append(
                    UnrecognizedContent(
                        lines=LineRange(start=inst_mac.line, end=inst_mac.end_line),
                        excerpt=f"#define {inst_name} {inst_mac.value}"[:500],
                        reason="instance base address is not an integer expression",
                    )
                )
                continue
            used_types.add(tname)
            blocks.append(DeviceBlock(name=inst_name, provenance=self._prov(context, inst_mac.line, inst_mac.end_line)))
            for member in members:
                reg_based: list[Provenance] = [self._prov(context, inst_mac.line, inst_mac.end_line)]
                if base_mac is not None:
                    reg_based.append(self._prov(context, base_mac.line, base_mac.end_line))
                reg_based.append(self._prov(context, member.line))
                registers.append(
                    self._register(
                        f"{inst_name}_{member.name}",
                        inst_name,
                        RegisterAddress(kind=AddressKind.ABSOLUTE, value=base + member.offset),
                        member,
                        fields_by_type[(tname, member.name)],
                        DerivedProvenance(
                            rule=f"address = {inst_name} base + offset of {member.name} in {tname}_TypeDef",
                            based_on=reg_based,
                        ),
                        context,
                    )
                )
        for tname, (members, _) in types.items():
            if tname in used_types:
                continue
            for member in members:
                registers.append(
                    self._register(
                        f"{tname}_{member.name}",
                        tname,
                        RegisterAddress(kind=AddressKind.OFFSET, value=member.offset, base_block=tname),
                        member,
                        fields_by_type[(tname, member.name)],
                        self._prov(context, member.line),
                        context,
                    )
                )
        result = RegisterParseResult(
            registers=registers, unrecognized=unrecognized, detected_sub_format=SourceSubFormat.CMSIS
        )
        # Instance names (TIM2_) are not vendor prefixes: stripping them would make "CR1" equal to
        # every instance's CR1. No prefix is proposed for this dialect.
        return result, SourceHints(blocks=blocks)

    def _register(
        self,
        name: str,
        block: str,
        address: RegisterAddress,
        member: _Member,
        fields: list[FieldDefinition],
        prov: Provenance,
        context: ParseContext,
    ) -> RegisterDefinition:
        return RegisterDefinition(
            name=name,
            package_id=context.package_id,
            device_id=context.device_id or "",
            block=block,
            address=address,
            data_width_bits=member.size * 8,
            access=member.access,
            fields=fields,
            dim=member.dim,
            dim_increment=member.size if member.dim is not None else None,
            provenance=prov,
        )
