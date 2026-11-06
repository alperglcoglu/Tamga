"""Tests of DeviceDefinition compatibility rules and of unsourced facts staying empty."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tamga.core.device import DeviceDefinition
from tests.factories import mcu_device, sourced, spi_device


def test_spi_peripheral_valid() -> None:
    d = DeviceDefinition.model_validate(spi_device())
    assert d.register_addressing is not None
    assert d.register_addressing.address_width_bits is not None
    assert d.register_addressing.address_width_bits.value == 12
    assert d.register_addressing.default_data_width_bits is not None
    assert d.register_addressing.default_data_width_bits.value == 16


def test_unsourced_spi_mode_and_clock_stay_empty() -> None:
    d = DeviceDefinition.model_validate(spi_device())
    assert d.bus_protocol is not None
    assert d.bus_protocol.spi_mode is None
    assert d.bus_protocol.max_clock_hz is None
    assert d.endianness is None


def test_mcu_valid() -> None:
    d = DeviceDefinition.model_validate(mcu_device())
    assert d.memory_regions[0].name == "FLASH"


def test_peripheral_ic_with_memory_regions_rejected() -> None:
    data = spi_device()
    data["memory_regions"] = mcu_device()["memory_regions"]
    with pytest.raises(ValidationError, match="memory_regions"):
        DeviceDefinition.model_validate(data)


def test_peripheral_ic_with_core_rejected() -> None:
    data = spi_device()
    data["core"] = {"cpu": sourced("fake-core")}
    with pytest.raises(ValidationError, match="core"):
        DeviceDefinition.model_validate(data)


@pytest.mark.parametrize(("kind", "access"), [("mcu", "spi"), ("peripheral_ic", "memory_mapped")])
def test_kind_access_model_mismatch_rejected(kind: str, access: str) -> None:
    data = spi_device() if kind == "peripheral_ic" else mcu_device()
    data["access_model"] = sourced(access)
    with pytest.raises(ValidationError):
        DeviceDefinition.model_validate(data)


def test_bus_protocol_on_memory_mapped_rejected() -> None:
    data = mcu_device()
    data["bus_protocol"] = {}
    with pytest.raises(ValidationError, match="bus_protocol"):
        DeviceDefinition.model_validate(data)


def test_spi_mode_on_i2c_rejected_and_i2c_address_on_spi_rejected() -> None:
    i2c = spi_device()
    i2c["access_model"] = sourced("i2c")
    i2c["bus_protocol"] = {"spi_mode": sourced("0")}
    with pytest.raises(ValidationError, match="spi_mode"):
        DeviceDefinition.model_validate(i2c)
    spi = spi_device()
    spi["bus_protocol"] = {"i2c_address": sourced(0x11)}
    with pytest.raises(ValidationError, match="i2c_address"):
        DeviceDefinition.model_validate(spi)


def _addressing(address: int | None = None, data: int | None = None) -> dict[str, Any]:
    d = spi_device()
    ra: dict[str, Any] = {}
    if address is not None:
        ra["address_width_bits"] = sourced(address)
    if data is not None:
        ra["default_data_width_bits"] = sourced(data)
    d["register_addressing"] = ra
    return d


def test_address_and_data_width_validated_separately() -> None:
    # A 7-bit register address is a valid address width but not a valid data width.
    ok = DeviceDefinition.model_validate(_addressing(address=7, data=8))
    assert ok.register_addressing is not None
    with pytest.raises(ValidationError, match="data width"):
        DeviceDefinition.model_validate(_addressing(address=12, data=7))
    with pytest.raises(ValidationError, match="address width"):
        DeviceDefinition.model_validate(_addressing(address=0, data=16))
    with pytest.raises(ValidationError, match="address width"):
        DeviceDefinition.model_validate(_addressing(address=65))


def test_per_register_data_width_override_validated() -> None:
    d = _addressing(address=12, data=16)
    d["register_addressing"]["data_width_overrides"] = [{"register_name": "FAKE_R", "data_width_bits": sourced(32)}]
    dev = DeviceDefinition.model_validate(d)
    assert dev.register_addressing is not None and dev.register_addressing.max_data_width() == 32
    d["register_addressing"]["data_width_overrides"][0]["data_width_bits"] = sourced(12)
    with pytest.raises(ValidationError, match="data width"):
        DeviceDefinition.model_validate(d)


def test_endianness_rejected_when_meaningless() -> None:
    d = _addressing(address=8, data=8)
    d["endianness"] = sourced("big")
    with pytest.raises(ValidationError, match="endianness"):
        DeviceDefinition.model_validate(d)
    d16 = _addressing(address=8, data=16)
    d16["endianness"] = sourced("big")
    assert DeviceDefinition.model_validate(d16).endianness is not None


def test_every_fact_requires_provenance() -> None:
    d = spi_device()
    d["kind"] = {"value": "peripheral_ic"}
    with pytest.raises(ValidationError, match="provenance"):
        DeviceDefinition.model_validate(d)


def test_memory_mapped_peripheral_ic_is_planned_not_supported() -> None:
    data = spi_device()
    data["access_model"] = sourced("memory_mapped")
    with pytest.raises(ValidationError, match=r"not supported yet \(planned\)"):
        DeviceDefinition.model_validate(data)
