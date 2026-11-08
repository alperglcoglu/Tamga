"""Process exit codes of the CLI.

Layer: core. The CLI (:mod:`tamga.cli`) exits only through these values; literal numbers
are never used. The mapping mirrors the CLI contract table in the README; ``NOT_IMPLEMENTED``
marks commands whose phase has not arrived yet, so the table's error codes only mean real errors.
"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Exit codes of every ``tamga`` command."""

    OK = 0
    INVALID_INPUT = 2
    """Invalid config (``check-config``, ``serve``) or invalid input (``platform init``)."""
    EXTERNAL_TOOL_MISSING = 3
    """A required external tool or runtime capability (compiler, analyzer, search engine) is missing."""
    REQUIRED_INFO_UNRECOGNIZED = 4
    """``platform init`` could not recognize mandatory information from the documents."""
    CONFORMANCE_FAILED = 5
    """``platform check`` found a package conformance error."""
    INDEXING_FAILED = 6
    """``platform reindex`` failed."""
    SEARCH_UNAVAILABLE = 7
    """``search`` has no usable search engine."""
    NOT_IMPLEMENTED = 9
    """The command exists in the CLI contract but its phase has not been implemented yet.

    Never used for real errors: the codes above are reserved for those.
    """
