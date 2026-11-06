"""Tests of the approved contract changes (README §15, decisions 1–7)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tamga.core.device import CommandCode, DeviceBlock, DeviceDefinition
from tamga.core.enums import PDF_KIND_LABELS, RecognitionMethod, SourceKind
from tamga.core.identifiers import AliasRule, IdentifierAlias
from tamga.core.parsers import ParseContext, PrefixCandidate, RegisterParseResult
from tamga.core.platform_package import CoverageEntry, CoverageLevel, SourceEntry
from tamga.core.provenance import (
    DerivedProvenance,
    DocumentProvenance,
    PdfPageRange,
    Sourced,
    ToolRunProvenance,
)
from tamga.core.registers import IdentifierVocabulary
from tamga.core.search import ProviderHealth
from tamga.search.fts5 import TRIGRAM_DISABLED_WARNING, Fts5SearchProvider
from tamga.search.fts5_probe import Fts5Probe
from tamga.sources.documents.pdf_parser import PdfDocumentParser
from tests.factories import header_prov, pdf_prov, ui, user_prov
from tests.pdf_synth import SyntheticPdf, write_pdf


# (1) ParseContext.source_kind --------------------------------------------------------------------
def test_parser_uses_the_recorded_kind(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "d.pdf", SyntheticPdf(pages=[["FAKE-X Data Sheet", "Rev. A", "x" * 200]]))
    vocab = IdentifierVocabulary(package_id="fake")

    def parse(kind: SourceKind | None) -> SourceKind:
        ctx = ParseContext(
            package_id="fake", source_hash="ab" * 32, relative_path="docs/d.pdf", doc_id="FAKE-X", source_kind=kind
        )
        return PdfDocumentParser().parse(pdf, vocab, ctx).chunks[0].doc_kind

    assert parse(None) is SourceKind.PDF_DATASHEET  # guessed only when nothing is recorded
    assert parse(SourceKind.PDF_ERRATA) is SourceKind.PDF_ERRATA
    ctx = ParseContext(package_id="f", source_hash="ab" * 32, relative_path="d.pdf", source_kind=SourceKind.SVD)
    with pytest.raises(ValueError, match="not a document kind"):
        PdfDocumentParser().parse(pdf, vocab, ctx)


# (2) typed facts besides registers ---------------------------------------------------------------
def test_register_parse_result_facts_need_source_provenance() -> None:
    doc = header_prov(5)
    ok = RegisterParseResult(
        blocks=[DeviceBlock(name="FKB", provenance=doc)],
        command_codes=[CommandCode(name="READ", value=Sourced[int](value=0x12, provenance=doc))],
        aliases=[IdentifierAlias(alias="FK[1]", canonical="FK1", rule=AliasRule.SVD_DIM_EXPANSION, provenance=doc)],
        prefix_candidates=[
            PrefixCandidate(prefix="REG_FKB_", provenance=DerivedProvenance(rule="r", based_on=[doc, header_prov(6)]))
        ],
    )
    assert [p.prefix for p in ok.prefix_candidates] == ["REG_FKB_"]
    for bad in (
        {"blocks": [DeviceBlock(name="FKB", provenance=user_prov())]},
        {"command_codes": [CommandCode(name="R", value=Sourced[int](value=1, provenance=user_prov()))]},
        {"prefix_candidates": [PrefixCandidate(prefix="REG_", provenance=user_prov())]},
        {"blocks": [DeviceBlock(name="B", provenance=doc), DeviceBlock(name="B", provenance=doc)]},
    ):
        with pytest.raises(ValidationError):
            RegisterParseResult.model_validate(bad)
    with pytest.raises(ValidationError, match="invalid prefix"):
        PrefixCandidate(prefix="9bad-", provenance=doc)


def test_hint_side_channel_is_gone() -> None:
    import importlib.util

    assert importlib.util.find_spec("tamga.sources.registers.hints") is None


# (3) supersedes provenance -----------------------------------------------------------------------
def entry(**kw: object) -> SourceEntry:
    base: dict[str, object] = {
        "path": "docs/x.pdf",
        "sha256": "ab" * 32,
        "kind": "pdf_datasheet",
        "doc_id": "FAKE-DS",
        "revision": "B",
        "recognition": RecognitionMethod.PDF_METADATA,
    }
    return SourceEntry.model_validate({**base, **kw})


def test_supersedes_provenance_rules() -> None:
    assert entry(supersedes=["A"], supersedes_provenance=ui()).supersedes_provenance is not None
    assert entry(supersedes=["A"], supersedes_provenance=pdf_prov().model_dump()).supersedes == ["A"]
    assert entry(supersedes=["A"]).supersedes_provenance is None  # an assumption has none
    with pytest.raises(ValidationError, match="requires supersedes"):
        entry(supersedes_provenance=ui())
    tool = ToolRunProvenance(tool="x", command_line=["x"]).model_dump()
    with pytest.raises(ValidationError, match="not a tool run"):
        entry(supersedes=["A"], supersedes_provenance=tool)


# (4) device name with provenance -----------------------------------------------------------------
def test_device_name_is_sourced() -> None:
    def device(name: object) -> DeviceDefinition:
        return DeviceDefinition.model_validate(
            {
                "id": "FAKE-IC",
                "name": name,
                "kind": {"value": "peripheral_ic", "provenance": ui()},
                "access_model": {"value": "spi", "provenance": ui()},
            }
        )

    assert device({"value": "Fake IC", "provenance": ui()}).name == Sourced[str](
        value="Fake IC", provenance=user_prov()
    )
    assert device(None).name is None
    with pytest.raises(ValidationError):
        device("Fake IC")  # a bare string has no provenance


# (5) user guide kind -----------------------------------------------------------------------------
def test_user_guide_kind() -> None:
    kind = SourceKind("pdf_user_guide")
    assert kind.is_pdf and PDF_KIND_LABELS[kind] == "user guide"
    prov = DocumentProvenance(
        source_kind=kind, file="docs/ug.pdf", doc_id="FAKE-UG-1", pdf_pages=PdfPageRange(start=2, end=2)
    )
    assert prov.short() == "FAKE-UG-1 user guide, PDF s. 2"


# (6) search capability through provider health ----------------------------------------------------
def test_provider_health_carries_degradations() -> None:
    assert ProviderHealth(provider_id="x", available=True).warnings == []
    degraded = Fts5SearchProvider(probe=lambda: Fts5Probe(True, False, "3.x"))
    assert degraded.health().warnings == [TRIGRAM_DISABLED_WARNING]
    broken = Fts5SearchProvider(probe=lambda: Fts5Probe(False, False, "3.x", "no such module: fts5")).health()
    assert (broken.available, broken.reason) == (False, "no such module: fts5")


def test_config_loader_no_longer_offers_an_fts5_probe() -> None:
    import tamga.core.config_loader as loader

    assert not hasattr(loader, "probe_fts5") and not hasattr(loader, "Fts5Probe")


# (7) coverage entries without block --------------------------------------------------------------
def test_coverage_entry_block_or_reason() -> None:
    e = CoverageEntry(
        device_id="D", unassigned_reason="defined only in a document", register_name="X", level=CoverageLevel.CITED_ONLY
    )
    assert e.block is None and e.level is CoverageLevel.CITED_ONLY
    with pytest.raises(ValidationError, match="needs unassigned_reason"):
        CoverageEntry(device_id="D", register_name="X", level=CoverageLevel.CITED_ONLY)
    with pytest.raises(ValidationError, match="needs unassigned_reason"):
        CoverageEntry(device_id="D", unassigned_reason="  ", level=CoverageLevel.NONE)
    with pytest.raises(ValidationError, match="only valid when block is empty"):
        CoverageEntry(device_id="D", block="B", unassigned_reason="x", level=CoverageLevel.EXACT)
    with pytest.raises(ValidationError, match="empty string"):
        CoverageEntry(device_id="D", block="", level=CoverageLevel.EXACT)


# decision 3 (phase 2 closing): package-relative "/" paths, never absolute ----------------------------
@pytest.mark.parametrize("raw", ["docs\\ds.pdf", "docs/ds.pdf", "./docs//ds.pdf", "docs\\.\\ds.pdf"])
def test_paths_are_package_relative_with_slashes(raw: str) -> None:
    from pathlib import PureWindowsPath

    assert entry(path=raw).model_dump(mode="json")["path"] == "docs/ds.pdf"
    assert entry(path=PureWindowsPath("docs\\ds.pdf")).model_dump(mode="json")["path"] == "docs/ds.pdf"
    prov = DocumentProvenance(source_kind=SourceKind.C_HEADER, file=raw.replace("ds.pdf", "x.h"))
    assert prov.file == "docs/x.h"


@pytest.mark.parametrize(
    "bad",
    [
        "/abs/ds.pdf",
        "C:\\pkg\\ds.pdf",
        "c:/pkg/ds.pdf",
        "\\\\server\\share\\ds.pdf",
        "../ds.pdf",
        "docs/../../ds.pdf",
        "",
        ".",
    ],
)
def test_absolute_or_escaping_paths_are_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        entry(path=bad)
    with pytest.raises(ValidationError):
        DocumentProvenance(source_kind=SourceKind.C_HEADER, file=bad)


# decision 2: DEVICE_SPECIFIC is a warning code ---------------------------------------------------
def test_device_specific_is_a_warning_code_not_an_error() -> None:
    from tamga.core.enums import Confidence, Profile, ResultStatus
    from tamga.core.envelope import EnvelopeWarning, ResultEnvelope
    from tamga.core.errors import ErrorCode, ToolError, WarningCode
    from tamga.core.search import SearchResult

    w = EnvelopeWarning(code=WarningCode.DEVICE_SPECIFIC, message="for X1 only", component="c1")
    env = ResultEnvelope[SearchResult](
        status=ResultStatus.OK,
        confidence=Confidence.CITED,
        profile=Profile.STANDARD,
        warnings=[w],
        provenance=[pdf_prov()],
    )
    assert env.status is ResultStatus.OK and env.warnings[0].code is WarningCode.DEVICE_SPECIFIC
    assert "DEVICE_SPECIFIC" not in {c.value for c in ErrorCode}
    with pytest.raises(ValidationError):
        ToolError.model_validate({"code": "DEVICE_SPECIFIC", "message": "m", "hint": "h"})


# decision 1: search providers are free ids --------------------------------------------------------
def test_search_provider_enum_is_gone() -> None:
    import tamga.core.config as config

    assert not hasattr(config, "SearchProviderKind")
    assert config.SearchConfig().providers is None  # every discovered provider
    assert config.SearchConfig(providers=["any-plugin"]).providers == ["any-plugin"]
