"""Provenance model: where every piece of information came from.

Layer: core. Every tool result, register, device fact, document chunk and search hit
carries a :data:`Provenance`. The four origins (document, user input, derived, tool run)
are separate models of a discriminated union and are never mixed. PDF page range, printed
page range and ``file:line`` are separate fields and never substitute for each other.
Related: :mod:`tamga.core.envelope`, :mod:`tamga.core.device`, :mod:`tamga.core.registers`.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from pathlib import PurePath
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, field_validator, model_validator

from tamga.core.base import TamgaModel
from tamga.core.enums import PDF_KIND_LABELS, Confidence, SourceKind, weakest_confidence


class PdfPageRange(TamgaModel):
    """1-based physical PDF page range (as a PDF viewer's page index shows it)."""

    start: int = Field(ge=1)
    end: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> PdfPageRange:
        if self.end < self.start:
            raise ValueError("PDF page range end must be >= start")
        return self


class PrintedPageRange(TamgaModel):
    """Page labels as printed on the page (e.g. ``"56"`` or ``"iv"``); not necessarily numeric."""

    start: str = Field(min_length=1)
    end: str = Field(min_length=1)


class LineRange(TamgaModel):
    """1-based line range inside a text source (``file:line``)."""

    start: int = Field(ge=1)
    end: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> LineRange:
        if self.end < self.start:
            raise ValueError("line range end must be >= start")
        return self


def package_relative(path: str) -> str:
    """Validate and normalize a package-relative path: ``/`` separators, never absolute, no ``..``.

    A backslash is taken as a separator (a path written on Windows). The file's identity is its
    sha256, not its path; the path only locates the file inside the package.
    """
    text = str(path).replace("\\", "/").strip()
    if not text:
        raise ValueError("path must not be empty")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ValueError(f"path must be relative to the package root, not absolute: {path!r}")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError(f"path names no file: {path!r}")
    if ".." in parts:
        raise ValueError(f"path must stay inside the package (no '..'): {path!r}")
    return "/".join(parts)


def _span(start: str, end: str) -> str:
    return start if start == end else f"{start}–{end}"


class DocumentProvenance(TamgaModel):
    """Information read from a file in a platform package (structural source or PDF)."""

    origin: Literal["document"] = "document"
    source_kind: SourceKind
    file: str = Field(
        min_length=1, description="Path of the source file, relative to the package root, with '/' separators."
    )
    source_hash: str | None = Field(default=None, description="sha256 of the file at read time.")
    doc_id: str | None = None
    revision: str | None = None
    pdf_pages: PdfPageRange | None = None
    printed_pages: PrintedPageRange | None = None
    lines: LineRange | None = None
    section: str | None = None
    table: str | None = None
    figure: str | None = None
    svd_path: str | None = Field(default=None, description="Path inside an SVD file, e.g. 'peripheral/register/field'.")

    @field_validator("file")
    @classmethod
    def _relative(cls, v: str) -> str:
        return package_relative(v)

    @model_validator(mode="after")
    def _locators_match_kind(self) -> DocumentProvenance:
        if self.source_kind.is_pdf:
            if self.lines is not None:
                raise ValueError("file:line locator is not valid for a PDF source")
            if self.svd_path is not None:
                raise ValueError("svd_path is only valid for an SVD source")
        else:
            if self.pdf_pages is not None or self.printed_pages is not None:
                raise ValueError("page locators are only valid for PDF sources")
            if self.svd_path is not None and self.source_kind is not SourceKind.SVD:
                raise ValueError("svd_path is only valid for an SVD source")
        return self

    def short(self) -> str:
        """One-line form without brackets, e.g. ``X datasheet Rev. B, s. 5–6, Tablo 3``."""
        if not self.source_kind.is_pdf:
            name = PurePath(self.file).name
            if self.lines is not None:
                return f"{name}:{_span(str(self.lines.start), str(self.lines.end))}"
            if self.svd_path is not None:
                return f"{name}: {self.svd_path}"
            return name
        parts: list[str] = []
        label = " ".join(p for p in (self.doc_id or PurePath(self.file).name, PDF_KIND_LABELS[self.source_kind]) if p)
        if self.revision:
            label = f"{label} Rev. {self.revision}"
        parts.append(label)
        if self.printed_pages is not None:
            parts.append(f"s. {_span(self.printed_pages.start, self.printed_pages.end)}")
        elif self.pdf_pages is not None:
            parts.append(f"PDF s. {_span(str(self.pdf_pages.start), str(self.pdf_pages.end))}")
        if self.section:
            parts.append(f"Bölüm {self.section}")
        if self.table:
            parts.append(f"Tablo {self.table}")
        if self.figure:
            parts.append(f"Şekil {self.figure}")
        return ", ".join(parts)


class UserInputProvenance(TamgaModel):
    """Information the user declared (e.g. answered during ``platform init``)."""

    origin: Literal["user_input"] = "user_input"
    context: str = Field(min_length=1, description="Command or question where it was given.")
    given_at: datetime

    def short(self) -> str:
        """One-line form without brackets."""
        return f"kullanıcı girdisi: {self.context}"


class ToolRunProvenance(TamgaModel):
    """Information produced by running an external or internal tool."""

    origin: Literal["tool_run"] = "tool_run"
    tool: str = Field(min_length=1)
    version: str | None = None
    command_line: list[str] = Field(min_length=1)

    def short(self) -> str:
        """One-line form without brackets."""
        name = f"{self.tool} {self.version}" if self.version else self.tool
        return f"araç: {name}: {' '.join(self.command_line)}"


class DecisionRefProvenance(TamgaModel):
    """Reference to a user decision recorded once in ``platform.yaml`` (``decisions``).

    The decision holds the question, the answer, when it was given and the bases shared by every fact it
    confirmed; a fact refers to it instead of repeating them. :meth:`PlatformManifest.resolve` (core) expands
    the reference into a ``user_input`` provenance plus the shared bases.
    """

    origin: Literal["decision"] = "decision"
    decision_id: str = Field(min_length=1)

    def short(self) -> str:
        """One-line form without brackets."""
        return f"onay: {self.decision_id}"


class DerivationMethod(StrEnum):
    """How a derived value relates to its bases; decides the confidence it carries."""

    COMPUTED = "computed"
    """Computed from the bases by the rule; confidence is the weakest of the bases."""
    CORROBORATED = "corroborated"
    """Independent sources agree everywhere and the user confirmed: confidence ``exact``. Requires
    document bases from at least two different files, a ``user_input`` confirmation among the bases
    and no recorded conflict."""
    HEURISTIC = "heuristic"
    """Inferred from a regularity no source states explicitly: confidence ``heuristic``."""


class DerivedProvenance(TamgaModel):
    """Information computed from other sourced information by a named rule."""

    origin: Literal["derived"] = "derived"
    rule: str = Field(min_length=1, description="Derivation rule, e.g. 'mask = (1<<width)-1 << pos'.")
    based_on: list[Provenance] = Field(min_length=1)
    method: DerivationMethod = DerivationMethod.COMPUTED
    conflicts: list[str] = Field(
        default_factory=list, description="Disagreements found between the bases; must be empty for corroborated."
    )

    @model_validator(mode="after")
    def _corroboration(self) -> DerivedProvenance:
        if self.method is not DerivationMethod.CORROBORATED:
            return self
        files = {b.file for b in self.based_on if isinstance(b, DocumentProvenance)}
        decided = any(isinstance(b, DecisionRefProvenance) for b in self.based_on)
        # With a decision reference, part of the bases live in the decision; the manifest checks the files then.
        if len(files) < 2 and not decided:
            raise ValueError("a corroborated derivation needs document bases from at least two different files")
        if not decided and not any(isinstance(b, UserInputProvenance) for b in self.based_on):
            raise ValueError("a corroborated derivation needs a user_input confirmation among its bases")
        if self.conflicts:
            raise ValueError("a corroborated derivation cannot carry conflicts between its bases")
        return self

    def short(self) -> str:
        """One-line form without brackets."""
        if self.method is DerivationMethod.CORROBORATED:
            docs = [b.short() for b in self.based_on if not isinstance(b, UserInputProvenance | DecisionRefProvenance)]
            refs = [b.short() for b in self.based_on if isinstance(b, DecisionRefProvenance)]
            return "doğrulanmış türetme: " + " + ".join(docs) + (f"; {', '.join(refs)}" if refs else "")
        label = "heuristic türetme" if self.method is DerivationMethod.HEURISTIC else "türetilmiş"
        return f"{label}: " + " + ".join(p.short() for p in self.based_on)


Provenance = Annotated[
    DocumentProvenance | UserInputProvenance | DerivedProvenance | ToolRunProvenance | DecisionRefProvenance,
    Field(discriminator="origin"),
]
"""Discriminated union of all provenance origins."""

DerivedProvenance.model_rebuild()


def format_provenance(p: Provenance) -> str:
    """Return the one-line human-readable form, e.g. ``[fake_ic.h:1234]``."""
    return f"[{p.short()}]"


def confidence_of(p: Provenance) -> Confidence:
    """Default confidence implied by a provenance (structural → exact, PDF → cited, ...)."""
    if isinstance(p, DocumentProvenance):
        return Confidence.CITED if p.source_kind.is_pdf else Confidence.EXACT
    if isinstance(p, UserInputProvenance | DecisionRefProvenance):
        return Confidence.USER_ASSERTED
    if isinstance(p, ToolRunProvenance):
        return Confidence.EXACT
    if p.method is DerivationMethod.CORROBORATED:
        return Confidence.EXACT
    if p.method is DerivationMethod.HEURISTIC:
        return Confidence.HEURISTIC
    return weakest_confidence([confidence_of(b) for b in p.based_on])


T = TypeVar("T")


class Sourced(TamgaModel, Generic[T]):
    """A single value bound to its provenance.

    Use ``Sourced[int] | None`` for optional facts: ``None`` means "not found in any
    source" and must never be replaced by a default value.
    """

    value: T
    provenance: Provenance
