"""Register source parser for CMSIS-SVD files, built on the ``cmsis-svd`` package (0.6.x).

Layer: sources/registers. Behaviour of cmsis-svd 0.6 relied on (checked against
``tests/fixtures/fake_mcu.svd`` in ``tests/test_register_parsers.py``):

* ``SVDParser.for_xml_file(path).get_device()`` returns the device model with ``derivedFrom``
  already resolved: a derived peripheral carries copies of its parent's registers.
* A ``dim`` register array appears as an ``SVDRegisterArray`` whose ``registers`` are the
  expanded elements (``X%s`` → ``X0``, ``X1``...), each with ``dim_index`` and ``dim_increment``.
* A cluster appears as ``SVDRegisterCluster`` whose registers are named ``<CLUSTER>_<REG>`` with
  offsets already relative to the peripheral.

Every register and field keeps ``access``, ``modifiedWriteValues`` and ``readAction``. Each
element of a ``dim`` expansion gets a source-defined alias ``X[i]`` = ``Xi`` (rule 8 of
:mod:`tamga.core.identifiers`); registers copied through ``derivedFrom`` get a derived
provenance naming both peripherals. Provenance is the SVD path ``peripheral/register[/field]``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tamga.core.device import DeviceBlock
from tamga.core.enums import SourceKind
from tamga.core.identifiers import AliasRule, IdentifierAlias
from tamga.core.parsers import ParseContext, RegisterParseResult, UnrecognizedContent
from tamga.core.provenance import DerivedProvenance, DocumentProvenance, Provenance
from tamga.core.registers import (
    AddressKind,
    EnumeratedValue,
    FieldDefinition,
    ModifiedWriteValues,
    ReadAction,
    RegisterAccess,
    RegisterAddress,
    RegisterDefinition,
)
from tamga.core.structured_log import log_source_access
from tamga.sources.registers.hints import SourceHints


def _enum_value(raw: Any, enum: Any) -> Any:
    if raw is None:
        return None
    value = getattr(raw, "value", raw)
    try:
        return enum(value)
    except ValueError:
        return None


class SvdParser:
    """CMSIS-SVD parser (see module docstring)."""

    parser_id = "svd"
    source_kinds = frozenset({SourceKind.SVD})

    def can_parse(self, path: Path) -> float:
        """XML with a ``<device>`` root holding ``<peripherals>``."""
        try:
            head = path.read_bytes()[:65536].decode("utf-8", errors="replace")
        except OSError:
            return 0.0
        if "<device" in head and "<peripherals" in head:
            return 0.95
        return 0.3 if "<device" in head and "<peripheral" in head else 0.0

    def parse(self, path: Path, context: ParseContext) -> RegisterParseResult:
        """Registers with SVD path provenance."""
        return self.parse_with_hints(path, context)[0]

    def _prov(self, context: ParseContext, svd_path: str) -> DocumentProvenance:
        return DocumentProvenance(
            source_kind=SourceKind.SVD, file=context.relative_path, source_hash=context.source_hash, svd_path=svd_path
        )

    def parse_with_hints(self, path: Path, context: ParseContext) -> tuple[RegisterParseResult, SourceHints]:
        """Parse peripherals, registers, fields and dim aliases."""
        from cmsis_svd.parser import SVDParser

        device = SVDParser.for_xml_file(str(path)).get_device()
        log_source_access(context.relative_path)
        registers: list[RegisterDefinition] = []
        aliases: list[IdentifierAlias] = []
        blocks: list[DeviceBlock] = []
        unrecognized: list[UnrecognizedContent] = []
        for periph in self._peripherals(device.peripherals or []):
            pname = str(periph.name)
            blocks.append(
                DeviceBlock(name=pname, description=periph.description, provenance=self._prov(context, pname))
            )
            base = periph.base_address
            for reg, cluster in self._flatten(periph.registers or []):
                rpath = f"{pname}/{reg.name}"
                prov: Provenance = self._prov(context, rpath)
                if periph.derived_from:
                    prov = DerivedProvenance(
                        rule=f"{pname} derivedFrom {periph.derived_from}; base address of {pname}",
                        based_on=[self._prov(context, pname), self._prov(context, f"{periph.derived_from}/{reg.name}")],
                    )
                if base is None or reg.address_offset is None:
                    unrecognized.append(UnrecognizedContent(excerpt=rpath, reason="register without an address"))
                    continue
                fields = [self._field(f, f"{rpath}/{f.name}", context) for f in (reg.fields or [])]
                # resetValue/resetMask may be inherited from the device level (32 bits); SVD applies
                # them to the register's own size, so they are limited to that width.
                width_mask = (1 << int(reg.size)) - 1 if reg.size else None
                reset_value = (
                    reg.reset_value & width_mask if reg.reset_value is not None and width_mask else reg.reset_value
                )
                reset_mask = (
                    reg.reset_mask & width_mask if reg.reset_mask is not None and width_mask else reg.reset_mask
                )
                registers.append(
                    RegisterDefinition(
                        name=str(reg.name),
                        package_id=context.package_id,
                        device_id=context.device_id or "",
                        block=pname,
                        address=RegisterAddress(kind=AddressKind.ABSOLUTE, value=int(base) + int(reg.address_offset)),
                        data_width_bits=reg.size,
                        access=_enum_value(reg.access, RegisterAccess),
                        fields=fields,
                        reset_value=reset_value,
                        reset_mask=reset_mask,
                        cluster=cluster,
                        description=reg.description,
                        provenance=prov,
                    )
                )
                index = reg.dim_index
                if index and reg.dim_increment:
                    suffix = next((str(i) for i in index if str(reg.name).endswith(str(i))), None)
                    if suffix is not None and not any(a.canonical == str(reg.name) for a in aliases):
                        stem = str(reg.name)[: -len(suffix)]
                        aliases.append(
                            IdentifierAlias(
                                alias=f"{stem}[{suffix}]",
                                canonical=str(reg.name),
                                rule=AliasRule.SVD_DIM_EXPANSION,
                                provenance=self._prov(context, rpath),
                            )
                        )
        result = RegisterParseResult(registers=registers, unrecognized=unrecognized)
        return result, SourceHints(blocks=blocks, aliases=aliases)

    def _peripherals(self, items: list[Any]) -> list[Any]:
        """Peripherals with ``dim`` peripheral arrays expanded (``SVDPeripheralArray.peripherals``)."""
        out: list[Any] = []
        for item in items:
            if type(item).__name__ == "SVDPeripheralArray":
                out.extend(item.peripherals or [])
            else:
                out.append(item)
        return out

    def _flatten(self, items: list[Any], cluster: str | None = None) -> list[tuple[Any, str | None]]:
        out: list[tuple[Any, str | None]] = []
        for item in items:
            kind = type(item).__name__
            if kind == "SVDRegister":
                out.append((item, cluster))
            elif kind == "SVDRegisterArray":
                out.extend(self._flatten(item.registers or [], cluster))
            else:
                out.extend(self._flatten(item.registers or [], getattr(item, "name", None) or cluster))
        return out

    def _field(self, f: Any, svd_path: str, context: ParseContext) -> FieldDefinition:
        values = [
            EnumeratedValue(name=str(e.name), value=int(e.value), description=e.description)
            for group in (f.enumerated_values or [])
            for e in (group.enumerated_values or [])
            if e.value is not None
        ]
        return FieldDefinition(
            name=str(f.name),
            bit_offset=int(f.bit_offset),
            bit_width=int(f.bit_width),
            access=_enum_value(f.access, RegisterAccess),
            modified_write_values=_enum_value(f.modified_write_values, ModifiedWriteValues),
            read_action=_enum_value(f.read_action, ReadAction),
            enumerated_values=values,
            description=f.description,
            provenance=self._prov(context, svd_path),
        )
