"""Document parsers and the PDF backend abstraction.

Layer: sources/documents. Document parsers implement
:class:`tamga.core.parsers.DocumentParser` and read PDFs only through
:class:`tamga.sources.documents.pdf_backend.PdfBackend`. No parser or backend is
implemented in Phase 1.
"""
