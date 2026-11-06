"""Register model, conflict records and the RegisterDatabase contract.

Layer: core (register side of the data flow). Register source parsers produce
:class:`RegisterDefinition` objects; a :class:`RegisterDatabase` merges several sources
and records a :class:`RegisterConflict` whenever two sources disagree. Values are never
merged or chosen silently. The only link to the document side is
:meth:`RegisterDatabase.identifier_vocabulary`, handed read-only to document parsers.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.identifiers import IdentifierAlias, IdentifierRules
from tamga.core.platform_package import SourceEntry
from tamga.core.provenance import Provenance


class RegisterAccess(StrEnum):
    """Access type (CMSIS-SVD vocabulary)."""

    READ_ONLY = "read-only"
    WRITE_ONLY = "write-only"
    READ_WRITE = "read-write"
    WRITE_ONCE = "writeOnce"
    READ_WRITE_ONCE = "read-writeOnce"


class ModifiedWriteValues(StrEnum):
    """Side effect of writing a field (CMSIS-SVD vocabulary)."""

    ONE_TO_CLEAR = "oneToClear"
    ONE_TO_SET = "oneToSet"
    ONE_TO_TOGGLE = "oneToToggle"
    ZERO_TO_CLEAR = "zeroToClear"
    ZERO_TO_SET = "zeroToSet"
    ZERO_TO_TOGGLE = "zeroToToggle"
    CLEAR = "clear"
    SET = "set"
    MODIFY = "modify"


class ReadAction(StrEnum):
    """Side effect of reading a field (CMSIS-SVD vocabulary)."""

    CLEAR = "clear"
    SET = "set"
    MODIFY = "modify"
    MODIFY_EXTERNAL = "modifyExternal"


class AddressKind(StrEnum):
    """Meaning of a register address value."""

    ABSOLUTE = "absolute"
    """Memory-mapped absolute address."""
    OFFSET = "offset"
    """Memory-mapped offset from the block base address."""
    DEVICE_REGISTER = "device_register"
    """Register address on an SPI/I2C device (not a memory address)."""


class RegisterAddress(TamgaModel):
    """Address of a register together with its interpretation."""

    kind: AddressKind
    value: int = Field(ge=0)
    base_block: str | None = Field(default=None, description="Block whose base an offset is relative to.")

    @model_validator(mode="after")
    def _base(self) -> RegisterAddress:
        if self.kind is AddressKind.OFFSET and self.base_block is None:
            raise ValueError("an offset address needs base_block")
        if self.kind is not AddressKind.OFFSET and self.base_block is not None:
            raise ValueError("base_block is only valid for offset addresses")
        return self


class EnumeratedValue(TamgaModel):
    """Named value of a field."""

    name: str = Field(min_length=1)
    value: int = Field(ge=0)
    description: str | None = None


class FieldDefinition(TamgaModel):
    """Bit field of a register; ``provenance`` overrides the register's when present."""

    name: str = Field(min_length=1)
    bit_offset: int = Field(ge=0)
    bit_width: int = Field(ge=1)
    access: RegisterAccess | None = None
    modified_write_values: ModifiedWriteValues | None = None
    read_action: ReadAction | None = None
    enumerated_values: list[EnumeratedValue] = Field(default_factory=list)
    description: str | None = None
    provenance: Provenance | None = None

    @model_validator(mode="after")
    def _values_fit(self) -> FieldDefinition:
        limit = 1 << self.bit_width
        for ev in self.enumerated_values:
            if ev.value >= limit:
                raise ValueError(f"enumerated value {ev.name} does not fit in {self.bit_width} bits")
        return self


class RegisterDefinition(TamgaModel):
    """One register as described by one source; absent facts stay ``None``."""

    name: str = Field(min_length=1)
    package_id: str
    device_id: str
    block: str | None = None
    address: RegisterAddress
    data_width_bits: int | None = Field(default=None, ge=1)
    access: RegisterAccess | None = None
    fields: list[FieldDefinition] = Field(default_factory=list)
    reset_value: int | None = Field(default=None, ge=0)
    reset_mask: int | None = Field(default=None, ge=0)
    derived_from: str | None = None
    dim: int | None = Field(default=None, ge=1)
    dim_increment: int | None = Field(default=None, ge=1)
    dim_index: list[str] | None = None
    cluster: str | None = None
    description: str | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def _consistent(self) -> RegisterDefinition:
        if (self.dim is None) != (self.dim_increment is None):
            raise ValueError("dim and dim_increment must be given together")
        if self.dim_index is not None and (self.dim is None or len(self.dim_index) != self.dim):
            raise ValueError("dim_index length must equal dim")
        if self.data_width_bits is not None:
            for f in self.fields:
                if f.bit_offset + f.bit_width > self.data_width_bits:
                    raise ValueError(f"field {f.name} exceeds register width {self.data_width_bits}")
            for v in (self.reset_value, self.reset_mask):
                if v is not None and v >= 1 << self.data_width_bits:
                    raise ValueError("reset value/mask does not fit the register width")
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("field names must be unique within a register")
        return self

    def key(self) -> RegisterKey:
        """Identity used to detect the same register across sources."""
        return RegisterKey(package_id=self.package_id, device_id=self.device_id, block=self.block, name=self.name)


class RegisterKey(TamgaModel):
    """Identity of a register across sources."""

    package_id: str
    device_id: str
    block: str | None
    name: str


class ConflictingValue(TamgaModel):
    """One side of a conflict: the value as text plus where it came from."""

    value: str
    provenance: Provenance


class RegisterConflict(TamgaModel):
    """Two or more sources disagree on an attribute of the same register."""

    key: RegisterKey
    attribute: str = Field(description="Dotted path, e.g. 'address.value' or 'fields.EN.bit_offset'.")
    values: list[ConflictingValue] = Field(min_length=2)


class IdentifierVocabulary(TamgaModel):
    """Read-only set of identifiers handed from the register side to document parsers.

    ``rules`` are the package's naming conventions (``PackageInfo.identifier_rules()``).
    """

    package_id: str
    names: frozenset[str] = Field(default_factory=frozenset)
    rules: IdentifierRules = Field(default_factory=IdentifierRules)
    aliases: tuple[IdentifierAlias, ...] = Field(
        default=(), description="Source-defined equivalences (e.g. SVD dim/dimIndex expansion)."
    )


class RegisterQueryResult(TamgaModel):
    """Lookup result: all matching definitions plus the conflicts among them."""

    registers: list[RegisterDefinition] = Field(default_factory=list)
    conflicts: list[RegisterConflict] = Field(default_factory=list)


@runtime_checkable
class RegisterDatabase(Protocol):
    """Single query interface over all register sources of the loaded packages."""

    def sources(self) -> Sequence[SourceEntry]:
        """Source entries merged into this database."""
        ...

    def lookup(
        self,
        name: str,
        *,
        package_id: str | None = None,
        device_id: str | None = None,
        block: str | None = None,
    ) -> RegisterQueryResult:
        """Find registers by name (exact or normalized); conflicts are always returned."""
        ...

    def registers(self, *, package_id: str, device_id: str, block: str | None = None) -> Sequence[RegisterDefinition]:
        """All registers of a device (optionally one block)."""
        ...

    def conflicts(self) -> Sequence[RegisterConflict]:
        """Every conflict recorded while merging sources."""
        ...

    def aliases(self, package_id: str) -> Sequence[IdentifierAlias]:
        """Identifier equivalences defined by the sources (e.g. SVD dim expansion), with provenance.

        Only source-defined equivalences are returned; a bracket index (``X[1]``) is never
        assumed equal to a numbered name (``X1``) without one.
        """
        ...

    def identifier_vocabulary(self, package_id: str) -> IdentifierVocabulary:
        """Names known on the register side, for document parsers (read-only)."""
        ...
