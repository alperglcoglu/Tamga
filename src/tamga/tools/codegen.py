"""``register_generate_header``: C register access code generated only from sourced facts.

Layer: tools. Every constant is preceded by its provenance comment (e.g. ``/* [fake_ic.h:1234] */``); a
width derived heuristically says so in the comment. Two modes:

* **memory_mapped**: ``<stdint.h>``, ``volatile`` access macros on absolute addresses, masks in the
  ``(1UL << n)`` form (multi-bit fields ``(0x<ones>UL << n)``).
* **bus_port** (spi/i2c): static inline accessor functions that call the project's transaction-level
  port API (``codegen.port``): one register access = one port call; the call's status is checked against
  ``status_ok`` and returned unchanged. The port API itself is **not** generated: only its prototypes, in
  a second header ``<name>_port.h``. Read-modify-write helpers are generated per writable field.

Rules for both modes:

* a field or register that ANY source states as read-only gets no write helper (sources stating nothing do
  not override it); a register whose access no source states gets marked write functions and a
  ``FACT_MISSING`` warning. "Any source" includes the data sheet's register detail tables (``cited``,
  :mod:`tamga.platform.datasheet_registers`); the comment cites the source that states read-only;
* a register whose reset value differs between the structural source and the data sheet gets no reset
  constant: both values are shown with their sources in a comment, plus a ``SOURCE_CONFLICT`` warning;
* a write-1-to-clear field gets a ``w1c_`` helper that writes only its own mask (never read-modify-write,
  which would clear the other pending flags); a read-to-clear field gets an ``rc_`` getter; both are
  marked in comments;
* a register whose width no source states gets constants only, no access code, and a ``FACT_MISSING``
  warning; a register with a source conflict gets nothing and a ``SOURCE_CONFLICT`` warning;
* bus_port needs the device's register address width; without it no accessor is generated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tamga.core.config import PortApiConfig
from tamga.core.device import AccessModel
from tamga.core.enums import Confidence, Profile, ResultStatus, weakest_confidence
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError, WarningCode
from tamga.core.provenance import (
    DerivedProvenance,
    DocumentProvenance,
    Provenance,
    Sourced,
    confidence_of,
    format_provenance,
)
from tamga.core.registers import (
    AddressKind,
    FieldDefinition,
    ModifiedWriteValues,
    ReadAction,
    RegisterAccess,
    RegisterDefinition,
)
from tamga.core.tool_names import ToolName
from tamga.platform.build import width_status
from tamga.platform.datasheet_registers import DatasheetRegister, reset_conflict
from tamga.tools.context import LoadedDevice, ToolContext
from tamga.tools.models import (
    GeneratedHeaderItem,
    HeaderMode,
    RegisterGenerateHeaderInput,
    RegisterGenerateHeaderOutput,
)

PORT_ROLES = ("ctx", "addr", "addr_width_bits", "value", "data_width_bits")
"""Parameter names the port signature templates must use (the context parameter may have any name)."""
_RO = {RegisterAccess.READ_ONLY}
_W1C = {ModifiedWriteValues.ONE_TO_CLEAR}


def _ident(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")


def _comment(p: Provenance) -> str:
    text = format_provenance(p).replace("*/", "* /")
    if confidence_of(p) is Confidence.HEURISTIC:
        text = "heuristic " + text
    return f"/* {text} */"


def _mask_expr(f: FieldDefinition) -> str:
    if f.bit_width == 1:
        return f"(1UL << {f.bit_offset}U)"
    return f"(0x{(1 << f.bit_width) - 1:X}UL << {f.bit_offset}U)"


def _ctype(bits: int) -> str:
    return "uint8_t" if bits <= 8 else "uint16_t" if bits <= 16 else "uint32_t" if bits <= 32 else "uint64_t"


@dataclass
class _Gen:
    macro: str
    func: str
    lines: list[str] = field(default_factory=list)
    warnings: list[EnvelopeWarning] = field(default_factory=list)
    generated: list[str] = field(default_factory=list)
    bases: list[Provenance] = field(default_factory=list)
    ro_origin: dict[tuple[str, str | None], Provenance] = field(default_factory=dict)
    sheets: dict[str, DatasheetRegister] = field(default_factory=dict)

    def ro_comment(self, reg: str, fld: str | None, what: str) -> str:
        prov = self.ro_origin.get((reg, fld))
        source = f" per {format_provenance(prov).replace('*/', '* /')}" if prov is not None else ""
        return f"/* {what} is read-only{source}: no write {'function' if fld is None else 'helper'} */"

    def define(self, name: str, value: str, prov: Provenance, note: str = "") -> None:
        self.lines.append(_comment(prov) + (f" /* {note} */" if note else ""))
        self.lines.append(f"#define {name} {value}")

    def warn(self, code: ErrorCode | WarningCode, message: str, component: str) -> None:
        self.warnings.append(EnvelopeWarning(code=code, message=message, component=component))


def _field_constants(g: _Gen, reg: RegisterDefinition, rname: str) -> None:
    for f in reg.fields:
        prov = f.provenance or reg.provenance
        fname = f"{rname}_{_ident(f.name).upper()}"
        marks: list[str] = []
        if f.access in _RO:
            marks.append("read-only")
        if f.modified_write_values in _W1C:
            marks.append("write-1-to-clear")
        if f.read_action is ReadAction.CLEAR:
            marks.append("read-to-clear")
        g.define(f"{fname}_POS", f"{f.bit_offset}U", prov, ", ".join(marks))
        g.define(f"{fname}_MSK", _mask_expr(f), prov)


def _register_constants(g: _Gen, reg: RegisterDefinition, width: Sourced[int] | None) -> str:
    rname = f"{g.macro}{_ident(reg.name).upper()}"
    g.lines.append("")
    g.lines.append(f"/* ---- {reg.name}{f' ({reg.block})' if reg.block else ''} ---- */")
    g.define(f"{rname}_ADDR", f"0x{reg.address.value:X}UL", reg.provenance, reg.address.kind.value)
    if width is not None:
        g.define(f"{rname}_WIDTH", f"{width.value}U", width.provenance)
    conflict = reset_conflict(reg, g.sheets.get(reg.name))
    if conflict is not None:
        g.lines.append(f"/* reset value of {reg.name}: sources disagree, no {rname}_RESET constant is generated: */")
        for v in conflict.values:
            g.lines.append(f"/*   {v.value} {format_provenance(v.provenance).replace('*/', '* /')} */")
        g.warn(
            ErrorCode.SOURCE_CONFLICT,
            f"{reg.name} reset value: "
            + "; ".join(f"{v.value} {format_provenance(v.provenance)}" for v in conflict.values)
            + "; no reset constant generated",
            reg.name,
        )
    elif reg.reset_value is not None:
        g.define(f"{rname}_RESET", f"0x{reg.reset_value:X}UL", reg.provenance)
    _field_constants(g, reg, rname)
    return rname


def _field_writable(f: FieldDefinition, reg: RegisterDefinition) -> bool:
    return f.access not in _RO and reg.access not in _RO


# --- memory mapped -----------------------------------------------------------------------------
def _mm_access(g: _Gen, reg: RegisterDefinition, rname: str, width: Sourced[int]) -> None:
    ctype = _ctype(width.value)
    g.lines.append(f"#define {rname} (*(volatile {ctype} *){rname}_ADDR)")
    rc = any(f.read_action is ReadAction.CLEAR for f in reg.fields)
    note = " /* read-to-clear fields: reading clears them */" if rc else ""
    g.lines.append(f"#define {rname}_READ() ({rname}){note}")
    if reg.access in _RO:
        g.lines.append(g.ro_comment(reg.name, None, reg.name).replace("write function", "write macro"))
        return
    if reg.access is None:
        g.lines.append(
            f"/* access of {reg.name} is stated by no structural source: check the datasheet before writing */"
        )
    g.lines.append(f"#define {rname}_WRITE(v) ({rname} = ({ctype})(v))")
    for f in reg.fields:
        fname = f"{rname}_{_ident(f.name).upper()}"
        if not _field_writable(f, reg):
            g.lines.append(g.ro_comment(reg.name, f.name, f.name))
        elif f.modified_write_values in _W1C:
            g.lines.append(f"/* {f.name} is write-1-to-clear: writes only its own mask, never read-modify-write */")
            g.lines.append(f"#define {rname}_W1C_{_ident(f.name).upper()}() ({rname} = ({ctype}){fname}_MSK)")
        else:
            g.lines.append(
                f"#define {fname}_SET(v) ({rname} = ({ctype})(({rname} & ~{fname}_MSK) | "
                f"(((uint32_t)(v) << {fname}_POS) & {fname}_MSK)))"
            )


# --- bus port ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class _PortCall:
    template: str
    params: list[str]


def _port_params(signature: str, port: PortApiConfig, which: str) -> list[str]:
    """Roles of the template's parameters in order; raises ``ValueError`` for an unknown parameter."""
    filled = signature.format(
        status_type=port.status_type, read_fn=port.read_fn, write_fn=port.write_fn, context_type=port.context_type
    )
    m = re.search(r"\((.*)\)\s*$", filled)
    if m is None:
        raise ValueError(f"codegen.port.{which}_signature has no parameter list")
    roles: list[str] = []
    for raw in m.group(1).split(","):
        p = raw.strip()
        if p.replace(" ", "").startswith(port.context_type.replace(" ", "")):
            roles.append("ctx")
            continue
        name = re.findall(r"[A-Za-z_]\w*", p)[-1] if re.findall(r"[A-Za-z_]\w*", p) else ""
        if name not in PORT_ROLES:
            raise ValueError(
                f"codegen.port.{which}_signature parameter {p!r}: name it one of {list(PORT_ROLES)} so the generator "
                "knows what to pass"
            )
        roles.append(name)
    return roles


def _prototype(signature: str, port: PortApiConfig) -> str:
    return (
        signature.format(
            status_type=port.status_type, read_fn=port.read_fn, write_fn=port.write_fn, context_type=port.context_type
        )
        + ";"
    )


def _call(fn: str, roles: list[str], args: dict[str, str]) -> str:
    return f"{fn}({', '.join(args[r] for r in roles)})"


def _bus_access(
    g: _Gen,
    reg: RegisterDefinition,
    rname: str,
    width: Sourced[int],
    port: PortApiConfig,
    read_roles: list[str],
    write_roles: list[str],
    addr_width_macro: str,
) -> None:
    ctype = _ctype(width.value)
    lname = f"{g.func}{_ident(reg.name).lower()}"
    st, ok, cx = port.status_type, port.status_ok, port.context_type
    rc = any(f.read_action is ReadAction.CLEAR for f in reg.fields)
    base = {
        "ctx": "ctx",
        "addr": f"{rname}_ADDR",
        "addr_width_bits": addr_width_macro,
        "data_width_bits": f"{rname}_WIDTH",
    }
    g.lines.append(f"/* Reads {reg.name}: one port call (one register access); returns the port status. */")
    if rc:
        g.lines.append("/* read-to-clear fields: this read clears them */")
    g.lines += [
        f"static inline {st} {lname}_read({cx} ctx, {ctype} *value)",
        "{",
        "    uint32_t raw = 0U;",
        f"    {st} status = {_call(port.read_fn, read_roles, {**base, 'value': '&raw'})};",
        f"    if (status != ({ok})) {{",
        "        return status;",
        "    }",
        f"    *value = ({ctype})raw;",
        "    return status;",
        "}",
    ]
    for f in reg.fields:
        if f.read_action is ReadAction.CLEAR:
            fname = f"{rname}_{_ident(f.name).upper()}"
            g.lines += [
                f"/* {f.name} is read-to-clear: reading the register clears it */",
                f"static inline {st} {lname}_rc_{_ident(f.name).lower()}({cx} ctx, uint32_t *field_value)",
                "{",
                f"    {ctype} reg = 0U;",
                f"    {st} status = {lname}_read(ctx, &reg);",
                f"    if (status != ({ok})) {{",
                "        return status;",
                "    }",
                f"    *field_value = ((uint32_t)reg & {fname}_MSK) >> {fname}_POS;",
                "    return status;",
                "}",
            ]
    if reg.access in _RO:
        g.lines.append(g.ro_comment(reg.name, None, reg.name))
        return
    if reg.access is None:
        g.lines.append(
            f"/* access of {reg.name} is stated by no structural source: check the datasheet before writing */"
        )
    g.lines += [
        f"/* Writes {reg.name}: one port call (one register access); returns the port status. */",
        f"static inline {st} {lname}_write({cx} ctx, {ctype} value)",
        "{",
        f"    return {_call(port.write_fn, write_roles, {**base, 'value': '(uint32_t)value'})};",
        "}",
    ]
    for f in reg.fields:
        fname = f"{rname}_{_ident(f.name).upper()}"
        fl = _ident(f.name).lower()
        if not _field_writable(f, reg):
            g.lines.append(g.ro_comment(reg.name, f.name, f.name))
            continue
        if f.modified_write_values in _W1C:
            g.lines += [
                f"/* {f.name} is write-1-to-clear: writes only its own mask, never read-modify-write */",
                f"static inline {st} {lname}_w1c_{fl}({cx} ctx)",
                "{",
                f"    return {lname}_write(ctx, ({ctype}){fname}_MSK);",
                "}",
            ]
            continue
        g.lines += [
            f"/* Read-modify-write of {f.name}: two port calls (read, then write); not atomic on the device. */",
            f"static inline {st} {lname}_set_{fl}({cx} ctx, uint32_t field_value)",
            "{",
            f"    {ctype} reg = 0U;",
            f"    {st} status = {lname}_read(ctx, &reg);",
            f"    if (status != ({ok})) {{",
            "        return status;",
            "    }",
            f"    reg = ({ctype})(((uint32_t)reg & ~{fname}_MSK) | ((field_value << {fname}_POS) & {fname}_MSK));",
            f"    return {lname}_write(ctx, reg);",
            "}",
        ]


def _guard(name: str) -> str:
    return _ident(name).upper() + "_"


def _wrap(name: str, body: list[str], includes: list[str], doc: list[str]) -> str:
    guard = _guard(name)
    head = ["/*", *(f" * {line}".rstrip() for line in doc), " */", f"#ifndef {guard}", f"#define {guard}", ""]
    head += [f"#include {i}" for i in includes] + [""]
    return "\n".join([*head, *body, "", f"#endif /* {guard} */", ""])


def _port_header(port_name: str, port: PortApiConfig, regs_name: str) -> str:
    body: list[str] = []
    m = re.match(r"\s*(struct|union|enum)\s+([A-Za-z_]\w*)", port.context_type)
    if m and m.group(1) != "enum":
        body.append(f"{m.group(1)} {m.group(2)}; /* defined by the port implementation */")
        body.append("")
    body += [
        "/* Reads one register: one call is one indivisible register access. Returns status_ok "
        f"({port.status_ok}) on success; any other value is a port error and is returned unchanged. */",
        _prototype(port.read_signature, port),
        "",
        "/* Writes one register: one call is one indivisible register access. */",
        _prototype(port.write_signature, port),
    ]
    doc = [
        f"{port_name}: port API used by {regs_name}. Only prototypes: the implementation belongs to the",
        "target project (SPI/I2C driver, chip select, locking). Generated from codegen.port of the project config.",
        "",
        "Contract: one register access = one port call, indivisible. The number of chip-select cycles inside",
        "the call is device-specific; document it, with its source, next to the implementation. The status",
        "code is returned to the caller unchanged.",
    ]
    return _wrap(port_name, body, ["<stdint.h>"], doc)


def _strictest_access(reg: RegisterDefinition, definitions: list[RegisterDefinition], g: _Gen) -> RegisterDefinition:
    """``reg`` with the access every source states: read-only when ANY source says read-only.

    Sources are the structural definitions and the data sheet's register detail table (``cited``): a complete
    table whose rows are all ``R`` makes the register read-only; a row with the field's exact position and
    width and access ``R`` makes the field read-only.

    Two sources stating different access values are a SOURCE_CONFLICT (nothing is generated for that register);
    this covers the case where one source states read-only and another states nothing, so the order in which
    sources were merged never decides whether a write helper exists.
    """
    access = reg.access
    ro = [r for r in definitions if r.access in _RO]
    sheet = g.sheets.get(reg.name)
    if sheet is not None and sheet.address != reg.address.value:
        sheet = None
    if ro:
        access = RegisterAccess.READ_ONLY
        g.ro_origin[(reg.name, None)] = ro[0].provenance
    elif sheet is not None and sheet.read_only and sheet.table_provenance is not None:
        access = RegisterAccess.READ_ONLY
        g.ro_origin[(reg.name, None)] = sheet.table_provenance
        stated = sorted({r.access.value for r in definitions if r.access is not None})
        if stated:
            g.warn(
                ErrorCode.SOURCE_CONFLICT,
                f"{reg.name}: access {', '.join(stated)} in the structural source, read-only in "
                f"{format_provenance(sheet.table_provenance)}; treated as read-only (no write code)",
                reg.name,
            )
    elif access is None:
        access = next((r.access for r in definitions if r.access is not None), None)
    fields: list[FieldDefinition] = []
    for f in reg.fields:
        same = [x for r in definitions for x in r.fields if x.name == f.name]
        update: dict[str, object] = {}
        ro_fields = [(r, x) for r in definitions for x in r.fields if x.name == f.name and x.access in _RO]
        row = sheet.row_access(f.bit_offset, f.bit_width) if sheet is not None else None
        if ro_fields:
            update["access"] = RegisterAccess.READ_ONLY
            g.ro_origin[(reg.name, f.name)] = ro_fields[0][1].provenance or ro_fields[0][0].provenance
        elif row is not None and row.access == "R" and sheet is not None and sheet.table_provenance is not None:
            update["access"] = RegisterAccess.READ_ONLY
            g.ro_origin[(reg.name, f.name)] = sheet.table_provenance
        elif f.access is None:
            update["access"] = next((x.access for x in same if x.access is not None), None)
        for attr in ("modified_write_values", "read_action"):
            if getattr(f, attr) is None:
                update[attr] = next((getattr(x, attr) for x in same if getattr(x, attr) is not None), None)
        fields.append(f.model_copy(update=update) if update else f)
    return reg.model_copy(update={"access": access, "fields": fields})


def _select(
    ctx: ToolContext, d: LoadedDevice, params: RegisterGenerateHeaderInput, g: _Gen
) -> list[RegisterDefinition]:
    db = ctx.build(d.package).database
    chosen: dict[tuple[str | None, str], RegisterDefinition] = {}
    conflicted: set[tuple[str | None, str]] = set()
    for name in params.registers:
        res = db.lookup(name, package_id=d.package.id, device_id=d.device_id)
        if not res.registers:
            g.warn(
                ErrorCode.REGISTER_NOT_FOUND,
                f"{name}: no structural source defines it; nothing generated (use {ToolName.DOC_SEARCH.value})",
                name,
            )
        for r in res.registers:
            chosen.setdefault((r.block, r.name), r)
        conflicted |= {(c.key.block, c.key.name) for c in res.conflicts}
    known_blocks = {r.block for r in db.registers(package_id=d.package.id, device_id=d.device_id)}
    for block in params.blocks:
        if block not in known_blocks:
            g.warn(ErrorCode.REGISTER_NOT_FOUND, f"block {block}: no register of the device belongs to it", block)
            continue
        for r in db.registers(package_id=d.package.id, device_id=d.device_id, block=block):
            chosen.setdefault((r.block, r.name), r)
    conflicted |= {(c.key.block, c.key.name) for c in db.conflicts() if c.key.device_id == d.device_id}
    every = db.registers(package_id=d.package.id, device_id=d.device_id)
    merged: dict[tuple[str | None, str], RegisterDefinition] = {}
    for key, reg in chosen.items():
        defs = [r for r in every if (r.block, r.name) == key] or [reg]
        base = next((r for r in defs if r.data_width_bits is not None), defs[0])  # width keeps its own source
        merged[key] = _strictest_access(base, defs, g)
    chosen = merged
    out: list[RegisterDefinition] = []
    for key, reg in sorted(chosen.items(), key=lambda kv: (kv[1].address.value, kv[1].name)):
        if key in conflicted:
            g.warn(
                ErrorCode.SOURCE_CONFLICT,
                f"{reg.name}: sources disagree; nothing generated (see {ToolName.REGISTER_LOOKUP.value})",
                reg.name,
            )
            continue
        out.append(reg)
    return out


def _roots(p: Provenance) -> list[DocumentProvenance]:
    if isinstance(p, DocumentProvenance):
        return [p]
    if isinstance(p, DerivedProvenance):
        return [r for b in p.based_on for r in _roots(b)]
    return []


def _file_level(bases: list[Provenance]) -> list[Provenance]:
    out: dict[str, Provenance] = {}
    for b in bases:
        for r in _roots(b):
            out.setdefault(
                r.file,
                DocumentProvenance(
                    source_kind=r.source_kind,
                    file=r.file,
                    source_hash=r.source_hash,
                    doc_id=r.doc_id,
                    revision=r.revision,
                ),
            )
    return list(out.values())


def register_generate_header(ctx: ToolContext, params: RegisterGenerateHeaderInput) -> RegisterGenerateHeaderOutput:
    """Generate the header(s) (see module docstring)."""
    profile = ctx.profile(params.profile)
    found = ctx.find(params.package, params.device)
    if not found:
        error = ToolError.of(
            ErrorCode.PACKAGE_NOT_FOUND,
            f"no loaded package {params.package!r} with device {params.device!r}",
            hint=f"Call {ToolName.PLATFORM_INFO.value} for the loaded packages and devices.",
        )
        return RegisterGenerateHeaderOutput.failure(error, profile)
    d = found[0]
    device = d.package.manifest.device(d.device_id)
    assert device is not None
    access = device.access_model.value
    mode = params.mode
    if mode is HeaderMode.AUTO:
        mode = HeaderMode.MEMORY_MAPPED if access is AccessModel.MEMORY_MAPPED else HeaderMode.BUS_PORT
    if (mode is HeaderMode.MEMORY_MAPPED) != (access is AccessModel.MEMORY_MAPPED):
        error = ToolError.of(
            ErrorCode.INVALID_ARGUMENT,
            f"mode {mode.value} does not fit device {d.device_id} (access_model {access.value})",
            hint="Use mode=auto, or memory_mapped only for memory-mapped devices and bus_port only for spi/i2c.",
        )
        return RegisterGenerateHeaderOutput.failure(error, profile)
    codegen = ctx.config.codegen
    port = codegen.port
    read_roles: list[str] = []
    write_roles: list[str] = []
    if mode is HeaderMode.BUS_PORT:
        if port is None:
            error = ToolError.of(
                ErrorCode.CONFIG_INVALID,
                "codegen.port is required to generate access code for spi/i2c devices",
                hint="Add codegen.port (read_fn, write_fn, context_type, status_type, status_ok, signatures).",
            )
            return RegisterGenerateHeaderOutput.failure(error, profile)
        try:
            read_roles = _port_params(port.read_signature, port, "read")
            write_roles = _port_params(port.write_signature, port, "write")
        except ValueError as exc:
            return RegisterGenerateHeaderOutput.failure(ToolError.of(ErrorCode.CONFIG_INVALID, str(exc)), profile)
    g = _Gen(macro=codegen.macro_prefix, func=codegen.function_prefix)
    g.sheets = ctx.datasheet_registers(d.package)
    regs = _select(ctx, d, params, g)
    stem = params.header_name[: -len(".h")]
    port_name = f"{stem}_port.h"
    addr_width_macro = f"{g.macro}ADDR_WIDTH_BITS"
    addr_width_ok = True
    if mode is HeaderMode.BUS_PORT:
        aw = device.register_addressing.address_width_bits if device.register_addressing else None
        if aw is None:
            addr_width_ok = False
            g.warn(
                WarningCode.FACT_MISSING,
                f"no source states the register address width of {d.device_id}; constants only, no accessor "
                f"functions (look it up with {ToolName.DOC_SEARCH.value})",
                d.device_id,
            )
        else:
            g.define(addr_width_macro, f"{aw.value}U", aw.provenance, "register address width")
            g.bases.append(aw.provenance)
    for reg in regs:
        width, lost = width_status(d.package, reg)
        if reg.address.kind is AddressKind.OFFSET and mode is HeaderMode.MEMORY_MAPPED:
            g.warn(WarningCode.FACT_MISSING, f"{reg.name}: offset address without a sourced base address", reg.name)
            continue
        rname = _register_constants(g, reg, width)
        g.bases.append(reg.provenance)
        g.generated.append(reg.name)
        if width is None:
            g.warn(
                WarningCode.FACT_MISSING,
                f"{reg.name}: data width not used ({lost}); constants only, no access code"
                if lost
                else f"{reg.name}: no source states its data width; constants only, no access code",
                reg.name,
            )
            continue
        g.bases.append(width.provenance)
        if width.value > 32:
            g.warn(WarningCode.FACT_MISSING, f"{reg.name}: {width.value}-bit access is not generated", reg.name)
            continue
        if mode is HeaderMode.MEMORY_MAPPED:
            _mm_access(g, reg, rname, width)
        elif addr_width_ok:
            assert port is not None
            _bus_access(g, reg, rname, width, port, read_roles, write_roles, addr_width_macro)
    unknown_access = [r.name for r in regs if r.access is None and r.name in g.generated]
    if unknown_access:
        shown = ", ".join(unknown_access[:8]) + (" …" if len(unknown_access) > 8 else "")
        g.warn(
            WarningCode.FACT_MISSING,
            f"access (read-only / read-write) of {len(unknown_access)} register(s) is stated by no structural source: "
            f"{shown}; write functions are generated and marked, check the datasheet "
            f"({ToolName.DOC_SEARCH.value}) before writing",
            "access",
        )
    if not g.generated:
        error = ToolError.of(
            ErrorCode.REGISTER_NOT_FOUND,
            "none of the selected registers can be generated",
            hint="; ".join(w.message for w in g.warnings) or "select registers listed by register_lookup",
        )
        return RegisterGenerateHeaderOutput.failure(error, profile)
    rule = f"{mode.value} access code generated from register sources by {ToolName.REGISTER_GENERATE_HEADER.value}"
    bases = g.bases if profile is Profile.FULL else _file_level(g.bases)
    prov = DerivedProvenance(rule=rule, based_on=bases)
    includes = ["<stdint.h>"] + ([f'"{port_name}"'] if mode is HeaderMode.BUS_PORT else [])
    doc = [
        f"{params.header_name}: {d.device_id} registers ({mode.value}), package {d.package.id} "
        f"{d.package.manifest.package.version}.",
        f"Generated by {ToolName.REGISTER_GENERATE_HEADER.value}; every constant carries its source.",
        "Do not edit by hand.",
    ]
    items = [
        GeneratedHeaderItem(
            header_name=params.header_name,
            mode=mode,
            content=_wrap(params.header_name, g.lines, includes, doc),
            registers=g.generated,
            provenance=prov,
        )
    ]
    if mode is HeaderMode.BUS_PORT:
        assert port is not None
        port_prov = DerivedProvenance(
            rule=f"port prototypes from codegen.port of {ctx.config_path.name}", based_on=[prov]
        )
        items.append(
            GeneratedHeaderItem(
                header_name=port_name,
                mode=mode,
                content=_port_header(port_name, port, params.header_name),
                registers=[],
                provenance=port_prov,
            )
        )
    status = ResultStatus.PARTIAL if g.warnings else ResultStatus.OK
    return RegisterGenerateHeaderOutput(
        status=status,
        confidence=weakest_confidence([confidence_of(b) for b in g.bases]),
        profile=profile,
        items=items,
        warnings=g.warnings,
        provenance=[prov],
    )
