"""``platform_info``: loaded packages and devices, access model, bus facts, coverage, startup problems.

Layer: tools. One item per (package, selected device). Startup problems (missing toolchain, analyzer or
package found when the server started) are returned as envelope warnings naming the affected tools,
because the agent cannot see the server's stderr; the envelope is then ``partial``.
"""

from __future__ import annotations

from tamga.core.device import AccessModel, DeviceDefinition
from tamga.core.enums import Profile, ResultStatus, weakest_confidence
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.provenance import DerivedProvenance, Provenance, confidence_of
from tamga.platform.build import effective_width, width_status
from tamga.platform.check import missing_bus_facts
from tamga.tools.context import LoadedDevice, ToolContext
from tamga.tools.models import PlatformInfoInput, PlatformInfoItem, PlatformInfoOutput


def startup_warnings(ctx: ToolContext) -> list[EnvelopeWarning]:
    """Startup problems as envelope warnings (code, one-line message with the affected tools)."""
    return [EnvelopeWarning(code=p.code, message=p.render(), component=p.location or None) for p in ctx.problems]


def _missing(ctx: ToolContext, d: LoadedDevice, device: DeviceDefinition) -> list[str]:
    missing = [f"bus_protocol.{m}" for m in missing_bus_facts(device)]
    if device.access_model.value is not AccessModel.MEMORY_MAPPED:
        addressing = device.register_addressing
        if addressing is None or addressing.address_width_bits is None:
            missing.append("register_addressing.address_width_bits")
    regs = ctx.build(d.package).database.registers(package_id=d.package.id, device_id=device.id)
    without = sorted({r.name for r in regs if effective_width(d.package, r) is None})
    if without:
        shown = ", ".join(without[:5]) + (" …" if len(without) > 5 else "")
        missing.append(f"data width of {len(without)} register(s): {shown}")
    lost = sorted({w for r in regs if (w := width_status(d.package, r)[1]) is not None})
    missing += [f"invalidated: {w}" for w in lost]
    missing += [f"source missing: {path} ({why})" for path, why in sorted(d.package.missing_sources.items())]
    return missing


def _item(ctx: ToolContext, d: LoadedDevice, profile: Profile) -> PlatformInfoItem:
    manifest = d.package.manifest
    device = manifest.device(d.device_id)
    assert device is not None  # the config loader checked it
    basis: list[Provenance] = [device.kind.provenance, device.access_model.provenance]
    prov = DerivedProvenance(rule=f"device {device.id} entry of {d.package.id}/platform.yaml", based_on=basis)
    detailed = profile is not Profile.COMPACT
    return PlatformInfoItem(
        package_id=d.package.id,
        package_version=manifest.package.version,
        device_id=device.id,
        kind=device.kind.value,
        access_model=device.access_model.value,
        blocks=[b.name for b in device.blocks] if detailed else [],
        source_count=len(manifest.sources),
        coverage=manifest.coverage,
        bus_protocol=device.bus_protocol if detailed else None,
        register_addressing=device.register_addressing if profile is Profile.FULL else None,
        missing_facts=_missing(ctx, d, device) if detailed else [],
        sources=list(manifest.sources) if profile is Profile.FULL else [],
        provenance=prov,
    )


def platform_info(ctx: ToolContext, params: PlatformInfoInput) -> PlatformInfoOutput:
    """Describe the selected packages/devices (see module docstring)."""
    profile = ctx.profile(params.profile)
    selected = ctx.find(params.package, params.device)
    warnings = startup_warnings(ctx)
    if not selected:
        what = f"package {params.package!r}" if params.package else "package"
        detail = f" with device {params.device!r}" if params.device else ""
        problems = "; ".join(w.message for w in warnings) or "none"
        error = ToolError.of(
            ErrorCode.PACKAGE_NOT_FOUND,
            f"no loaded {what}{detail}",
            hint=f"Loaded: {[f'{x.package.id}/{x.device_id}' for x in ctx.packages] or 'none'}. Startup problems: "
            f"{problems}. Fix the project config or run 'platform check' on the package.",
        )
        return PlatformInfoOutput.failure(error, profile)
    items = [_item(ctx, d, profile) for d in selected]
    return PlatformInfoOutput(
        status=ResultStatus.PARTIAL if warnings else ResultStatus.OK,
        confidence=weakest_confidence([confidence_of(i.provenance) for i in items]),
        profile=profile,
        items=items,
        warnings=warnings,
        provenance=[i.provenance for i in items],
    )
