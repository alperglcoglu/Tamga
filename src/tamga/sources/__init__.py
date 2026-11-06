"""Source layer: parsers that interpret technical files of a platform package.

Layer: sources (depends on core, never the other way round). ``registers/`` holds
register source parsers (SVD, C headers, register_json, vendor XML); ``documents/`` holds
document parsers and the PDF backend abstraction. Implementations arrive in Phase 2+ and
are registered through :mod:`tamga.core.registry`.
"""
