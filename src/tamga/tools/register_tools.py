"""``register_lookup``: register facts from structural sources, never from another register.

Layer: tools. Resolution follows :mod:`tamga.core.lookup_policy`: only identity matches (exact,
normalized, prefix-stripped, pattern, alias) are results. Per result item: the definition (address,
width, access, reset value, fields, each with provenance), the device's ``access_model`` and the
width used for access (:func:`tamga.platform.build.width_status`; a width resting on a missing source is
not used). Envelope warnings:

* ``SOURCE_CONFLICT`` — two sources disagree; both values are in ``conflicts`` with their provenance. This
  includes the reset value stated by the data sheet's register detail line (``cited``) when it differs from
  the structural source's (:mod:`tamga.platform.datasheet_registers`);
* ``FACT_MISSING`` — no source states the width (no access code will be generated for it);
* ``DEVICE_SPECIFIC`` — the document chunk that defines the register restricts it (or one of its
  fields) to another device of a multi-device document; the status stays ``ok``.

Not found: ``REGISTER_NOT_FOUND`` with the closest *different* names as candidates and a hint to call
``doc_search``. If only a document defines the name (``cited_only``), no exact value is given: the hint
cites the defining page and points to ``doc_search``.
"""

from __future__ import annotations

from tamga.core.enums import Profile, ResultStatus, weakest_confidence
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError, WarningCode
from tamga.core.identifiers import AliasTable, match_identifier
from tamga.core.lookup_policy import RESULT_KINDS, NameMatch, resolve_register_name
from tamga.core.provenance import confidence_of, format_provenance
from tamga.core.registers import RegisterDefinition
from tamga.core.search import SearchFilters
from tamga.core.tool_names import ToolName
from tamga.platform.build import open_provider, width_status
from tamga.platform.datasheet_registers import reset_conflict
from tamga.platform.device_notes import notes_for
from tamga.tools.context import LoadedDevice, ToolContext
from tamga.tools.models import (
    RegisterLookupInput,
    RegisterLookupItem,
    RegisterLookupOutput,
    register_not_found_error,
)


def _device_warnings(d: LoadedDevice, reg: RegisterDefinition) -> list[EnvelopeWarning]:
    """DEVICE_SPECIFIC warnings from the chunks that define ``reg``."""
    if not any(s.kind.is_pdf for s in d.package.manifest.sources):
        return []
    out: list[EnvelopeWarning] = []
    try:
        provider = open_provider(d.package, create=False)
    except RuntimeError:
        return []
    try:
        if not provider.health().available:
            return []
        hits = provider.search(reg.name, SearchFilters(package_id=d.package.id), 10)
        fields = {f.name for f in reg.fields}
        for hit in hits:
            if not hit.defines_identifier:
                continue
            text = provider.chunk_text(hit.chunk_id) or ""
            for note in notes_for(d.package, hit.provenance, text):
                if note.applies_to_package:
                    continue
                named = sorted(f for f in fields if f in note.excerpt)
                what = f"fields {', '.join(named)} of {reg.name}" if named else reg.name
                out.append(
                    EnvelopeWarning(
                        code=WarningCode.DEVICE_SPECIFIC,
                        message=f"{format_provenance(hit.provenance)} restricts content of {what} to {note.device}, "
                        f"not {d.device_id}: …{note.excerpt[-200:]}",
                        component=reg.name,
                    )
                )
    finally:
        provider.close()
    return out


def _cited_only(d: LoadedDevice, name: str) -> list[tuple[str, str]]:
    """(identifier, citation) of document-only definitions matching ``name`` by identity."""
    if not any(s.kind.is_pdf for s in d.package.manifest.sources):
        return []
    rules = d.package.manifest.package.identifier_rules()
    try:
        provider = open_provider(d.package, create=False)
    except RuntimeError:
        return []
    try:
        if not provider.health().available:
            return []
        out: list[tuple[str, str]] = []
        for ident, prov in provider.defined_identifiers(SearchFilters(package_id=d.package.id)):
            m = match_identifier(name, ident, rules, AliasTable((), rules))
            if m is not None and m.kind in RESULT_KINDS:
                out.append((ident, format_provenance(prov)))
        return out
    finally:
        provider.close()


def _shape(reg: RegisterDefinition, params: RegisterLookupInput, profile: Profile) -> RegisterDefinition:
    if profile is Profile.COMPACT:
        return reg.model_copy(update={"fields": [], "description": None})
    if not params.include_fields:
        return reg.model_copy(update={"fields": []})
    if profile is Profile.STANDARD:
        fields = [f.model_copy(update={"enumerated_values": [], "description": None}) for f in reg.fields]
        return reg.model_copy(update={"fields": fields})
    return reg


def register_lookup(ctx: ToolContext, params: RegisterLookupInput) -> RegisterLookupOutput:
    """Look up ``params.name`` (see module docstring)."""
    profile = ctx.profile(params.profile)
    selected = ctx.find(params.package, params.device)
    if not selected:
        problems = "; ".join(p.render() for p in ctx.problems_for(ToolName.REGISTER_LOOKUP)) or "none"
        error = ToolError.of(
            ErrorCode.PACKAGE_NOT_FOUND,
            f"no loaded package/device matches package={params.package!r} device={params.device!r}",
            hint=f"Call {ToolName.PLATFORM_INFO.value} for the loaded packages. Startup problems: {problems}",
        )
        return RegisterLookupOutput.failure(error, profile)
    items: list[RegisterLookupItem] = []
    warnings: list[EnvelopeWarning] = []
    closest: list[NameMatch] = []
    cited: list[tuple[str, str]] = []
    for d in selected:
        db = ctx.build(d.package).database
        device = d.package.manifest.device(d.device_id)
        assert device is not None
        rules = d.package.manifest.package.identifier_rules()
        aliases = AliasTable(db.aliases(d.package.id), rules)
        result = db.lookup(params.name, package_id=d.package.id, device_id=d.device_id, block=params.block)
        if not result.registers:
            names = {r.name for r in db.registers(package_id=d.package.id, device_id=d.device_id, block=params.block)}
            closest += resolve_register_name(params.name, names, rules, aliases).closest
            cited += _cited_only(d, params.name)
            continue
        for reg in result.registers:
            match = resolve_register_name(params.name, [reg.name], rules, aliases).results[0].match
            conflicts = [c for c in result.conflicts if c.key == reg.key()]
            sheet_conflict = reset_conflict(reg, ctx.datasheet_registers(d.package).get(reg.name))
            if sheet_conflict is not None:
                conflicts.append(sheet_conflict)
            width, lost = width_status(d.package, reg)
            items.append(
                RegisterLookupItem(
                    match_tier=match.tier,
                    match_kind=match.kind,
                    match_warning=match.warning,
                    definition=_shape(reg, params, profile),
                    conflicts=conflicts,
                    access_model=device.access_model,
                    data_width=width,
                    provenance=reg.provenance,
                )
            )
            for c in conflicts:
                values = "; ".join(f"{v.value} {format_provenance(v.provenance)}" for v in c.values)
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.SOURCE_CONFLICT,
                        message=f"{reg.name} {c.attribute}: {values}",
                        component=reg.name,
                    )
                )
            if width is None:
                warnings.append(
                    EnvelopeWarning(
                        code=WarningCode.FACT_MISSING,
                        message=(
                            f"data width of {reg.name} not used: {lost}; no access code is generated for it"
                            if lost
                            else f"no source states the data width of {reg.name}; it is left empty and no access "
                            f"code is generated for it (look it up with {ToolName.DOC_SEARCH.value})"
                        ),
                        component=reg.name,
                    )
                )
            warnings += _device_warnings(d, reg)
    if not items:
        if cited:
            ident, citation = cited[0]
            error = ToolError.of(
                ErrorCode.REGISTER_NOT_FOUND,
                f"register {params.name!r} is defined only in a document ({ident} {citation}); no structural "
                "source gives exact values",
                hint=f"Read the definition at {citation} with {ToolName.DOC_SEARCH.value}(query={ident!r}) and cite "
                "that page for every value; do not present the values as exact.",
                suggested_tool=ToolName.DOC_SEARCH.value,
                suggested_query=ident,
                cited_only=[{"identifier": i, "citation": c} for i, c in cited],
            )
        else:
            seen: dict[str, NameMatch] = {}
            for m in sorted(closest, key=NameMatch.sort_key):
                seen.setdefault(m.name, m)
            error = register_not_found_error(params.name, list(seen.values())[:5])
        return RegisterLookupOutput.failure(error, profile)
    return RegisterLookupOutput(
        status=ResultStatus.OK,
        confidence=weakest_confidence([confidence_of(i.provenance) for i in items]),
        profile=profile,
        items=items,
        warnings=warnings,
        provenance=[i.provenance for i in items],
    )
