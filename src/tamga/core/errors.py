"""Error model: machine-readable error codes plus a hint telling the agent what to do next.

Layer: core. Tool envelopes (:mod:`tamga.core.envelope`), the config loader and the
search fusion layer report failures as :class:`ToolError`. :class:`TamgaError` is the
exception counterpart for in-process code.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from tamga.core.base import TamgaModel


class ErrorCode(StrEnum):
    """All error codes a Tamga component can report."""

    CONFIG_INVALID = "CONFIG_INVALID"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    SOURCE_NOT_FOUND = "SOURCE_NOT_FOUND"
    REGISTER_NOT_FOUND = "REGISTER_NOT_FOUND"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    PACKAGE_NOT_FOUND = "PACKAGE_NOT_FOUND"
    PACKAGE_INVALID = "PACKAGE_INVALID"
    PACKAGE_INCOMPATIBLE = "PACKAGE_INCOMPATIBLE"
    DEVICE_NOT_FOUND = "DEVICE_NOT_FOUND"
    TOOLCHAIN_MISSING = "TOOLCHAIN_MISSING"
    TOOLCHAIN_VERSION_MISMATCH = "TOOLCHAIN_VERSION_MISMATCH"
    ANALYZER_MISSING = "ANALYZER_MISSING"
    CAPABILITY_MISSING = "CAPABILITY_MISSING"
    SEARCH_UNAVAILABLE = "SEARCH_UNAVAILABLE"
    PROVIDER_FAILED = "PROVIDER_FAILED"
    TIMEOUT = "TIMEOUT"
    OUTPUT_TOO_LARGE = "OUTPUT_TOO_LARGE"
    HOOK_BLOCKED = "HOOK_BLOCKED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    CITATION_MISSING = "CITATION_MISSING"
    INDEX_MAPPING_UNVERIFIED = "INDEX_MAPPING_UNVERIFIED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


DEFAULT_HINTS: dict[ErrorCode, str] = {
    ErrorCode.CONFIG_INVALID: "Fix the reported field in the project config and run check-config again.",
    ErrorCode.INVALID_ARGUMENT: "Correct the argument; see the tool docstring for accepted values.",
    ErrorCode.SOURCE_NOT_FOUND: "Check the path in platform.yaml or re-run 'platform init' on the folder.",
    ErrorCode.REGISTER_NOT_FOUND: (
        "No structural source defines this register. Call doc_search with the register name "
        "to find it in the documents; do not guess the address."
    ),
    ErrorCode.SOURCE_CONFLICT: (
        "Sources disagree. Show both values with their provenance to the user and ask which "
        "one applies; never pick one silently."
    ),
    ErrorCode.PACKAGE_NOT_FOUND: "Check the package path/id in the config or the package search paths.",
    ErrorCode.PACKAGE_INVALID: "Run 'platform check' on the package and fix the reported conformance errors.",
    ErrorCode.PACKAGE_INCOMPATIBLE: "Use a package whose core_api_version range includes this Core version.",
    ErrorCode.DEVICE_NOT_FOUND: "Use a device id listed by platform_info for this package.",
    ErrorCode.TOOLCHAIN_MISSING: "Install the toolchain or fix its path in the config, then run check-config.",
    ErrorCode.TOOLCHAIN_VERSION_MISMATCH: "Install a version inside the configured range or widen the range.",
    ErrorCode.ANALYZER_MISSING: "Install the analyzer, fix its path, or disable it in the config.",
    ErrorCode.CAPABILITY_MISSING: "Use a Python/SQLite build that provides the missing capability.",
    ErrorCode.SEARCH_UNAVAILABLE: "No search provider is usable; run 'platform reindex' and check health.",
    ErrorCode.PROVIDER_FAILED: "Results from the remaining providers are still valid; check provider health.",
    ErrorCode.TIMEOUT: "Retry with a smaller input or raise limits.subprocess_timeout_s.",
    ErrorCode.OUTPUT_TOO_LARGE: "Narrow the request or use next_cursor to page through the output.",
    ErrorCode.HOOK_BLOCKED: "A hook blocked the action; address the hook message and evidence first.",
    ErrorCode.APPROVAL_REQUIRED: "Ask the user to approve the action, then retry.",
    ErrorCode.CITATION_MISSING: "Every value in the answer needs a source; call a tool that returns provenance.",
    ErrorCode.INDEX_MAPPING_UNVERIFIED: (
        "A bracket index (X[1]) was matched to a numbered name (X1) without a source-defined alias; "
        "the index base differs between sources, so confirm the mapping in the documents before using it."
    ),
    ErrorCode.NOT_IMPLEMENTED: "This feature is planned for a later phase; see the README roadmap.",
}


class WarningCode(StrEnum):
    """Codes that only ever appear as envelope warnings, never as errors (the status stays ``ok``)."""

    DEVICE_SPECIFIC = "DEVICE_SPECIFIC"
    """The cited content is restricted to another device of a multi-device document."""
    FACT_MISSING = "FACT_MISSING"
    """A fact needed for this output is stated by no source; it was left out, never guessed."""


WARNING_HINTS: dict[WarningCode, str] = {
    WarningCode.DEVICE_SPECIFIC: (
        "The document covers several devices and restricts this content to another one; do not apply "
        "it to the package's device without checking the document for that device."
    ),
    WarningCode.FACT_MISSING: (
        "No source states this fact, so nothing was generated for it. Find it with doc_search, cite the page "
        "and record it in platform.yaml (or ask the user); never fill in a value from memory."
    ),
}


class ToolError(TamgaModel):
    """A reported failure: code, human message, agent hint and optional details."""

    code: ErrorCode
    message: str = Field(min_length=1)
    hint: str = Field(min_length=1, description="What the agent should do next.")
    details: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def of(cls, code: ErrorCode, message: str, hint: str | None = None, **details: Any) -> ToolError:
        """Build an error, falling back to the default hint of ``code``."""
        return cls(code=code, message=message, hint=hint or DEFAULT_HINTS[code], details=details)


class TamgaError(Exception):
    """Exception wrapper around :class:`ToolError` for in-process callers."""

    def __init__(self, error: ToolError) -> None:
        super().__init__(f"{error.code}: {error.message}")
        self.error = error
