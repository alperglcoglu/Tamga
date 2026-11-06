"""Enumerations shared across Core contracts (confidence, profile, status, source kinds).

Layer: core. These enums appear in the config, provenance, result envelope, platform
manifest and tool models, so they live in one module without further dependencies.
"""

from __future__ import annotations

from enum import StrEnum


class Confidence(StrEnum):
    """How trustworthy a value is, derived from the kind of source it came from."""

    EXACT = "exact"
    """Structural source (SVD, vendor header, register_json) or deterministic tool output."""
    CITED = "cited"
    """Found in a PDF document and quoted with page/section."""
    USER_ASSERTED = "user_asserted"
    """Declared by the user (e.g. during ``platform init``)."""
    HEURISTIC = "heuristic"
    """Result of a heuristic analysis or ranking rule."""
    ESTIMATE = "estimate"
    """Computed estimate (e.g. model footprint before linking)."""


CONFIDENCE_ORDER: dict[Confidence, int] = {
    Confidence.EXACT: 5,
    Confidence.CITED: 4,
    Confidence.USER_ASSERTED: 3,
    Confidence.HEURISTIC: 2,
    Confidence.ESTIMATE: 1,
}
"""Higher is stronger. Used only to compute the weakest confidence of a derivation."""


def weakest_confidence(values: list[Confidence]) -> Confidence:
    """Return the weakest confidence in ``values`` (``ESTIMATE`` for an empty list)."""
    if not values:
        return Confidence.ESTIMATE
    return min(values, key=lambda c: CONFIDENCE_ORDER[c])


class Profile(StrEnum):
    """Output verbosity profile; provenance is never dropped in any profile."""

    COMPACT = "compact"
    STANDARD = "standard"
    FULL = "full"


class ResultStatus(StrEnum):
    """Status of a result envelope."""

    OK = "ok"
    PARTIAL = "partial"
    ERROR = "error"


class SourceKind(StrEnum):
    """Kind of a source file inside a platform package."""

    SVD = "svd"
    C_HEADER = "c_header"
    REGISTER_JSON = "register_json"
    VENDOR_XML = "vendor_xml"
    PDF_REFERENCE_MANUAL = "pdf_reference_manual"
    PDF_DATASHEET = "pdf_datasheet"
    PDF_ERRATA = "pdf_errata"
    PDF_APP_NOTE = "pdf_app_note"
    PDF_OTHER = "pdf_other"

    @property
    def is_pdf(self) -> bool:
        """True for document (PDF) kinds, which are searched and cited, never parsed to registers."""
        return self.value.startswith("pdf_")

    @property
    def is_structural(self) -> bool:
        """True for register sources whose values are ``exact``."""
        return not self.is_pdf


PDF_KIND_LABELS: dict[SourceKind, str] = {
    SourceKind.PDF_REFERENCE_MANUAL: "reference manual",
    SourceKind.PDF_DATASHEET: "datasheet",
    SourceKind.PDF_ERRATA: "errata",
    SourceKind.PDF_APP_NOTE: "app note",
    SourceKind.PDF_OTHER: "",
}
"""Human-readable labels used in the one-line provenance format."""


class SourceSubFormat(StrEnum):
    """Dialect of a source file (mainly for C headers)."""

    CMSIS = "cmsis"
    ADI_BITP_BITM = "adi_bitp_bitm"
    HALCOGEN = "halcogen"
    UNKNOWN = "unknown"


class RecognitionMethod(StrEnum):
    """How ``platform init`` decided the kind of a source file."""

    EXTENSION = "extension"
    CONTENT_SIGNATURE = "content_signature"
    PARSER_SCORE = "parser_score"
    PDF_METADATA = "pdf_metadata"
    USER_DECLARED = "user_declared"


class MatchTier(StrEnum):
    """How a search hit matched the query; ranking is by tier first."""

    EXACT_IDENTIFIER = "exact_identifier"
    NORMALIZED_IDENTIFIER = "normalized_identifier"
    PARTIAL_IDENTIFIER = "partial_identifier"
    LEXICAL = "lexical"
    SEMANTIC = "semantic"
    """Reserved for a future embedding provider; ranks in the same tier as ``lexical``."""


MATCH_TIER_RANK: dict[MatchTier, int] = {
    MatchTier.EXACT_IDENTIFIER: 4,
    MatchTier.NORMALIZED_IDENTIFIER: 3,
    MatchTier.PARTIAL_IDENTIFIER: 2,
    MatchTier.LEXICAL: 1,
    MatchTier.SEMANTIC: 1,
}
"""Higher ranks sort first. ``lexical`` and ``semantic`` share a tier by contract."""
