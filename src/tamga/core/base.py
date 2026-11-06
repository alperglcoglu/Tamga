"""Shared Pydantic base model for every Core contract.

Layer: core (lowest). Imported by all model modules; imports nothing from Tamga.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class TamgaModel(BaseModel):
    """Immutable, strict base model: unknown keys are rejected, instances are frozen."""

    model_config = ConfigDict(extra="forbid", frozen=True)
