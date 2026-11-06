"""Result envelope returned by every tool and by the document index.

Layer: core. The envelope refuses items without provenance: item types must subclass
:class:`ProvenancedItem`, whose ``provenance`` field is required. Related:
:mod:`tamga.core.provenance`, :mod:`tamga.core.errors`, :mod:`tamga.tools.models`.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import Field, model_validator

from tamga.core.base import TamgaModel
from tamga.core.enums import Confidence, Profile, ResultStatus
from tamga.core.errors import ErrorCode, ToolError, WarningCode
from tamga.core.provenance import Provenance


class ProvenancedItem(TamgaModel):
    """Base class for every data item placed in an envelope; provenance is mandatory."""

    provenance: Provenance


class EnvelopeWarning(TamgaModel):
    """Non-fatal problem attached to a result (e.g. a search provider that failed)."""

    code: ErrorCode | WarningCode = Field(
        description="An error code reported as non-fatal, or a warning-only code (``WarningCode``)."
    )
    message: str = Field(min_length=1)
    component: str | None = Field(default=None, description="e.g. the failing provider id or a chunk id.")


ItemT = TypeVar("ItemT", bound=ProvenancedItem)


class ResultEnvelope(TamgaModel, Generic[ItemT]):
    """Uniform wrapper around tool output.

    ``provenance`` describes the result as a whole (e.g. the tool run); every item carries
    its own provenance in addition. ``status=error`` requires ``error`` and no items;
    ``ok``/``partial`` require at least one envelope-level provenance.
    """

    status: ResultStatus
    confidence: Confidence
    profile: Profile
    items: list[ItemT] = Field(default_factory=list)
    truncated: bool = False
    next_cursor: str | None = None
    warnings: list[EnvelopeWarning] = Field(default_factory=list)
    provenance: list[Provenance] = Field(default_factory=list)
    error: ToolError | None = None

    @model_validator(mode="after")
    def _consistent(self) -> ResultEnvelope[ItemT]:
        if self.status is ResultStatus.ERROR:
            if self.error is None:
                raise ValueError("status=error requires an error")
            if self.items:
                raise ValueError("status=error must not carry items")
        else:
            if self.error is not None:
                raise ValueError("error is only allowed with status=error")
            if not self.provenance:
                raise ValueError("a successful envelope must carry provenance")
        if self.status is ResultStatus.PARTIAL and not self.warnings:
            raise ValueError("status=partial must explain itself in warnings")
        if self.next_cursor is not None and not self.truncated:
            raise ValueError("next_cursor requires truncated=true")
        return self

    @classmethod
    def failure(cls, error: ToolError, profile: Profile) -> ResultEnvelope[ItemT]:
        """Build an error envelope (confidence is irrelevant and set to ``estimate``)."""
        return cls(status=ResultStatus.ERROR, confidence=Confidence.ESTIMATE, profile=profile, error=error)
