"""Test factories: obviously fake provenance, devices, manifests and project configs.

Layer: tests. Every number here (addresses, pages, lines, codes) is invented and does not
describe any real device.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from tamga.constants import CONFIG_FILENAME, PLATFORM_MANIFEST_FILENAME
from tamga.core.documents import DocumentChunk
from tamga.core.enums import SourceKind
from tamga.core.provenance import (
    DocumentProvenance,
    LineRange,
    PdfPageRange,
    PrintedPageRange,
    UserInputProvenance,
)
from tamga.core.search import (
    ProviderCapability,
    ProviderHealth,
    ProviderHit,
    SearchFilters,
    SearchProvider,
    UpsertReport,
)

FAKE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


def user_prov(context: str = "platform init") -> UserInputProvenance:
    """Fake user-input provenance."""
    return UserInputProvenance(context=context, given_at=FAKE_TIME)


def header_prov(line: int = 11, file: str = "headers/fake_ic.h") -> DocumentProvenance:
    """Fake C-header provenance."""
    return DocumentProvenance(source_kind=SourceKind.C_HEADER, file=file, lines=LineRange(start=line, end=line))


def pdf_prov(page: int = 3, doc_id: str = "FAKE-IC", table: str | None = None) -> DocumentProvenance:
    """Fake datasheet provenance."""
    return DocumentProvenance(
        source_kind=SourceKind.PDF_DATASHEET,
        file="docs/fake_ic.pdf",
        doc_id=doc_id,
        revision="Z",
        pdf_pages=PdfPageRange(start=page, end=page),
        printed_pages=PrintedPageRange(start=str(page - 1), end=str(page - 1)),
        table=table,
    )


def ui() -> dict[str, Any]:
    """Fake user-input provenance as YAML-like dict."""
    return {"origin": "user_input", "context": "platform init", "given_at": "2026-01-01T00:00:00Z"}


def sourced(value: Any) -> dict[str, Any]:
    """A ``Sourced`` value as dict."""
    return {"value": value, "provenance": ui()}


def spi_device(device_id: str = "FAKE-IC") -> dict[str, Any]:
    """A fake SPI peripheral IC definition."""
    return {
        "id": device_id,
        "kind": sourced("peripheral_ic"),
        "access_model": sourced("spi"),
        "register_addressing": {
            "address_width_bits": sourced(12),
            "default_data_width_bits": sourced(16),
        },
        "bus_protocol": {},
    }


def mcu_device(device_id: str = "FAKE-MCU") -> dict[str, Any]:
    """A fake memory-mapped MCU definition."""
    return {
        "id": device_id,
        "kind": sourced("mcu"),
        "access_model": sourced("memory_mapped"),
        "core": {"cpu": sourced("fake-core")},
        "memory_regions": [{"name": "FLASH", "start": sourced(0x1000), "size_bytes": sourced(0x100)}],
    }


FAKE_VENDOR_PREFIXES = ["FAKEREG_", "FAKEBITM_", "FAKEBITP_"]
FAKE_PLACEHOLDERS = ["x", "n", "y"]


def manifest(
    package_id: str = "fake_ic",
    core_range: str = ">=1.0,<2.0",
    devices: list[dict[str, Any]] | None = None,
    *,
    vendor_prefixes: list[str] | None = None,
    placeholder_tokens: list[str] | None = None,
) -> dict[str, Any]:
    """A fake ``platform.yaml`` mapping (naming conventions only when given)."""
    package: dict[str, Any] = {"id": package_id, "version": "0.0.1", "core_api_version": core_range}
    if vendor_prefixes is not None:
        package["vendor_prefixes"] = vendor_prefixes
    if placeholder_tokens is not None:
        package["placeholder_tokens"] = placeholder_tokens
    return {"package": package, "devices": devices if devices is not None else [spi_device()]}


def write_package(root: Path, name: str, data: dict[str, Any]) -> Path:
    """Write a package folder with ``platform.yaml``; returns the folder."""
    pkg = root / name
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / PLATFORM_MANIFEST_FILENAME).write_text(yaml.safe_dump(data), encoding="utf-8")
    return pkg


def project_config(**overrides: Any) -> dict[str, Any]:
    """A minimal valid project config mapping (packages by path ``pkgs/fake_ic``)."""
    cfg: dict[str, Any] = {
        "profile": "compact",
        "packages": [{"path": "pkgs/fake_ic", "device": "FAKE-IC"}],
        "toolchains": [{"id": "host", "kind": "gcc", "role": "host"}],
        "build": {"include_dirs": ["inc"], "defines": ["FAKE=1"]},
        "codegen": {
            "macro_prefix": "FAKE_",
            "function_prefix": "fake_",
            "port": {
                "read_fn": "fake_read",
                "write_fn": "fake_write",
                "context_type": "void *",
                "status_type": "int",
                "status_ok": "0",
                "read_signature": "{status_type} {read_fn}({context_type} c, unsigned a, unsigned *v)",
                "write_signature": "{status_type} {write_fn}({context_type} c, unsigned a, unsigned v)",
            },
        },
    }
    cfg.update(overrides)
    return cfg


def write_project(root: Path, cfg: dict[str, Any] | None = None, *, with_package: bool = True) -> Path:
    """Write a project (config, include dir and package) under ``root``; returns config path."""
    (root / "inc").mkdir(exist_ok=True)
    if with_package:
        write_package(root / "pkgs", "fake_ic", manifest())
    path = root / CONFIG_FILENAME
    path.write_text(yaml.safe_dump(cfg if cfg is not None else project_config()), encoding="utf-8")
    return path


class FakeTools:
    """Fake PATH lookup and ``--version`` runner; tools are never executed in unit tests."""

    def __init__(self, available: dict[str, str] | None = None) -> None:
        self.available = available if available is not None else {"gcc": "13.1.0"}

    def which(self, exe: str) -> str | None:
        """Resolve ``exe`` if it is in the fake PATH."""
        return f"/fake/bin/{exe}" if exe in self.available else None

    def run(self, cmd: Sequence[str], timeout: float) -> str:
        """Return a fake version banner."""
        exe = cmd[0].rsplit("/", 1)[-1]
        return f"{exe} (Fake) {self.available[exe]}\n"


class FakeSearchProvider:
    """A registered search provider whose ``health()`` is fixed (no engine behind it)."""

    def __init__(self, provider_id: str = "fts5", health: ProviderHealth | None = None) -> None:
        self.provider_id = provider_id
        self._health = health or ProviderHealth(provider_id=provider_id, available=True)

    def capabilities(self) -> frozenset[ProviderCapability]:
        """Lexical only."""
        return frozenset({ProviderCapability.LEXICAL})

    def upsert(self, chunks: Sequence[DocumentChunk]) -> UpsertReport:
        """Accept nothing."""
        return UpsertReport(inserted=0, updated=0)

    def delete_document(self, doc_id: str, revision: str | None = None) -> int:
        """Nothing stored."""
        return 0

    def delete_by_source_hash(self, source_hash: str) -> int:
        """Nothing stored."""
        return 0

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[ProviderHit]:
        """No hits."""
        return []

    def health(self) -> ProviderHealth:
        """The fixed health."""
        return self._health


def search_ok() -> dict[str, SearchProvider]:
    """Registered providers of a capable installation (``fts5`` healthy)."""
    return {"fts5": FakeSearchProvider()}


def search_with(health: ProviderHealth) -> Callable[[], dict[str, SearchProvider]]:
    """Registered ``fts5`` provider reporting ``health``."""
    return lambda: {"fts5": FakeSearchProvider("fts5", health)}
