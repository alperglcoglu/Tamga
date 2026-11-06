"""Search providers: SQLite FTS5 (phase 2); embeddings later.

Layer: search. Providers implement :class:`tamga.core.search.SearchProvider`. Core never imports
this package; the application layer creates provider instances and fuses them with
:class:`tamga.core.search_fusion.FederatedDocumentIndex`. Nothing FTS5-specific leaves
:mod:`tamga.search.fts5`.
"""
