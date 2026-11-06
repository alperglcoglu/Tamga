"""Tests of the result envelope: provenance is mandatory, status rules hold."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tamga.core.enums import Confidence, Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning, ProvenancedItem, ResultEnvelope
from tamga.core.errors import DEFAULT_HINTS, ErrorCode, ToolError
from tamga.core.provenance import ToolRunProvenance
from tests.factories import header_prov


class Item(ProvenancedItem):
    """A fake data item."""

    value: int


RUN = ToolRunProvenance(tool="fake", command_line=["fake"])


def test_item_without_provenance_rejected() -> None:
    with pytest.raises(ValidationError, match="provenance"):
        ResultEnvelope[Item].model_validate(
            {
                "status": "ok",
                "confidence": "exact",
                "profile": "compact",
                "items": [{"value": 1}],
                "provenance": [RUN.model_dump()],
            }
        )


def test_item_with_provenance_accepted() -> None:
    env = ResultEnvelope[Item](
        status=ResultStatus.OK,
        confidence=Confidence.EXACT,
        profile=Profile.COMPACT,
        items=[Item(value=1, provenance=header_prov())],
        provenance=[RUN],
    )
    assert env.items[0].provenance.origin == "document"


def test_success_requires_envelope_provenance() -> None:
    with pytest.raises(ValidationError):
        ResultEnvelope[Item](status=ResultStatus.OK, confidence=Confidence.EXACT, profile=Profile.FULL)


def test_partial_requires_warning() -> None:
    with pytest.raises(ValidationError):
        ResultEnvelope[Item](
            status=ResultStatus.PARTIAL, confidence=Confidence.CITED, profile=Profile.FULL, provenance=[RUN]
        )
    ResultEnvelope[Item](
        status=ResultStatus.PARTIAL,
        confidence=Confidence.CITED,
        profile=Profile.FULL,
        provenance=[RUN],
        warnings=[EnvelopeWarning(code=ErrorCode.PROVIDER_FAILED, message="down", component="p")],
    )


def test_error_envelope() -> None:
    env = ResultEnvelope[Item].failure(ToolError.of(ErrorCode.TIMEOUT, "slow"), Profile.STANDARD)
    assert env.error is not None and env.error.hint == DEFAULT_HINTS[ErrorCode.TIMEOUT]
    with pytest.raises(ValidationError):
        ResultEnvelope[Item](status=ResultStatus.ERROR, confidence=Confidence.EXACT, profile=Profile.FULL)


def test_cursor_requires_truncation() -> None:
    with pytest.raises(ValidationError):
        ResultEnvelope[Item](
            status=ResultStatus.OK, confidence=Confidence.EXACT, profile=Profile.FULL, provenance=[RUN], next_cursor="c"
        )


def test_every_error_code_has_a_hint() -> None:
    assert set(DEFAULT_HINTS) == set(ErrorCode)
    assert all(DEFAULT_HINTS[c].strip() for c in ErrorCode)
