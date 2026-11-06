"""Register source parser for ADI generated C headers (``adi_bitp_bitm`` dialect).

Layer: sources/registers. The naming patterns were taken from the AD5940/AD5941 library header
(``ad5940.h`` of the vendor's ``ad5940lib``); nothing here is specific to one device:

| Macro | Meaning |
|---|---|
| banner comment with a single upper-case word (``AFE``) | block (register group) name |
| ``REG_<BLOCK>_<REG>  0x...`` | register address |
| ``REG_<BLOCK>_<REG>_RESET  0x...`` (or ``RSTVAL_<BLOCK>_<REG>``) | reset value of ``<REG>`` |
| ``BITP_<BLOCK>_<REG>_<FIELD>  n`` | bit position of a field |
| ``BITM_<BLOCK>_<REG>_<FIELD>  0x...`` or ``(_ADI_MSK_3(0x..., 0x...U, type))`` | bit mask of a field |
| ``ENUM_<BLOCK>_<REG>_<NAME>`` with comment ``FIELD: text`` | named (in-place) value of ``FIELD`` |
| ``SPICMD_<NAME>  0x..`` | SPI command code (reported as a hint, not a register) |

TODO(verify): the patterns were derived from one vendor header (ad5940lib, library version
0.2.1). ``<REG>`` is the longest known register name that prefixes the macro remainder; a block
is a banner title that also prefixes ``REG_`` macros (without banners the first token after
``REG_`` is the block). ``_ADI_MSK_3``'s first argument is taken as the mask.

The header states no register width, so ``data_width_bits`` stays empty and the coverage report
lists it. Addresses are emitted as ``absolute``: the dialect is shared by memory-mapped MCUs and
SPI devices, and the package builder relabels them from the device's ``access_model``. Field
position and width come from two macros (BITP + BITM), so a field's provenance is *derived* from
both lines; enumerated values add their ``ENUM_`` lines. Macros that fit no pattern are reported
as unrecognized content, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from tamga.core.device import CommandCode, DeviceBlock
from tamga.core.enums import SourceKind, SourceSubFormat
from tamga.core.parsers import ParseContext, RegisterParseResult, UnrecognizedContent
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, LineRange, Provenance, Sourced
from tamga.core.registers import (
    AddressKind,
    EnumeratedValue,
    FieldDefinition,
    RegisterAddress,
    RegisterDefinition,
)
from tamga.core.structured_log import log_source_access
from tamga.sources.registers.c_macros import Macro, eval_int, scan_banners, scan_macros
from tamga.sources.registers.hints import SourceHints

_ADI_MSK = re.compile(r"_ADI_MSK_3\s*\(\s*([^,()]+?)\s*,")
_BLOCK_TITLE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_ENUM_FIELD = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:")
_REG_LINE = re.compile(r"^\s*#\s*define\s+REG_\w+\s+\(?\s*0[xX][0-9A-Fa-f]+", re.M)
_BITP_LINE = re.compile(r"^\s*#\s*define\s+BITP_\w+\s+\d", re.M)
_BITM_LINE = re.compile(r"^\s*#\s*define\s+BITM_\w+\s", re.M)
_MAX_TEXT_BYTES = 64 * 1024 * 1024


def read_text(path: Path) -> str | None:
    """Text of a header file, or ``None`` for binary/unreadable files."""
    try:
        data = path.read_bytes()[:_MAX_TEXT_BYTES]
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _value(macro: Macro) -> int | None:
    m = _ADI_MSK.search(macro.value)
    return eval_int(m.group(1) if m else macro.value)


@dataclass
class _Reg:
    block: str
    name: str
    address: int
    macro: Macro
    reset: tuple[int, Macro] | None = None
    bitp: dict[str, tuple[int, Macro]] = field(default_factory=dict)
    bitm: dict[str, tuple[int, Macro]] = field(default_factory=dict)
    enums: dict[str, list[tuple[str, int, Macro]]] = field(default_factory=dict)


def _unrecognized(macro: Macro, reason: str) -> UnrecognizedContent:
    excerpt = f"#define {macro.name} {macro.value}".strip()[:500]
    return UnrecognizedContent(lines=LineRange(start=macro.line, end=macro.end_line), excerpt=excerpt, reason=reason)


def _contiguous(mask: int) -> tuple[int, int] | None:
    if mask <= 0:
        return None
    pos = (mask & -mask).bit_length() - 1
    shifted = mask >> pos
    if shifted & (shifted + 1):
        return None
    return pos, shifted.bit_length()


class AdiBitpBitmHeaderParser:
    """ADI ``REG_/BITP_/BITM_`` header parser (see module docstring)."""

    parser_id = "c_header.adi_bitp_bitm"
    source_kinds = frozenset({SourceKind.C_HEADER})
    sub_format = SourceSubFormat.ADI_BITP_BITM

    def can_parse(self, path: Path) -> float:
        """Score by content: REG_ addresses plus BITP_/BITM_ field macros."""
        text = read_text(path)
        if text is None:
            return 0.0
        regs = len(_REG_LINE.findall(text))
        bitp = len(_BITP_LINE.findall(text))
        bitm = len(_BITM_LINE.findall(text))
        if regs and bitp and bitm:
            return 0.9
        if regs and (bitp or bitm):
            return 0.6
        return 0.3 if regs else 0.0

    def parse(self, path: Path, context: ParseContext) -> RegisterParseResult:
        """Registers of ``path`` with ``file:line`` provenance."""
        return self.parse_with_hints(path, context)[0]

    def _prov(self, context: ParseContext, first: int, last: int) -> DocumentProvenance:
        return DocumentProvenance(
            source_kind=SourceKind.C_HEADER,
            file=context.relative_path,
            source_hash=context.source_hash,
            lines=LineRange(start=first, end=last),
        )

    def parse_with_hints(self, path: Path, context: ParseContext) -> tuple[RegisterParseResult, SourceHints]:
        """Parse registers, fields, reset values, blocks and SPI command codes."""
        text = read_text(path)
        if text is None:
            raise ValueError(f"{context.relative_path}: not a text file")
        log_source_access(context.relative_path, lines=(1, text.count("\n") + 1))
        macros = [m for m in scan_macros(text) if not m.function_like]
        unrecognized = [_unrecognized(m, "function-like macro") for m in scan_macros(text) if m.function_like]
        reg_macros = [m for m in macros if m.name.startswith("REG_")]
        banners = {b.title: b for b in scan_banners(text) if _BLOCK_TITLE.match(b.title)}
        blocks = sorted(
            (t for t in banners if any(m.name.startswith(f"REG_{t}_") for m in reg_macros)), key=len, reverse=True
        )
        if not blocks:
            blocks = sorted(
                {m.name[4:].split("_", 1)[0] for m in reg_macros if "_" in m.name[4:]}, key=len, reverse=True
            )

        def split_block(rest: str) -> tuple[str, str] | None:
            for b in blocks:
                if rest.startswith(b + "_") and len(rest) > len(b) + 1:
                    return b, rest[len(b) + 1 :]
            return None

        regs: dict[tuple[str, str], _Reg] = {}
        resets: list[tuple[str, str, Macro]] = []
        handled: set[int] = set()
        for m in reg_macros:
            parts = split_block(m.name[4:])
            if parts is None:
                continue
            block, name = parts
            if name.endswith("_RESET"):
                resets.append((block, name[: -len("_RESET")], m))
                continue
            value = _value(m)
            if value is None:
                unrecognized.append(_unrecognized(m, "register address is not an integer"))
                handled.add(id(m))
                continue
            regs[(block, name)] = _Reg(block, name, value, m)
            handled.add(id(m))
        for block, name, m in resets:
            handled.add(id(m))
            value = _value(m)
            reg = regs.get((block, name))
            if reg is None or value is None:
                unrecognized.append(_unrecognized(m, "reset value without a matching register address"))
                continue
            reg.reset = (value, m)
        for m in macros:
            if m.name.startswith("RSTVAL_"):
                parts = split_block(m.name[len("RSTVAL_") :])
                reg = regs.get(parts) if parts else None
                value = _value(m)
                handled.add(id(m))
                if reg is None or value is None:
                    unrecognized.append(_unrecognized(m, "reset value without a matching register address"))
                else:
                    reg.reset = (value, m)

        names_by_block: dict[str, list[str]] = {}
        for block, name in regs:
            names_by_block.setdefault(block, []).append(name)
        for names in names_by_block.values():
            names.sort(key=len, reverse=True)

        def split_reg(rest: str) -> tuple[_Reg, str] | None:
            parts = split_block(rest)
            if parts is None:
                return None
            block, tail = parts
            for name in names_by_block.get(block, []):
                if tail.startswith(name + "_") and len(tail) > len(name) + 1:
                    return regs[(block, name)], tail[len(name) + 1 :]
            return None

        commands: list[CommandCode] = []
        for m in macros:
            if id(m) in handled or m.name.startswith("REG_"):
                if m.name.startswith("REG_") and id(m) not in handled:
                    unrecognized.append(_unrecognized(m, "REG_ macro outside every known block"))
                continue
            kind = m.name.split("_", 1)[0]
            if kind in ("BITP", "BITM", "ENUM"):
                target = split_reg(m.name[len(kind) + 1 :])
                value = _value(m)
                if target is None or value is None:
                    unrecognized.append(_unrecognized(m, f"{kind}_ macro without a matching register or integer value"))
                    continue
                reg, fname = target
                if kind == "BITP":
                    reg.bitp[fname] = (value, m)
                elif kind == "BITM":
                    reg.bitm[fname] = (value, m)
                else:
                    fm = _ENUM_FIELD.match(m.comment)
                    if fm is None:
                        unrecognized.append(_unrecognized(m, "ENUM_ macro whose comment names no field"))
                        continue
                    reg.enums.setdefault(fm.group(1), []).append((fname, value, m))
                continue
            if m.name.startswith("SPICMD_"):
                value = _value(m)
                if value is not None:
                    commands.append(
                        CommandCode(
                            name=m.name[len("SPICMD_") :],
                            value=Sourced[int](value=value, provenance=self._prov(context, m.line, m.end_line)),
                        )
                    )
                    continue
            unrecognized.append(_unrecognized(m, "macro does not follow the REG_/BITP_/BITM_/ENUM_ patterns"))

        registers = [self._register(r, context, unrecognized) for r in regs.values()]
        hints = SourceHints(
            vendor_prefixes=[f"REG_{b}_" for b in sorted(names_by_block)],
            blocks=[
                DeviceBlock(
                    name=b,
                    provenance=self._prov(context, banners[b].line, banners[b].line)
                    if b in banners
                    else self._prov(
                        context, regs[(b, names_by_block[b][0])].macro.line, regs[(b, names_by_block[b][0])].macro.line
                    ),
                )
                for b in sorted(names_by_block)
            ],
            command_codes=commands,
        )
        result = RegisterParseResult(
            registers=registers, unrecognized=unrecognized, detected_sub_format=SourceSubFormat.ADI_BITP_BITM
        )
        return result, hints

    def _register(
        self, reg: _Reg, context: ParseContext, unrecognized: list[UnrecognizedContent]
    ) -> RegisterDefinition:
        fields: list[FieldDefinition] = []
        for fname in sorted(set(reg.bitp) | set(reg.bitm), key=lambda f: -(reg.bitp.get(f, (0, None))[0] or 0)):
            pos = reg.bitp.get(fname)
            mask = reg.bitm.get(fname)
            if mask is None:
                assert pos is not None
                unrecognized.append(_unrecognized(pos[1], "BITP_ without BITM_: field width unknown"))
                continue
            span = _contiguous(mask[0])
            if span is None:
                unrecognized.append(_unrecognized(mask[1], "BITM_ mask is not a contiguous bit run"))
                continue
            offset, width = span
            if pos is not None and pos[0] != offset:
                unrecognized.append(_unrecognized(pos[1], f"BITP_ ({pos[0]}) disagrees with BITM_ mask (bit {offset})"))
                continue
            based: list[Provenance] = [self._prov(context, mask[1].line, mask[1].end_line)]
            if pos is not None:
                based.insert(0, self._prov(context, pos[1].line, pos[1].end_line))
            values: list[EnumeratedValue] = []
            for ename, evalue, emacro in reg.enums.pop(fname, []):
                shifted = evalue >> offset
                if evalue & ~(((1 << width) - 1) << offset) or ename in {v.name for v in values}:
                    unrecognized.append(_unrecognized(emacro, f"ENUM_ value does not fit field {fname}"))
                    continue
                values.append(EnumeratedValue(name=ename, value=shifted, description=emacro.comment or None))
                based.append(self._prov(context, emacro.line, emacro.end_line))
            rule = (
                "bit_offset from BITP_, bit_width = popcount(BITM_ mask)"
                if pos
                else "bit_offset/bit_width from BITM_ mask"
            )
            fields.append(
                FieldDefinition(
                    name=fname,
                    bit_offset=offset,
                    bit_width=width,
                    enumerated_values=values,
                    description=mask[1].comment or None,
                    provenance=DerivedProvenance(rule=rule + ("; values from ENUM_" if values else ""), based_on=based),
                )
            )
        for fname, items in reg.enums.items():
            for _, _, emacro in items:
                unrecognized.append(_unrecognized(emacro, f"ENUM_ names unknown field {fname}"))
        lines = [reg.macro.line, reg.macro.end_line]
        if reg.reset is not None:
            lines += [reg.reset[1].line, reg.reset[1].end_line]
        if max(lines) - min(lines) <= 3:
            prov: Provenance = self._prov(context, min(lines), max(lines))
        else:
            assert reg.reset is not None
            prov = DerivedProvenance(
                rule="address from REG_ macro, reset value from its _RESET macro",
                based_on=[
                    self._prov(context, reg.macro.line, reg.macro.end_line),
                    self._prov(context, reg.reset[1].line, reg.reset[1].end_line),
                ],
            )
        description = reg.macro.comment
        if description.startswith(reg.block + " "):
            description = description[len(reg.block) + 1 :]
        return RegisterDefinition(
            name=reg.name,
            package_id=context.package_id,
            device_id=context.device_id or "",
            block=reg.block,
            address=RegisterAddress(kind=AddressKind.ABSOLUTE, value=reg.address),
            reset_value=reg.reset[0] if reg.reset is not None else None,
            fields=fields,
            description=description.strip() or None,
            provenance=prov,
        )
