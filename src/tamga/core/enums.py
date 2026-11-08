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
    C_SOURCE = "c_source"
    """Vendor reference code (e.g. a vendor driver ``.c``): yields no registers and is not searched;
    only narrowly matched facts (register width rules) are read from it, fail-closed."""
    PDF_REFERENCE_MANUAL = "pdf_reference_manual"
    PDF_DATASHEET = "pdf_datasheet"
    PDF_ERRATA = "pdf_errata"
    PDF_APP_NOTE = "pdf_app_note"
    PDF_USER_GUIDE = "pdf_user_guide"
    PDF_OTHER = "pdf_other"

    @property
    def is_pdf(self) -> bool:
        """True for document (PDF) kinds, which are searched and cited, never parsed to registers."""
        return self.value.startswith("pdf_")

    @property
    def is_reference_code(self) -> bool:
        """True for vendor reference code, which is neither a register source nor a searched document."""
        return self is SourceKind.C_SOURCE

    @property
    def is_structural(self) -> bool:
        """True for register sources whose values are ``exact``."""
        return not self.is_pdf and not self.is_reference_code


PDF_KIND_LABELS: dict[SourceKind, str] = {
    SourceKind.PDF_REFERENCE_MANUAL: "reference manual",
    SourceKind.PDF_DATASHEET: "datasheet",
    SourceKind.PDF_ERRATA: "errata",
    SourceKind.PDF_APP_NOTE: "app note",
    SourceKind.PDF_USER_GUIDE: "user guide",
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


class MatchKind(StrEnum):
    """Why an identifier matched; finer than :class:`MatchTier` and ordered inside a tier."""

    EXACT = "exact"
    """Identical text."""
    NORMALIZED = "normalized"
    """Same key after separator/case normalization."""
    PREFIX_STRIPPED = "prefix_stripped"
    """Same key after stripping a package-declared vendor prefix."""
    PATTERN = "pattern"
    """Placeholder pattern (package-declared letters) matched."""
    ALIAS = "alias"
    """Equivalence explicitly defined by a source (e.g. SVD dim/dimIndex expansion)."""
    PARTIAL_FORWARD = "partial_forward"
    """Query tokens are a contiguous run of the candidate's tokens."""
    PARTIAL_REVERSE = "partial_reverse"
    """Candidate tokens are a contiguous run of the query's tokens (token boundaries only)."""
    INDEX_UNVERIFIED = "index_unverified"
    """Bracket index vs. numbered name (``X[1]`` vs ``X1``) without a source-defined alias."""


MATCH_KIND_TIER: dict[MatchKind, MatchTier] = {
    MatchKind.EXACT: MatchTier.EXACT_IDENTIFIER,
    MatchKind.NORMALIZED: MatchTier.NORMALIZED_IDENTIFIER,
    MatchKind.PREFIX_STRIPPED: MatchTier.NORMALIZED_IDENTIFIER,
    MatchKind.PATTERN: MatchTier.NORMALIZED_IDENTIFIER,
    MatchKind.ALIAS: MatchTier.NORMALIZED_IDENTIFIER,
    MatchKind.PARTIAL_FORWARD: MatchTier.PARTIAL_IDENTIFIER,
    MatchKind.PARTIAL_REVERSE: MatchTier.PARTIAL_IDENTIFIER,
    MatchKind.INDEX_UNVERIFIED: MatchTier.PARTIAL_IDENTIFIER,
}
"""Tier each match kind belongs to."""

MATCH_KIND_SUBRANK: dict[MatchKind, int] = {
    MatchKind.EXACT: 0,
    MatchKind.NORMALIZED: 0,
    MatchKind.PREFIX_STRIPPED: 0,
    MatchKind.PATTERN: 0,
    MatchKind.ALIAS: 0,
    MatchKind.PARTIAL_FORWARD: 2,
    MatchKind.PARTIAL_REVERSE: 1,
    MatchKind.INDEX_UNVERIFIED: 0,
}
"""Order inside a tier (higher first): forward partial > reverse partial > unverified index."""
