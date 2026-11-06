"""Schema of the hand-written ``register_json`` source format.

Layer: core (register side). ``register_json`` lets an engineer transcribe registers from
a datasheet when no SVD/header exists. Each register must cite the datasheet id, revision
and a page, so the resulting register definitions are never unsourced. The parser for this
format (a later phase) converts entries into :class:`tamga.core.registers.RegisterDefinition`.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.registers import (
    AddressKind,
    EnumeratedValue,
    ModifiedWriteValues,
    ReadAction,
    RegisterAccess,
)

REGISTER_JSON_SCHEMA_VERSION = "1"


class DatasheetReference(TamgaModel):
    """Mandatory datasheet citation of one register entry."""

    doc_id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    pdf_page: int | None = Field(default=None, ge=1)
    printed_page: str | None = Field(default=None, min_length=1)
    table: str | None = None
    section: str | None = None

    @model_validator(mode="after")
    def _page(self) -> DatasheetReference:
        if self.pdf_page is None and self.printed_page is None:
            raise ValueError("a datasheet reference needs pdf_page or printed_page")
        return self


class RegisterJsonField(TamgaModel):
    """Bit field entry."""

    name: str = Field(min_length=1)
    bit_offset: int = Field(ge=0)
    bit_width: int = Field(ge=1)
    access: RegisterAccess | None = None
    modified_write_values: ModifiedWriteValues | None = None
    read_action: ReadAction | None = None
    enumerated_values: list[EnumeratedValue] = Field(default_factory=list)
    description: str | None = None
    datasheet: DatasheetReference | None = Field(
        default=None, description="Overrides the register citation for this field."
    )


class RegisterJsonEntry(TamgaModel):
    """One register entry; ``datasheet`` is required."""

    name: str = Field(min_length=1)
    block: str | None = None
    address: int = Field(ge=0)
    address_kind: AddressKind
    base_block: str | None = None
    data_width_bits: int | None = Field(default=None, ge=1)
    access: RegisterAccess | None = None
    reset_value: int | None = Field(default=None, ge=0)
    reset_mask: int | None = Field(default=None, ge=0)
    fields: list[RegisterJsonField] = Field(default_factory=list)
    description: str | None = None
    datasheet: DatasheetReference


class RegisterJsonDocument(TamgaModel):
    """Top-level ``register_json`` file."""

    schema_version: str = REGISTER_JSON_SCHEMA_VERSION
    device_id: str = Field(min_length=1)
    registers: list[RegisterJsonEntry] = Field(min_length=1)
