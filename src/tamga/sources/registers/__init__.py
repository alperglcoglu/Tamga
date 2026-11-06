"""Register source parsers: ADI and CMSIS C headers, SVD (cmsis-svd), register_json.

Layer: sources/registers. Each parser implements
:class:`tamga.core.parsers.RegisterSourceParser` (and optionally
:class:`tamga.sources.registers.hints.HintingRegisterParser`) and is exposed through the
``tamga.register_parsers`` entry point group or a directory-scanned module.
:class:`tamga.sources.registers.database.MergedRegisterDatabase` merges their results.
"""
