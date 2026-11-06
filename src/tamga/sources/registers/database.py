"""In-memory RegisterDatabase that merges several register sources and records conflicts.

Layer: sources/registers. Implements :class:`tamga.core.registers.RegisterDatabase`. Every
source's definitions are kept as they are (one definition per source); when two sources define
the same register (same package, device, block and name) and disagree on an attribute that both
state, a :class:`~tamga.core.registers.RegisterConflict` is recorded with both values and their
provenance. A value stated by only one source is not a conflict, and nothing is chosen silently.

Compared attributes: ``address.kind``, ``address.value``, ``data_width_bits``, ``access``,
``reset_value``, ``reset_mask`` and, per field present in both, ``bit_offset``, ``bit_width``
and ``access``. A field present in only one source is not a conflict.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from tamga.core.identifiers import AliasTable, IdentifierAlias, IdentifierRules
from tamga.core.lookup_policy import resolve_register_name
from tamga.core.platform_package import SourceEntry
from tamga.core.registers import (
    ConflictingValue,
    IdentifierVocabulary,
    RegisterConflict,
    RegisterDefinition,
    RegisterKey,
    RegisterQueryResult,
)


def _fmt(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return str(value)
    if isinstance(value, int):
        return hex(value)
    return str(getattr(value, "value", value))


def _attributes(reg: RegisterDefinition) -> dict[str, tuple[object, object]]:
    """Attribute path → (value, provenance) for every stated attribute."""
    out: dict[str, tuple[object, object]] = {
        "address.kind": (reg.address.kind, reg.provenance),
        "address.value": (reg.address.value, reg.provenance),
    }
    for name in ("data_width_bits", "access", "reset_value", "reset_mask"):
        value = getattr(reg, name)
        if value is not None:
            out[name] = (value, reg.provenance)
    for f in reg.fields:
        prov = f.provenance or reg.provenance
        out[f"fields.{f.name}.bit_offset"] = (f.bit_offset, prov)
        out[f"fields.{f.name}.bit_width"] = (f.bit_width, prov)
        if f.access is not None:
            out[f"fields.{f.name}.access"] = (f.access, prov)
    return out


class MergedRegisterDatabase:
    """RegisterDatabase over the parse results of one or more packages."""

    def __init__(self) -> None:
        self._sources: list[SourceEntry] = []
        self._defs: dict[RegisterKey, list[RegisterDefinition]] = {}
        self._aliases: dict[str, list[IdentifierAlias]] = {}
        self._rules: dict[str, IdentifierRules] = {}
        self._blocks: dict[str, set[str]] = {}
        self._conflicts: list[RegisterConflict] | None = None

    def set_rules(self, package_id: str, rules: IdentifierRules) -> None:
        """Naming rules of a package (from ``PackageInfo.identifier_rules()``)."""
        self._rules[package_id] = rules

    def add_source(
        self,
        package_id: str,
        source: SourceEntry,
        registers: Iterable[RegisterDefinition],
        aliases: Iterable[IdentifierAlias] = (),
        blocks: Iterable[str] = (),
    ) -> None:
        """Add one source's registers, source-defined aliases and block names to ``package_id``."""
        self._sources.append(source)
        for reg in registers:
            if reg.package_id != package_id:
                raise ValueError(f"register {reg.name} belongs to {reg.package_id!r}, not {package_id!r}")
            self._defs.setdefault(reg.key(), []).append(reg)
            if reg.block:
                self._blocks.setdefault(package_id, set()).add(reg.block)
        self._aliases.setdefault(package_id, []).extend(aliases)
        self._blocks.setdefault(package_id, set()).update(blocks)
        self._conflicts = None

    def _all(self) -> list[RegisterDefinition]:
        return [d for defs in self._defs.values() for d in defs]

    def sources(self) -> Sequence[SourceEntry]:
        """Source entries merged into this database."""
        return list(self._sources)

    def conflicts(self) -> Sequence[RegisterConflict]:
        """Every attribute on which two sources disagree."""
        if self._conflicts is None:
            self._conflicts = [c for key in self._defs for c in self._conflicts_of(key)]
        return list(self._conflicts)

    def _conflicts_of(self, key: RegisterKey) -> list[RegisterConflict]:
        defs = self._defs[key]
        if len(defs) < 2:
            return []
        stated: dict[str, list[tuple[object, object]]] = {}
        for d in defs:
            for attr, pair in _attributes(d).items():
                stated.setdefault(attr, []).append(pair)
        out: list[RegisterConflict] = []
        for attr, pairs in stated.items():
            if len(pairs) < 2 or len({_fmt(v) for v, _ in pairs}) < 2:
                continue
            out.append(
                RegisterConflict(
                    key=key,
                    attribute=attr,
                    values=[ConflictingValue.model_validate({"value": _fmt(v), "provenance": p}) for v, p in pairs],
                )
            )
        return out

    def lookup(
        self,
        name: str,
        *,
        package_id: str | None = None,
        device_id: str | None = None,
        block: str | None = None,
    ) -> RegisterQueryResult:
        """Identity matches of ``name`` (never partial ones) with their conflicts."""
        regs: list[RegisterDefinition] = []
        keys: list[RegisterKey] = []
        packages = sorted({k.package_id for k in self._defs} if package_id is None else {package_id})
        for pkg in packages:
            candidates = [
                k
                for k in self._defs
                if k.package_id == pkg
                and (device_id is None or k.device_id == device_id)
                and (block is None or k.block == block)
            ]
            resolution = resolve_register_name(
                name,
                {k.name for k in candidates},
                self._rules.get(pkg, IdentifierRules()),
                AliasTable(self._aliases.get(pkg, []), self._rules.get(pkg, IdentifierRules())),
            )
            found = {m.name for m in resolution.results}
            for k in candidates:
                if k.name in found:
                    keys.append(k)
                    regs.extend(self._defs[k])
        conflicts = [c for k in keys for c in self._conflicts_of(k)]
        return RegisterQueryResult(registers=regs, conflicts=conflicts)

    def registers(self, *, package_id: str, device_id: str, block: str | None = None) -> Sequence[RegisterDefinition]:
        """All definitions of a device (optionally one block)."""
        return [
            d
            for k, defs in self._defs.items()
            if k.package_id == package_id and k.device_id == device_id and (block is None or k.block == block)
            for d in defs
        ]

    def register_keys(self) -> list[RegisterKey]:
        """Every distinct register identity."""
        return list(self._defs)

    def aliases(self, package_id: str) -> Sequence[IdentifierAlias]:
        """Source-defined identifier equivalences of a package."""
        return list(self._aliases.get(package_id, []))

    def identifier_vocabulary(self, package_id: str) -> IdentifierVocabulary:
        """Register, field and block names of a package plus its naming rules and aliases."""
        names: set[str] = set(self._blocks.get(package_id, set()))
        for k, defs in self._defs.items():
            if k.package_id != package_id:
                continue
            names.add(k.name)
            for d in defs:
                names.update(f.name for f in d.fields)
        return IdentifierVocabulary(
            package_id=package_id,
            names=frozenset(names),
            rules=self._rules.get(package_id, IdentifierRules()),
            aliases=tuple(self._aliases.get(package_id, [])),
        )
