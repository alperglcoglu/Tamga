"""Search providers (planned: SQLite FTS5 in Phase 2; embeddings later).

Layer: search. Providers implement :class:`tamga.core.search.SearchProvider` and are
registered through the ``tamga.search_providers`` entry point group. Core never imports
this package; it receives provider instances through the registry and fuses them with
:class:`tamga.core.search_fusion.FederatedDocumentIndex`. Nothing is implemented here in
Phase 1.
"""
