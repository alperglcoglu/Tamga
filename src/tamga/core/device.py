"""Device and board models shared by MCUs and external peripheral ICs.

Layer: core. One :class:`DeviceDefinition` describes both a memory-mapped MCU and an
SPI/I2C peripheral IC. Every fact is ``Sourced`` (value + provenance); a fact absent from
the sources stays ``None`` and is never filled with a default. The validator rejects
field combinations incompatible with ``kind``/``access_model``. Related:
:mod:`tamga.core.platform_package` (manifest), :mod:`tamga.core.registers`.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from tamga.core.base import TamgaModel
from tamga.core.provenance import Provenance, Sourced

VALID_DATA_WIDTHS: frozenset[int] = frozenset({8, 16, 24, 32, 64})
MAX_ADDRESS_WIDTH_BITS = 64


class DeviceKind(StrEnum):
    """What kind of device a definition describes."""

    MCU = "mcu"
    PERIPHERAL_IC = "peripheral_ic"


class AccessModel(StrEnum):
    """How registers are reached."""

    MEMORY_MAPPED = "memory_mapped"
    SPI = "spi"
    I2C = "i2c"


class AutoIncrementMode(StrEnum):
    """Automatic register address increment behaviour on burst transfers."""

    NONE = "none"
    BY_ADDRESS_STRIDE = "by_address_stride"
    BY_DATA_WIDTH = "by_data_width"
    DEVICE_SPECIFIC = "device_specific"


class Endianness(StrEnum):
    """Byte order of multi-byte transfers or of MCU memory."""

    LITTLE = "little"
    BIG = "big"


class BusPhaseKind(StrEnum):
    """One phase of a bus transaction."""

    COMMAND = "command"
    ADDRESS = "address"
    DATA = "data"
    DUMMY = "dummy"
    STATUS = "status"


class SpiMode(StrEnum):
    """SPI clock polarity/phase mode."""

    MODE0 = "0"
    MODE1 = "1"
    MODE2 = "2"
    MODE3 = "3"


def _check_address_width(v: Sourced[int] | None) -> Sourced[int] | None:
    if v is not None and not 1 <= v.value <= MAX_ADDRESS_WIDTH_BITS:
        raise ValueError(f"register address width must be 1..{MAX_ADDRESS_WIDTH_BITS} bits")
    return v


def _check_data_width(v: Sourced[int] | None) -> Sourced[int] | None:
    if v is not None and v.value not in VALID_DATA_WIDTHS:
        raise ValueError(f"register data width must be one of {sorted(VALID_DATA_WIDTHS)} bits")
    return v


class DataWidthOverride(TamgaModel):
    """Register whose data width differs from the device default."""

    register_name: str = Field(min_length=1)
    data_width_bits: Sourced[int]

    @field_validator("data_width_bits")
    @classmethod
    def _width(cls, v: Sourced[int]) -> Sourced[int]:
        _check_data_width(v)
        return v


class RegisterAddressing(TamgaModel):
    """Register address and data widths (separate facts), stride and auto-increment."""

    address_width_bits: Sourced[int] | None = None
    default_data_width_bits: Sourced[int] | None = None
    data_width_overrides: list[DataWidthOverride] = Field(default_factory=list)
    address_stride: Sourced[int] | None = Field(
        default=None, description="Address units between consecutive registers."
    )
    auto_increment: Sourced[AutoIncrementMode] | None = None

    @field_validator("address_width_bits")
    @classmethod
    def _addr(cls, v: Sourced[int] | None) -> Sourced[int] | None:
        return _check_address_width(v)

    @field_validator("default_data_width_bits")
    @classmethod
    def _data(cls, v: Sourced[int] | None) -> Sourced[int] | None:
        return _check_data_width(v)

    @field_validator("address_stride")
    @classmethod
    def _stride(cls, v: Sourced[int] | None) -> Sourced[int] | None:
        if v is not None and v.value < 1:
            raise ValueError("address stride must be >= 1")
        return v

    def max_data_width(self) -> int | None:
        """Largest known data width, or ``None`` when no width is sourced."""
        widths = [o.data_width_bits.value for o in self.data_width_overrides]
        if self.default_data_width_bits is not None:
            widths.append(self.default_data_width_bits.value)
        return max(widths) if widths else None


class BusPhase(TamgaModel):
    """One phase of a register transaction; the list order is the wire order."""

    kind: BusPhaseKind
    width_bits: Sourced[int]
    description: str | None = None

    @field_validator("width_bits")
    @classmethod
    def _positive(cls, v: Sourced[int]) -> Sourced[int]:
        if v.value < 1:
            raise ValueError("bus phase width must be >= 1 bit")
        return v


class CommandCode(TamgaModel):
    """A named bus command code (e.g. register read / register write)."""

    name: str = Field(min_length=1)
    value: Sourced[int]


class BusProtocol(TamgaModel):
    """Bus transaction layout for SPI/I2C devices; every unknown fact stays ``None``."""

    phases: list[BusPhase] = Field(default_factory=list)
    command_codes: list[CommandCode] = Field(default_factory=list)
    spi_mode: Sourced[SpiMode] | None = None
    max_clock_hz: Sourced[int] | None = None
    i2c_address: Sourced[int] | None = None

    @field_validator("i2c_address")
    @classmethod
    def _i2c(cls, v: Sourced[int] | None) -> Sourced[int] | None:
        if v is not None and not 0 <= v.value <= 0x3FF:
            raise ValueError("I2C address must fit in 10 bits")
        return v


class CoreInfo(TamgaModel):
    """CPU core of an MCU."""

    cpu: Sourced[str]
    revision: Sourced[str] | None = None
    fpu: Sourced[bool] | None = None
    mpu: Sourced[bool] | None = None


class MemoryRegion(TamgaModel):
    """A memory region of an MCU (flash, SRAM, ...)."""

    name: str = Field(min_length=1)
    start: Sourced[int]
    size_bytes: Sourced[int]
    access: str | None = Field(default=None, description="e.g. 'rx', 'rw', 'rwx'.")


class DeviceBlock(TamgaModel):
    """Supported peripheral (MCU) or internal block (peripheral IC)."""

    name: str = Field(min_length=1)
    description: str | None = None
    provenance: Provenance


class DeviceDefinition(TamgaModel):
    """Common device model for MCUs and peripheral ICs."""

    id: str = Field(min_length=1)
    name: Sourced[str] | None = Field(default=None, description="Human-readable name, with where it came from.")
    kind: Sourced[DeviceKind]
    access_model: Sourced[AccessModel]
    register_addressing: RegisterAddressing | None = None
    bus_protocol: BusProtocol | None = None
    endianness: Sourced[Endianness] | None = None
    core: CoreInfo | None = None
    memory_regions: list[MemoryRegion] = Field(default_factory=list)
    blocks: list[DeviceBlock] = Field(default_factory=list)

    @model_validator(mode="after")
    def _compatible(self) -> DeviceDefinition:
        kind = self.kind.value
        access = self.access_model.value
        if kind is DeviceKind.MCU and access is not AccessModel.MEMORY_MAPPED:
            raise ValueError("an mcu must use access_model=memory_mapped")
        if kind is DeviceKind.PERIPHERAL_IC:
            if access is AccessModel.MEMORY_MAPPED:
                raise ValueError(
                    "memory-mapped peripheral ICs (e.g. on a parallel/FMC bus) are not supported yet "
                    "(planned); use access_model=spi or i2c"
                )
            if self.core is not None:
                raise ValueError("core is only valid for kind=mcu")
            if self.memory_regions:
                raise ValueError("memory_regions are only valid for kind=mcu")
        if access is AccessModel.MEMORY_MAPPED and self.bus_protocol is not None:
            raise ValueError("bus_protocol is only valid for spi/i2c access models")
        if self.bus_protocol is not None:
            if access is not AccessModel.SPI and self.bus_protocol.spi_mode is not None:
                raise ValueError("spi_mode is only valid for access_model=spi")
            if access is not AccessModel.I2C and self.bus_protocol.i2c_address is not None:
                raise ValueError("i2c_address is only valid for access_model=i2c")
        if kind is DeviceKind.PERIPHERAL_IC and self.endianness is not None and self.register_addressing is not None:
            widest = self.register_addressing.max_data_width()
            if widest is not None and widest <= 8:
                raise ValueError("endianness is meaningless when every register is 8 bits wide; leave it empty")
        names = [b.name for b in self.blocks]
        if len(names) != len(set(names)):
            raise ValueError("block names must be unique")
        return self


class PinAssignment(TamgaModel):
    """Signal-to-pin mapping on a board."""

    signal: str = Field(min_length=1)
    pin: str = Field(min_length=1)
    provenance: Provenance


class BoardDefinition(TamgaModel):
    """A board referencing a device by id (never copying the device definition)."""

    id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)
    clock_source: Sourced[str] | None = None
    clock_hz: Sourced[int] | None = None
    pins: list[PinAssignment] = Field(default_factory=list)
