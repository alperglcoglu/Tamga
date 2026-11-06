"""Tests of the register model and the register_json schema (datasheet reference mandatory)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tamga.core.register_json import RegisterJsonDocument
from tamga.core.registers import (
    ConflictingValue,
    RegisterConflict,
    RegisterDatabase,
    RegisterDefinition,
)
from tests.factories import header_prov, pdf_prov


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": "FAKE_CTRL",
        "address": 0x0ABC,
        "address_kind": "device_register",
        "data_width_bits": 16,
        "datasheet": {"doc_id": "FAKE-IC", "revision": "Z", "pdf_page": 3},
        "fields": [{"name": "EN", "bit_offset": 0, "bit_width": 1}],
    }
    entry.update(overrides)
    return entry


def test_register_json_valid() -> None:
    doc = RegisterJsonDocument.model_validate({"device_id": "FAKE-IC", "registers": [_entry()]})
    assert doc.registers[0].datasheet.pdf_page == 3


def test_register_json_requires_datasheet_reference() -> None:
    e = _entry()
    del e["datasheet"]
    with pytest.raises(ValidationError, match="datasheet"):
        RegisterJsonDocument.model_validate({"device_id": "FAKE-IC", "registers": [e]})


@pytest.mark.parametrize("missing", ["doc_id", "revision"])
def test_register_json_requires_doc_id_and_revision(missing: str) -> None:
    e = _entry()
    del e["datasheet"][missing]
    with pytest.raises(ValidationError):
        RegisterJsonDocument.model_validate({"device_id": "FAKE-IC", "registers": [e]})


def test_register_json_requires_a_page() -> None:
    e = _entry(datasheet={"doc_id": "FAKE-IC", "revision": "Z"})
    with pytest.raises(ValidationError, match="page"):
        RegisterJsonDocument.model_validate({"device_id": "FAKE-IC", "registers": [e]})
    ok = _entry(datasheet={"doc_id": "FAKE-IC", "revision": "Z", "printed_page": "7"})
    RegisterJsonDocument.model_validate({"device_id": "FAKE-IC", "registers": [ok]})


def _reg(**overrides: Any) -> RegisterDefinition:
    data: dict[str, Any] = {
        "name": "FAKE_CTRL",
        "package_id": "fake_ic",
        "device_id": "FAKE-IC",
        "address": {"kind": "device_register", "value": 0x0ABC},
        "data_width_bits": 16,
        "provenance": header_prov(),
    }
    data.update(overrides)
    return RegisterDefinition.model_validate(data)


def test_register_absent_facts_stay_empty() -> None:
    r = _reg()
    assert r.reset_value is None and r.access is None and r.dim is None


def test_register_field_must_fit_width() -> None:
    with pytest.raises(ValidationError, match="exceeds"):
        _reg(fields=[{"name": "F", "bit_offset": 15, "bit_width": 2}])


def test_dim_requires_increment() -> None:
    with pytest.raises(ValidationError):
        _reg(dim=4)
    assert _reg(dim=4, dim_increment=4).dim == 4


def test_offset_address_requires_base_block() -> None:
    with pytest.raises(ValidationError):
        _reg(address={"kind": "offset", "value": 4})
    assert _reg(address={"kind": "offset", "value": 4, "base_block": "BLK"}).address.base_block == "BLK"


def test_register_requires_provenance() -> None:
    with pytest.raises(ValidationError):
        RegisterDefinition.model_validate(
            {"name": "R", "package_id": "p", "device_id": "d", "address": {"kind": "absolute", "value": 1}}
        )


def test_conflict_keeps_both_values_with_provenance() -> None:
    a, b = _reg(), _reg(address={"kind": "device_register", "value": 0x0ABD}, provenance=pdf_prov())
    conflict = RegisterConflict(
        key=a.key(),
        attribute="address.value",
        values=[
            ConflictingValue(value=hex(a.address.value), provenance=a.provenance),
            ConflictingValue(value=hex(b.address.value), provenance=b.provenance),
        ],
    )
    assert len(conflict.values) == 2
    with pytest.raises(ValidationError):
        RegisterConflict(key=a.key(), attribute="x", values=conflict.values[:1])


def test_register_database_is_a_protocol() -> None:
    assert not isinstance(object(), RegisterDatabase)
