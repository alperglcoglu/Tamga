"""Plugin registries populated from entry points (with the built-in parsers as fallback).

Layer: application. Parsers and PDF backends are discovered through the entry point groups of
:mod:`tamga.constants`; when the distribution metadata is missing (e.g. running from a plain
source checkout) the built-in implementations are registered directly so the CLI still works.
"""

from __future__ import annotations

from dataclasses import dataclass

from tamga.core.parsers import DocumentParser, RegisterSourceParser
from tamga.core.registry import (
    PDF_BACKEND_GROUP,
    PluginRegistry,
    document_parser_registry,
    register_parser_registry,
)
from tamga.sources.documents.pdf_backend import PdfBackend


@dataclass
class Registries:
    """Register parsers, document parsers and PDF backends available to the workflows."""

    register_parsers: PluginRegistry[RegisterSourceParser]
    document_parsers: PluginRegistry[DocumentParser]
    pdf_backends: PluginRegistry[PdfBackend]

    def pdf_backend(self) -> PdfBackend:
        """Preferred PDF backend: pypdfium2, then any other registered one."""
        preferred = self.pdf_backends.get("pypdfium2")
        if preferred is not None:
            return preferred
        backends = self.pdf_backends.all()
        if not backends:
            raise RuntimeError("no PDF backend is registered")
        return backends[0]


def _builtin(reg: PluginRegistry[RegisterSourceParser], doc: PluginRegistry[DocumentParser]) -> None:
    from tamga.sources.documents.pdf_parser import PdfDocumentParser
    from tamga.sources.registers.adi_header import AdiBitpBitmHeaderParser
    from tamga.sources.registers.cmsis_header import CmsisHeaderParser
    from tamga.sources.registers.register_json import RegisterJsonParser
    from tamga.sources.registers.svd import SvdParser

    if not reg.ids():
        for p in (AdiBitpBitmHeaderParser(), CmsisHeaderParser(), SvdParser(), RegisterJsonParser()):
            reg.register(p.parser_id, p)
    if not doc.ids():
        doc.register("pdf", PdfDocumentParser())


def default_registries() -> Registries:
    """Fresh registries filled from entry points (built-ins when none are installed)."""
    reg = register_parser_registry()
    doc = document_parser_registry()
    backends = PluginRegistry[PdfBackend](PDF_BACKEND_GROUP, PdfBackend)
    reg.discover_entry_points()
    doc.discover_entry_points()
    backends.discover_entry_points()
    _builtin(reg, doc)
    if not backends.ids():
        from tamga.sources.documents.pdfium_backend import PdfiumBackend
        from tamga.sources.documents.pypdf_backend import PypdfBackend

        backends.register("pypdfium2", PdfiumBackend())
        backends.register("pypdf", PypdfBackend())
    return Registries(reg, doc, backends)
