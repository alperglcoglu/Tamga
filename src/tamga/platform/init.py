"""``platform init``: build a platform package from the documents in a folder.

Layer: application. Steps:

1. Recognize every file by parser scores (:mod:`tamga.platform.recognize`); unrecognized files
   are reported, never guessed.
2. Structural sources (headers, SVD, register_json): kind and sub-format from the best parser. A
   low score is asked about (interactive) or kept as an assumption (``--non-interactive``).
3. PDFs: kind, document id and revision from metadata and the first pages
   (:mod:`tamga.sources.documents.pdf_identity`). Uncertain values are asked/assumed the same way.
   Several revisions of one document: the newest is proposed from the revision order and the
   user confirms it; the answer becomes an explicit ``supersedes`` list whose
   ``supersedes_provenance`` records the answer (``user_input``). An assumption has none.
4. Mandatory facts the documents cannot give (device id, ``kind``, ``access_model``) come from
   the command line or the user and carry ``user_input`` provenance (``user_asserted``); with
   ``--non-interactive`` and no value the command exits 4 without writing anything. Values of an
   existing ``platform.yaml`` are kept.
5. The register database is built; its blocks and bus command codes (e.g. SPI command bytes from
   a vendor header) enter the device as ``exact`` facts. The naming prefixes the sources report are
   only *proposed* (with their source lines); they become ``vendor_prefixes`` when the user
   confirms, and never enter identifier normalization otherwise.
6. ``platform.yaml`` is written, the documents are indexed, and for SPI devices ``spi_mode`` and
   ``max_clock_hz`` are *proposed* from a document search with the cited page. Only a user's
   confirmation writes them (as ``cited`` facts); without confirmation they stay empty and are
   reported. Nothing is filled from memory. The register address width (document search) and
   per-register data widths (vendor code rule and datasheet layout, :mod:`tamga.platform.widths`)
   are proposed the same way.
7. The coverage report and the init report are written to ``.index/``.

The recognition method of every source is recorded in ``platform.yaml`` (``recognition``,
``recognition_score``); assumptions are also listed in the file's comment header.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from tamga.constants import CLI_NAME, CORE_API_VERSION
from tamga.core.device import (
    AccessModel,
    BusProtocol,
    DeviceDefinition,
    DeviceKind,
    RegisterAddressing,
    SpiMode,
)
from tamga.core.enums import RecognitionMethod, SourceKind, SourceSubFormat
from tamga.core.exit_codes import ExitCode
from tamga.core.platform_package import CoverageSummary, DecisionRecord, PackageInfo, PlatformManifest, SourceEntry
from tamga.core.provenance import (
    DecisionRefProvenance,
    DerivedProvenance,
    DocumentProvenance,
    Provenance,
    Sourced,
    UserInputProvenance,
    format_provenance,
)
from tamga.core.search import SearchFilters
from tamga.core.search_fusion import FederatedDocumentIndex
from tamga.platform import store
from tamga.platform.build import (
    Package,
    PackageError,
    RegisterBuild,
    build_register_database,
    document_roots,
    index_documents,
    load_package,
    open_provider,
)
from tamga.platform.check import compute_coverage
from tamga.platform.manifest_io import write_manifest
from tamga.platform.prompter import Exchange, Prompter
from tamga.platform.recognize import Recognition, recognize
from tamga.platform.registries import Registries, default_registries
from tamga.platform.widths import datasheet_layout, propose_widths
from tamga.sources.documents.pdf_identity import PdfIdentity, identify

CERTAIN_PDF_SCORE = 0.9
GUESSED_PDF_SCORE = 0.4
_PACKAGE_ID = re.compile(r"[^a-z0-9_.-]+")


@dataclass
class InitOptions:
    """Command-line inputs of ``platform init``."""

    folder: Path
    non_interactive: bool = False
    device_id: str | None = None
    device_name: str | None = None
    kind: DeviceKind | None = None
    access_model: AccessModel | None = None


@dataclass
class InitReport:
    """What init recognized, asked, assumed and could not do (written to ``.index/``)."""

    recognized: list[dict[str, Any]] = field(default_factory=list)
    unrecognized: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    proposals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    questions: list[Exchange] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """JSON-serializable form."""
        return {
            "recognized": self.recognized,
            "unrecognized": self.unrecognized,
            "assumptions": self.assumptions,
            "proposals": self.proposals,
            "warnings": self.warnings,
            "missing_required": self.missing_required,
            "errors": self.errors,
            "questions": [q.__dict__ for q in self.questions],
        }


@dataclass
class InitOutcome:
    """Exit code, report and (when written) the manifest."""

    exit_code: ExitCode
    report: InitReport
    manifest: PlatformManifest | None = None


def core_api_range() -> str:
    """Compatible range for new packages: this Core's major version."""
    major = int(CORE_API_VERSION.split(".")[0])
    return f">={major}.0,<{major + 1}.0"


def revision_order_key(revision: str) -> tuple[int, int, str]:
    """Proposal order of revision strings: numbers first (numerically), then letters (``0 < A < B``)."""
    if revision.isdigit():
        return (0, int(revision), "")
    return (1, len(revision), revision.upper())


def _in_repo(root: Path, rel: Path) -> bool:
    """False when git ignores the file (vendor files kept out of the repository)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", rel.as_posix()],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return proc.returncode != 0


def _previous(root: Path) -> Package | None:
    try:
        return load_package(root)
    except PackageError:
        return None


@dataclass
class _Ctx:
    root: Path
    prompter: Prompter
    report: InitReport
    registries: Registries
    now: datetime
    previous: Package | None
    discarded: Package | None = None
    """The previous package when the user chose not to keep its approvals (its source entries still count)."""
    missing: dict[str, str] = field(default_factory=dict)
    """Previous sources that cannot back a fact now: path → why (not present / changed)."""
    decisions: list[DecisionRecord] = field(default_factory=list)

    def user(self, context: str) -> UserInputProvenance:
        return UserInputProvenance(context=f"platform init: {context}", given_at=self.now)

    def decide(self, slug: str, question: str, answer: str, applies_to: list[str], **extra: Any) -> DecisionRecord:
        """Record one answer of the user once; facts refer to it by id."""
        base = f"{slug}-{self.now.strftime('%Y%m%dt%H%M%Sz')}"
        known = {d.id for d in self.decisions}
        ident, n = base, 2
        while ident in known:
            ident, n = f"{base}-{n}", n + 1
        record = DecisionRecord(
            id=ident, question=question, answer=answer, given_at=self.now, applies_to=applies_to, **extra
        )
        self.decisions.append(record)
        return record

    def supported(self, p: Provenance) -> bool:
        """False when ``p`` (decisions resolved against the previous manifest) rests on a missing source."""
        prev = self.previous or self.discarded
        resolved = prev.manifest.resolve(p) if prev is not None else p
        return not any(r.file in self.missing for r in document_roots(resolved))

    def ask(self, question: str, proposal: str | None, choices: list[str] | None = None) -> str | None:
        answer = self.prompter.ask(question, proposal, choices)
        if not self.prompter.interactive and proposal is not None:
            self.report.assumptions.append(f"{question} -> assumed {proposal!r}")
        return answer


def _structural_entry(ctx: _Ctx, rec: Recognition, digest: str) -> SourceEntry | None:
    rel = rec.path.as_posix()
    kind, sub = rec.kind, rec.sub_format
    method = RecognitionMethod.CONTENT_SIGNATURE if kind.is_reference_code else RecognitionMethod.PARSER_SCORE
    score: float | None = round(rec.score, 2)
    label = kind.value + (f"/{sub.value}" if sub else "")
    if not rec.certain:
        choices = [k.value for k in SourceKind if k.is_structural or k.is_reference_code] + ["skip"]
        answer = ctx.ask(
            f"{rel}: recognized as {label} with low confidence ({score}); source kind?", kind.value, choices
        )
        if answer in (None, "skip"):
            ctx.report.unrecognized.append(rel)
            return None
        if ctx.prompter.interactive:
            method, score = RecognitionMethod.USER_DECLARED, None
            if answer != kind.value:
                kind = SourceKind(answer)
                sub = None
                if kind is SourceKind.C_HEADER:
                    subs = [s.value for s in SourceSubFormat]
                    sub = SourceSubFormat(
                        ctx.ask(f"{rel}: C header dialect?", SourceSubFormat.UNKNOWN.value, subs) or "unknown"
                    )
    return SourceEntry(
        path=rec.path,
        sha256=digest,
        kind=kind,
        sub_format=sub if kind is SourceKind.C_HEADER else None,
        recognition=method,
        recognition_score=score,
        in_repo=_in_repo(ctx.root, rec.path),
    )


def _pdf_entry(ctx: _Ctx, rec: Recognition, digest: str) -> tuple[SourceEntry, PdfIdentity]:
    rel = rec.path.as_posix()
    handle = ctx.registries.pdf_backend().open(ctx.root / rec.path)
    try:
        identity = identify(handle, rec.path.stem)
    finally:
        handle.close()
    kind, doc_id, revision = identity.kind, identity.doc_id.value, identity.revision.value
    asked = False
    if not identity.kind_certain:
        pdf_kinds = [k.value for k in SourceKind if k.is_pdf]
        kind = SourceKind(
            ctx.ask(f"{rel}: document kind? ({identity.kind_evidence})", kind.value, pdf_kinds) or kind.value
        )
        asked = True
    if not identity.doc_id.certain:
        doc_id = ctx.ask(f"{rel}: document id? (proposed from {identity.doc_id.evidence})", doc_id) or doc_id
        asked = True
    if not identity.revision.certain:
        revision = ctx.ask(f"{rel}: document revision? ({identity.revision.evidence}; '-' for none)", revision)
        asked = True
    if asked and ctx.prompter.interactive:
        method, score = RecognitionMethod.USER_DECLARED, None
    else:
        method = RecognitionMethod.PDF_METADATA
        score = CERTAIN_PDF_SCORE if not asked else GUESSED_PDF_SCORE
    entry = SourceEntry(
        path=rec.path,
        sha256=digest,
        kind=kind,
        doc_id=doc_id,
        revision=revision,
        recognition=method,
        recognition_score=score,
        in_repo=_in_repo(ctx.root, rec.path),
    )
    return entry, identity


def _reuse(ctx: _Ctx, rel: Path) -> SourceEntry | None:
    """An earlier user-declared entry for the same file (its decisions are not asked again)."""
    if ctx.previous is None:
        return None
    for s in ctx.previous.manifest.sources:
        if s.path == rel and s.recognition is RecognitionMethod.USER_DECLARED:
            return s
    return None


def _previous_decision(ctx: _Ctx, doc_id: str, revs: set[str]) -> tuple[str, Provenance] | None:
    """A user-confirmed latest revision of an earlier init for exactly these revisions."""
    if ctx.previous is None:
        return None
    prev = [s for s in ctx.previous.manifest.sources if s.doc_id == doc_id and s.revision]
    if {s.revision for s in prev} != revs:
        return None
    for s in prev:
        if s.supersedes and s.supersedes_provenance is not None and s.revision is not None:
            return s.revision, s.supersedes_provenance
    return None


def _kept_external_sources(ctx: _Ctx, found: set[Path]) -> list[SourceEntry]:
    """Earlier ``in_repo: false`` sources that are not on this disk (vendor files kept out of git).

    They stay in ``platform.yaml`` unchanged (path, hash, decisions) with a warning; dropping them
    would silently lose the facts they provide. A missing ``in_repo: true`` source is not kept.
    """
    prev = ctx.previous or ctx.discarded
    if prev is None:
        return []
    kept: list[SourceEntry] = []
    for s in prev.manifest.sources:
        if s.path in found or s.in_repo or (ctx.root / s.path).is_file():
            continue
        kept.append(s)
        ctx.report.warnings.append(
            f"{s.path.as_posix()}: external source (in_repo: false) not present here; its entry (path, sha256) is "
            "kept, but no fact that rests on it is carried over (source missing)"
        )
    return kept


def _missing_sources(ctx: _Ctx, found: dict[Path, str]) -> dict[str, str]:
    """Previous sources that are absent now or whose content changed (path → why)."""
    prev = ctx.previous or ctx.discarded
    out: dict[str, str] = {}
    for s in prev.manifest.sources if prev is not None else []:
        digest = found.get(s.path)
        if digest is None:
            out[s.path.as_posix()] = "not present"
        elif digest != s.sha256:
            out[s.path.as_posix()] = "changed (sha256 differs from the previous platform.yaml)"
    return out


def _previous_approvals(prev: PlatformManifest) -> list[str]:
    """Human decisions stored in a previous platform.yaml, one line each with its date when recorded."""
    lines: list[str] = []
    for d in prev.devices:
        for label, fact in (("name", d.name), ("kind", d.kind), ("access_model", d.access_model)):
            if fact is not None and isinstance(fact.provenance, UserInputProvenance):
                lines.append(f"device {d.id} {label} = {fact.value} ({fact.provenance.given_at:%Y-%m-%d %H:%M} UTC)")
    for s in prev.sources:
        if isinstance(s.supersedes_provenance, UserInputProvenance):
            lines.append(
                f"{s.doc_id} Rev. {s.revision} supersedes {', '.join(s.supersedes)} "
                f"({s.supersedes_provenance.given_at:%Y-%m-%d %H:%M} UTC)"
            )
        elif s.recognition is RecognitionMethod.USER_DECLARED:
            lines.append(f"source {s.path.as_posix()} declared as {s.kind.value} (no date recorded)")
    decided = {a for dec in prev.decisions for a in dec.applies_to}
    for dec in prev.decisions:
        lines.append(f"{dec.question} -> {dec.answer} ({dec.given_at:%Y-%m-%d %H:%M} UTC, decision {dec.id})")
    if prev.package.vendor_prefixes and "package.vendor_prefixes" not in decided:
        lines.append(f"vendor_prefixes = {', '.join(prev.package.vendor_prefixes)} (no date recorded)")
    for d in prev.devices:
        bp, ra = d.bus_protocol, d.register_addressing
        facts: tuple[tuple[str, Sourced[Any] | None], ...] = (
            ("bus_protocol.spi_mode", bp.spi_mode if bp else None),
            ("bus_protocol.max_clock_hz", bp.max_clock_hz if bp else None),
            ("register_addressing.address_width_bits", ra.address_width_bits if ra else None),
        )
        for label, confirmed in facts:
            if confirmed is not None and f"devices.{d.id}.{label}" not in decided:
                lines.append(f"device {d.id} {label} = {confirmed.value} confirmed earlier (no date recorded)")
        legacy = [
            o
            for o in (ra.data_width_overrides if ra else [])
            if any(isinstance(b, UserInputProvenance) for b in getattr(o.data_width_bits.provenance, "based_on", []))
        ]
        if legacy:
            dates = sorted(
                {
                    f"{b.given_at:%Y-%m-%d %H:%M} UTC"
                    for o in legacy
                    for b in getattr(o.data_width_bits.provenance, "based_on", [])
                    if isinstance(b, UserInputProvenance)
                }
            )
            lines.append(f"device {d.id}: data widths of {len(legacy)} register(s) confirmed ({', '.join(dates)})")
    return lines


def _ask_keep_approvals(ctx: _Ctx) -> None:
    """List the previous approvals with their dates and ask whether to keep them (never kept silently)."""
    if ctx.previous is None:
        return
    lines = _previous_approvals(ctx.previous.manifest)
    if not lines:
        return
    listing = "; ".join(lines)
    question = f"the existing platform.yaml holds these earlier approvals: {listing}. Keep these approvals?"
    answer = ctx.ask(question, "yes", ["yes", "no"])
    if not ctx.prompter.interactive:
        ctx.report.warnings.append(
            "earlier approvals kept without asking (--non-interactive): "
            + listing
            + "; run init interactively to review"
        )
    if answer == "no":
        ctx.report.warnings.append("earlier approvals discarded on request: " + listing)
        ctx.discarded, ctx.previous = ctx.previous, None


def _resolve_revisions(ctx: _Ctx, sources: list[SourceEntry]) -> list[SourceEntry] | None:
    by_doc: dict[str, list[SourceEntry]] = {}
    for s in sources:
        if s.kind.is_pdf and s.doc_id and s.revision:
            by_doc.setdefault(s.doc_id, []).append(s)
    out = list(sources)
    for doc_id, entries in sorted(by_doc.items()):
        revs = [e.revision for e in entries if e.revision]
        if len(revs) != len(set(revs)):
            ctx.report.missing_required.append(f"{doc_id}: two files share revision(s) {sorted(revs)}")
            return None
        if len(entries) < 2:
            continue
        ordered = sorted(revs, key=revision_order_key)
        kept = _previous_decision(ctx, doc_id, set(revs))
        prov: Provenance | None
        if kept is not None:
            latest, prov = kept
        else:
            question = f"{doc_id} has revisions {', '.join(ordered)}; which one is the latest?"
            latest = ctx.ask(question, ordered[-1], ordered) or ordered[-1]
            # Only a user's answer is recorded as the decision's provenance; an assumption has none.
            prov = ctx.user(f"{question} -> {latest}") if ctx.prompter.interactive else None
        olds = [r for r in ordered if r != latest]
        for i, s in enumerate(out):
            if s.doc_id == doc_id and s.revision == latest:
                out[i] = s.model_copy(update={"supersedes": olds, "supersedes_provenance": prov})
            elif s.doc_id == doc_id and s.supersedes:
                out[i] = s.model_copy(update={"supersedes": [], "supersedes_provenance": None})
    return out


def _device(ctx: _Ctx, opts: InitOptions, proposal_id: str | None) -> DeviceDefinition | None:
    prev = ctx.previous.manifest.devices[0] if ctx.previous else None
    device_id = opts.device_id or (prev.id if prev else None)
    if device_id is None:
        device_id = ctx.prompter.ask(
            "Device id (e.g. the part number)?", proposal_id if ctx.prompter.interactive else None
        )
    name: Sourced[str] | None = None
    if opts.device_name:
        name = Sourced[str](value=opts.device_name, provenance=ctx.user("--device-name"))
    elif prev is not None and prev.name is not None:
        name = prev.name
    elif ctx.prompter.interactive:
        answer = ctx.prompter.ask("Device name (optional, '-' to skip)?", None)
        if answer:
            name = Sourced[str](value=answer, provenance=ctx.user("device name"))

    def sourced_enum(value: Any, option: Any, prev_value: Any, question: str, enum: Any) -> Any:
        if option is not None:
            return Sourced[enum](value=option, provenance=ctx.user(f"--{question}"))
        if prev_value is not None:
            return prev_value
        answer = ctx.prompter.ask(f"Device {question}?", None, [e.value for e in enum])
        if answer is None:
            return None
        return Sourced[enum](value=enum(answer), provenance=ctx.user(question))

    kind = sourced_enum(None, opts.kind, prev.kind if prev else None, "kind", DeviceKind)
    access = sourced_enum(None, opts.access_model, prev.access_model if prev else None, "access-model", AccessModel)
    for label, value in (
        ("device id (--device)", device_id),
        ("kind (--kind)", kind),
        ("access_model (--access-model)", access),
    ):
        if value is None:
            ctx.report.missing_required.append(label)
    if device_id is None or kind is None or access is None:
        return None
    try:
        return DeviceDefinition(
            id=device_id,
            name=name,
            kind=kind,
            access_model=access,
            **(_carried(ctx, prev) if prev else {}),
        )
    except ValidationError as exc:
        ctx.report.errors.append(f"device: {exc.errors()[0]['msg']}")
        return None


def _carried(ctx: _Ctx, prev: DeviceDefinition) -> dict[str, Any]:
    """Facts of the previous device that still rest on present sources; the rest is dropped and reported."""
    dropped: list[str] = []

    def keep(label: str, fact: Any) -> Any:
        if fact is None or ctx.supported(fact.provenance):
            return fact
        dropped.append(label)
        return None

    ra = prev.register_addressing
    addressing = None
    if ra is not None:
        overrides = [o for o in ra.data_width_overrides if ctx.supported(o.data_width_bits.provenance)]
        if len(overrides) != len(ra.data_width_overrides):
            dropped.append(f"{len(ra.data_width_overrides) - len(overrides)} data width(s)")
        addressing = RegisterAddressing(
            address_width_bits=keep("register address width", ra.address_width_bits),
            default_data_width_bits=keep("default data width", ra.default_data_width_bits),
            data_width_overrides=overrides,
            address_stride=keep("address stride", ra.address_stride),
            auto_increment=keep("auto increment", ra.auto_increment),
        )
    bp = prev.bus_protocol
    bus = None
    if bp is not None:
        codes = [c for c in bp.command_codes if ctx.supported(c.value.provenance)]
        phases = [ph for ph in bp.phases if ctx.supported(ph.width_bits.provenance)]
        if len(codes) != len(bp.command_codes):
            dropped.append(f"{len(bp.command_codes) - len(codes)} bus command code(s)")
        if len(phases) != len(bp.phases):
            dropped.append(f"{len(bp.phases) - len(phases)} bus phase(s)")
        bus = BusProtocol(
            phases=phases,
            command_codes=codes,
            spi_mode=keep("spi_mode", bp.spi_mode),
            max_clock_hz=keep("max_clock_hz", bp.max_clock_hz),
            i2c_address=keep("i2c_address", bp.i2c_address),
        )
    blocks = [b for b in prev.blocks if ctx.supported(b.provenance)]
    if len(blocks) != len(prev.blocks):
        dropped.append(f"{len(prev.blocks) - len(blocks)} block(s)")
    if dropped:
        why = ", ".join(f"{path} ({reason})" for path, reason in sorted(ctx.missing.items()))
        ctx.report.warnings.append(
            f"device {prev.id}: not carried over because their source is missing ({why}): " + ", ".join(dropped)
        )
    return {
        "register_addressing": addressing,
        "bus_protocol": bus,
        "endianness": keep("endianness", prev.endianness),
        "blocks": blocks,
    }


_SPI_MODE = re.compile(r"\bSPI\s+mode\s*([0-3])\b", re.I)
_CPOL_CPHA = re.compile(r"CPOL\s*=\s*([01])\D{0,60}?CPHA\s*=\s*([01])", re.I | re.S)
_CLOCK = re.compile(r"(?:SCLK|SPI\s+clock|serial\s+clock)[^\n]{0,80}?(\d+(?:\.\d+)?)\s*(MHz|kHz)", re.I)


def _extract(field_name: str, text: str) -> Any:
    if field_name == "spi_mode":
        m = _SPI_MODE.search(text)
        if m:
            return SpiMode(m.group(1))
        m2 = _CPOL_CPHA.search(text)
        return SpiMode(str(int(m2.group(1)) * 2 + int(m2.group(2)))) if m2 else None
    m3 = _CLOCK.search(text)
    if m3 is None:
        return None
    return int(float(m3.group(1)) * (1_000_000 if m3.group(2).lower() == "mhz" else 1_000))


_BUS_QUERIES = {
    "spi_mode": "SPI mode CPOL CPHA clock polarity phase",
    "max_clock_hz": "SCLK frequency maximum SPI serial clock",
}


def _propose_bus(ctx: _Ctx, pkg: Package, device: DeviceDefinition) -> DeviceDefinition:
    if device.access_model.value is not AccessModel.SPI:
        return device
    provider = open_provider(pkg, create=False)
    index = FederatedDocumentIndex([provider])
    bp = device.bus_protocol or BusProtocol()
    updates: dict[str, Any] = {}
    for name, query in _BUS_QUERIES.items():
        if getattr(bp, name) is not None:
            continue
        env = index.search(query, SearchFilters(package_id=pkg.id), 5)
        found: tuple[Any, DocumentProvenance] | None = None
        for item in env.items:
            value = _extract(name, provider.chunk_text(item.chunk_id) or "")
            if value is not None:
                found = (value, item.provenance)
                break
        if found is None:
            ctx.report.warnings.append(f"bus_protocol.{name}: not found in the documents; left empty")
            continue
        value, prov = found
        shown = value.value if isinstance(value, SpiMode) else value
        text = f"bus_protocol.{name} = {shown} {format_provenance(prov)}"
        if not ctx.prompter.interactive:
            ctx.prompter.ask(f"accept {text}?", None)
            ctx.report.proposals.append(f"{text} (not written: needs confirmation, run init interactively)")
            continue
        if ctx.prompter.ask(f"accept {text}?", "yes", ["yes", "no"]) == "yes":
            ctx.decide(
                f"bus-{name.replace('_', '-')}",
                f"accept {text}?",
                "yes",
                [f"devices.{device.id}.bus_protocol.{name}"],
                shared_bases=[prov],
            )
            updates[name] = (
                Sourced[SpiMode](value=value, provenance=prov)
                if isinstance(value, SpiMode)
                else Sourced[int](value=value, provenance=prov)
            )
    provider.close()
    if not updates:
        return device
    return device.model_copy(update={"bus_protocol": bp.model_copy(update=updates)})


_ADDRESS_WIDTH = re.compile(r"\b(\d+)-bit\s+(?:register\s+)?address\b", re.I)
_ADDRESS_QUERY = "send address of register to read or write SPI transaction"


def _propose_addressing(ctx: _Ctx, pkg: Package, device: DeviceDefinition, build: RegisterBuild) -> DeviceDefinition:
    """Propose the register address width (document search) and per-register data widths (module widths).

    Both are written only when the user confirms; otherwise they are reported as proposals.
    """
    if device.access_model.value is AccessModel.MEMORY_MAPPED:
        return device
    addressing = device.register_addressing or RegisterAddressing()
    updates: dict[str, Any] = {}
    provider = open_provider(pkg, create=False)
    try:
        if addressing.address_width_bits is None:
            env = FederatedDocumentIndex([provider]).search(_ADDRESS_QUERY, SearchFilters(package_id=pkg.id), 5)
            for item in env.items:
                m = _ADDRESS_WIDTH.search(provider.chunk_text(item.chunk_id) or "")
                if m is None:
                    continue
                text = f"register_addressing.address_width_bits = {m.group(1)} {format_provenance(item.provenance)}"
                if not ctx.prompter.interactive:
                    ctx.prompter.ask(f"accept {text}?", None)
                    ctx.report.proposals.append(f"{text} (not written: needs confirmation, run init interactively)")
                elif ctx.prompter.ask(f"accept {text}?", "yes", ["yes", "no"]) == "yes":
                    updates["address_width_bits"] = Sourced[int](value=int(m.group(1)), provenance=item.provenance)
                    ctx.decide(
                        "address-width",
                        f"accept {text}?",
                        "yes",
                        [f"devices.{device.id}.register_addressing.address_width_bits"],
                        shared_bases=[item.provenance],
                    )
                break
        if not addressing.data_width_overrides and addressing.default_data_width_bits is None:
            registers = list(build.database.registers(package_id=pkg.id, device_id=device.id))
            c_sources = [
                (s, pkg.root / s.path)
                for s in pkg.manifest.sources
                if s.kind.is_reference_code and (pkg.root / s.path).is_file()
            ]
            layout = datasheet_layout(provider.visible_chunks(SearchFilters(package_id=pkg.id)))
            proposal = propose_widths(registers, c_sources, layout)
            ctx.report.warnings += [f"register widths: {n}" for n in proposal.notes]
            if proposal.withdrawn:
                ctx.report.warnings += [f"register width proposal withdrawn: {c}" for c in proposal.conflicts]
            elif proposal.overrides:
                example = proposal.overrides[0]
                text = (
                    f"register data widths for {len(proposal.overrides)} register(s) ({proposal.corroborated} "
                    f"corroborated by vendor code and datasheet, {proposal.heuristic} heuristic), e.g. "
                    f"{example[0]} = {example[1]} bit {format_provenance(example[2])}"
                )
                question = f"accept {text}?"
                if not ctx.prompter.interactive:
                    ctx.prompter.ask(question, None)
                    ctx.report.proposals.append(f"{text} (not written: needs confirmation, run init interactively)")
                elif ctx.prompter.ask(question, "yes", ["yes", "no"]) == "yes":
                    shared, shared_rule = proposal.shared()
                    decision = ctx.decide(
                        "data-widths",
                        question,
                        "yes",
                        [f"devices.{device.id}.register_addressing.data_width_overrides"],
                        rule=shared_rule,
                        shared_bases=shared,
                    )
                    updates["data_width_overrides"] = proposal.confirmed_by(decision.id)
    finally:
        provider.close()
    if not updates:
        return device
    return device.model_copy(update={"register_addressing": addressing.model_copy(update=updates)})


def _carried_prefixes(ctx: _Ctx) -> list[str]:
    """Previous vendor prefixes, unless the source they came from is missing (then dropped and reported)."""
    if ctx.previous is None or not ctx.previous.manifest.package.vendor_prefixes:
        return []
    prev = ctx.previous.manifest
    decision = next((d for d in prev.decisions if "package.vendor_prefixes" in d.applies_to), None)
    if decision is not None:
        lost = sorted({r.file for b in decision.shared_bases for r in document_roots(b) if r.file in ctx.missing})
    else:  # recorded before decisions existed: the prefixes came from a C header, which one is not known
        lost = sorted(
            s.path.as_posix()
            for s in prev.sources
            if s.kind is SourceKind.C_HEADER and s.path.as_posix() in ctx.missing
        )
    if lost:
        ctx.report.warnings.append(
            f"vendor_prefixes {', '.join(prev.package.vendor_prefixes)} not carried over: "
            f"source missing ({', '.join(lost)})"
        )
        return []
    return list(prev.package.vendor_prefixes)


def _used(ctx: _Ctx, device: DeviceDefinition) -> list[DecisionRecord]:
    """Recorded decisions that something in the manifest still refers to (or that apply to the package)."""
    refs = {
        b.decision_id
        for derived in _derived_in(device)
        for b in derived.based_on
        if isinstance(b, DecisionRefProvenance)
    }
    # A decision referenced by facts lives as long as one of them; the others (prefixes, bus facts, address
    # width) carry their source in shared_bases and were already dropped with it.
    return [
        d for d in ctx.decisions if d.id in refs or not any(a.endswith("data_width_overrides") for a in d.applies_to)
    ]


def _derived_in(node: Any) -> list[DerivedProvenance]:
    out: list[DerivedProvenance] = []
    if isinstance(node, DerivedProvenance):
        out.append(node)
    if isinstance(node, BaseModel):
        for name in type(node).model_fields:
            out += _derived_in(getattr(node, name))
    elif isinstance(node, list | tuple):
        for item in node:
            out += _derived_in(item)
    return out


def run_init(opts: InitOptions, prompter: Prompter, registries: Registries | None = None) -> InitOutcome:
    """Run ``platform init`` (see module docstring)."""
    report = InitReport()
    root = opts.folder
    if not root.is_dir():
        report.errors.append(f"not a directory: {root}")
        return InitOutcome(ExitCode.INVALID_INPUT, report)
    registries = registries or default_registries()
    ctx = _Ctx(root, prompter, report, registries, datetime.now(UTC), _previous(root))
    _ask_keep_approvals(ctx)
    recognized, unknown = recognize(root, registries)
    report.unrecognized = [u.as_posix() for u in unknown]
    sources: list[SourceEntry] = []
    identities: list[PdfIdentity] = []
    found: dict[Path, str] = {}
    for rec in recognized:
        digest = store.sha256_of(root / rec.path)
        found[rec.path] = digest
        reused = _reuse(ctx, rec.path)
        if reused is not None:
            entry: SourceEntry | None = reused.model_copy(update={"sha256": digest})
        elif rec.parser_id in {p.parser_id for p in registries.document_parsers.all()}:
            entry, identity = _pdf_entry(ctx, rec, digest)
            identities.append(identity)
        else:
            entry = _structural_entry(ctx, rec, digest)
        if entry is None:
            continue
        sources.append(entry)
        report.recognized.append(
            {
                "path": rec.path.as_posix(),
                "kind": entry.kind.value,
                "sub_format": entry.sub_format.value if entry.sub_format else None,
                "doc_id": entry.doc_id,
                "revision": entry.revision,
                "recognition": entry.recognition.value,
                "score": entry.recognition_score,
            }
        )
    ctx.missing = _missing_sources(ctx, found)
    sources += _kept_external_sources(ctx, {s.path for s in sources})
    if ctx.previous is not None:
        ctx.decisions = [
            d
            for d in ctx.previous.manifest.decisions
            if all(r.file not in ctx.missing for b in d.shared_bases for r in document_roots(b))
        ]
    resolved = _resolve_revisions(ctx, sources)
    proposal_id = next((i.doc_id.value for i in identities if i.kind is SourceKind.PDF_DATASHEET), None)
    device = _device(ctx, opts, proposal_id)
    if resolved is None or device is None:
        report.questions = list(prompter.log)
        code = (
            ExitCode.INVALID_INPUT
            if report.errors and not report.missing_required
            else ExitCode.REQUIRED_INFO_UNRECOGNIZED
        )
        return InitOutcome(code, report)
    prev_pkg = ctx.previous.manifest.package if ctx.previous else None
    package_id = (
        prev_pkg.id if prev_pkg else (_PACKAGE_ID.sub("_", root.resolve().name.lower()).strip("_.-") or "package")
    )
    info = PackageInfo(
        id=package_id,
        version=prev_pkg.version if prev_pkg else "0.1.0",
        core_api_version=prev_pkg.core_api_version if prev_pkg else core_api_range(),
        description=prev_pkg.description if prev_pkg else None,
        vendor_prefixes=_carried_prefixes(ctx),
        placeholder_tokens=prev_pkg.placeholder_tokens if prev_pkg else [],
    )
    try:
        draft = PlatformManifest(package=info, devices=[device], sources=resolved, decisions=_used(ctx, device))
    except ValidationError as exc:
        report.errors.append(f"platform.yaml would be invalid: {exc.errors()[0]['msg']}")
        return InitOutcome(ExitCode.INVALID_INPUT, report)
    build = build_register_database(Package(root, draft), registries)
    kept = {s.path.as_posix() for s in resolved if not s.in_repo and not (root / s.path).is_file()}
    for problem in build.problems:
        if problem.path in kept:
            continue  # already reported as a kept external source
        report.errors.append(f"{problem.path}: {problem.message}")
    if report.errors:
        report.questions = list(prompter.log)
        return InitOutcome(ExitCode.INVALID_INPUT, report)
    candidates = build.prefix_candidates()
    if not info.vendor_prefixes and candidates:
        listed = ", ".join(f"{c.prefix} {format_provenance(c.provenance)}" for c in candidates)
        question = f"use the naming prefixes {listed} as vendor_prefixes (stripped for normalized matches)?"
        if not ctx.prompter.interactive:
            ctx.prompter.ask(question, None)
            report.proposals.append(
                f"vendor_prefixes = {', '.join(c.prefix for c in candidates)} from {listed}"
                " (not written: needs confirmation, run init interactively)"
            )
        elif ctx.prompter.ask(question, "yes", ["yes", "no"]) == "yes":
            info = info.model_copy(update={"vendor_prefixes": [c.prefix for c in candidates]})
            ctx.decide(
                "vendor-prefixes",
                question,
                "yes",
                ["package.vendor_prefixes"],
                shared_bases=[c.provenance for c in candidates],
            )
            # the register database is rebuilt so its naming rules include the confirmed prefixes
            build = build_register_database(Package(root, draft.model_copy(update={"package": info})), registries)
    updates: dict[str, Any] = {"blocks": build.blocks() or device.blocks}
    codes = build.command_codes()
    if codes and device.access_model.value is not AccessModel.MEMORY_MAPPED:
        bp = device.bus_protocol or BusProtocol()
        if not bp.command_codes:
            updates["bus_protocol"] = bp.model_copy(update={"command_codes": codes})
    device = device.model_copy(update=updates)
    manifest = PlatformManifest(package=info, devices=[device], sources=resolved, decisions=_used(ctx, device))
    comments = _comments(report)
    write_manifest(root, manifest, comments)
    pkg = Package(root, manifest)
    provider = open_provider(pkg, create=True)
    try:
        idx = index_documents(pkg, registries, provider, build, force=True)
    finally:
        provider.close()
    for problem in idx.problems:
        report.warnings.append(f"{problem.path}: {problem.message}")
    device = _propose_bus(ctx, pkg, device)
    device = _propose_addressing(ctx, pkg, device, build)
    provider = open_provider(pkg, create=False)
    try:
        coverage, details = compute_coverage(pkg, build, provider)
    finally:
        provider.close()
    manifest = PlatformManifest(
        package=info,
        devices=[device],
        sources=resolved,
        coverage=CoverageSummary.model_validate(coverage.summary().model_dump()),
        decisions=_used(ctx, device),
    )
    report.questions = list(prompter.log)
    write_manifest(root, manifest, _comments(report))
    details["unrecognized_files"] = report.unrecognized
    store.write_json(root, store.COVERAGE, details)
    store.write_json(root, store.INIT_REPORT, report.to_json())
    return InitOutcome(ExitCode.OK, report, manifest)


def _comments(report: InitReport) -> list[str]:
    lines = [
        f"Generated by '{CLI_NAME} platform init' on {datetime.now(UTC).date().isoformat()}; edit freely.",
        "sources[].recognition says how each file was recognized; user answers carry origin=user_input.",
        "Details: .index/init_report.json and .index/coverage.json.",
    ]
    if report.assumptions:
        lines.append("")
        lines.append("ASSUMPTIONS (made with --non-interactive; confirm or correct):")
        lines += [f"  - {a}" for a in report.assumptions]
    if report.proposals:
        lines.append("")
        lines.append("PROPOSED, NOT WRITTEN (confirm by running init interactively):")
        lines += [f"  - {p}" for p in report.proposals]
    return lines
