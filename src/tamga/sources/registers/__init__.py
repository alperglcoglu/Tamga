"""Register source parsers (planned: SVD via cmsis-svd, C header dialects, register_json).

Layer: sources/registers. Each parser implements
:class:`tamga.core.parsers.RegisterSourceParser` and is exposed through the
``tamga.register_parsers`` entry point group or a directory-scanned module. No parser is
implemented in Phase 1.
"""
