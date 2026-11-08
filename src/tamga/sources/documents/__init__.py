"""Document parsers and the PDF backend abstraction.

Layer: sources/documents. :class:`tamga.sources.documents.pdf_parser.PdfDocumentParser`
implements :class:`tamga.core.parsers.DocumentParser` and reads PDFs only through a
:class:`tamga.sources.documents.pdf_backend.PdfBackend` (pypdfium2 primary, pypdf fallback).
"""
