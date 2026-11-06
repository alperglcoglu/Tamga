"""Names of the MCP tools Tamga exposes.

Layer: core. Shared by the tool layer (:mod:`tamga.tools`), skill metadata
(``recommended_tools``) and hooks, so a tool name is spelled in exactly one place.
"""

from __future__ import annotations

from enum import StrEnum


class ToolName(StrEnum):
    """Every tool of the Tamga MCP server."""

    PLATFORM_INFO = "platform_info"
    REGISTER_LOOKUP = "register_lookup"
    REGISTER_GENERATE_HEADER = "register_generate_header"
    DOC_SEARCH = "doc_search"
    COMPILE_CHECK = "compile_check"
    STATIC_ANALYZE = "static_analyze"
    MEMORY_PROFILE = "memory_profile"
    PROTOCOL_DECODE = "protocol_decode"
    MODEL_FOOTPRINT = "model_footprint"
