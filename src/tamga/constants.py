"""Single source of truth for product-level names and versions.

Layer: shared constants (imported by every layer, imports nothing from Tamga).
Every other module must use these names instead of spelling the product name, the CLI
command, the Python package name or the config file name by hand; a test enforces this.
"""

from typing import Final

PRODUCT_NAME: Final = "Tamga"
CLI_NAME: Final = "tamga"
PACKAGE_NAME: Final = "tamga"
CONFIG_FILENAME: Final = "tamga.yaml"
SLOGAN: Final = "every register value, stamped with its source."

PACKAGE_VERSION: Final = "0.1.0"
CORE_API_VERSION: Final = "1.0.0"
"""Version of the Core contracts; platform packages declare a compatible range for it."""

PLATFORM_MANIFEST_FILENAME: Final = "platform.yaml"
PLATFORM_INDEX_DIRNAME: Final = ".index"
PLATFORM_SUBDIRS: Final = ("docs", "headers", "svd", "skills")
DEFAULT_PACKAGE_SEARCH_DIR: Final = "platforms"

SKILL_FILENAME: Final = "SKILL.md"
SKILL_SUBDIRS: Final = ("references", "examples", "scripts")
SKILL_METADATA_PREFIX: Final = f"{PACKAGE_NAME}-"
"""Prefix of Tamga keys inside the standard ``metadata`` map of ``SKILL.md`` frontmatter."""

ENTRY_POINT_REGISTER_PARSERS: Final = f"{PACKAGE_NAME}.register_parsers"
ENTRY_POINT_DOCUMENT_PARSERS: Final = f"{PACKAGE_NAME}.document_parsers"
ENTRY_POINT_SEARCH_PROVIDERS: Final = f"{PACKAGE_NAME}.search_providers"
ENTRY_POINT_PDF_BACKENDS: Final = f"{PACKAGE_NAME}.pdf_backends"

DIRECTORY_PLUGIN_ATTRIBUTE: Final = f"{PACKAGE_NAME.upper()}_PLUGINS"
"""Module-level list a directory-scanned plugin module exposes (e.g. ``TAMGA_PLUGINS``)."""

SESSION_DIRNAME: Final = f".{PACKAGE_NAME}/sessions"
"""Per-session call records, relative to the project config's folder (read by Phase 4 hooks)."""
SESSION_DIR_ENV: Final = f"{PACKAGE_NAME.upper()}_SESSION_DIR"
"""Environment variable overriding the session directory of ``serve``."""

LOGGER_NAME: Final = PACKAGE_NAME
LOG_EXTRA_KEY: Final = PACKAGE_NAME
"""Attribute of a ``logging.LogRecord`` that carries the structured payload."""
