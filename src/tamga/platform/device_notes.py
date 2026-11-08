"""Device applicability notes for packages whose documents cover several devices.

Layer: application. Uses :mod:`tamga.sources.documents.applicability` to find statements that
restrict content to one device (``AIN6 (X1 only)``) in documents whose ``doc_id`` names several
devices, and says whether each applies to the package's own device(s). ``doc_search`` results
carry these notes (a warning when the content is for another device) and the coverage report
lists them with the registers the chunk defines.
"""

from __future__ import annotations

from dataclasses import dataclass

from tamga.core.provenance import DocumentProvenance, format_provenance
from tamga.platform.build import Package
from tamga.sources.documents.applicability import DeviceRestriction, covered_devices, device_restrictions


@dataclass(frozen=True)
class DeviceNote:
    """One restriction found in a chunk, judged against the package's devices."""

    device: str
    kind: str
    heuristic: bool
    excerpt: str
    applies_to_package: bool

    def render(self, package_devices: list[str]) -> str:
        """One-line form, e.g. ``AD5940 only (not this package's device AD5941): …``."""
        target = (
            "this package's device"
            if self.applies_to_package
            else f"not this package's device {', '.join(package_devices)}"
        )
        how = "inferred from the sentence" if self.heuristic else "stated"
        return f"{self.device} only ({target}; {how}): {self.excerpt}"


def package_devices(pkg: Package) -> list[str]:
    """Device ids of a package."""
    return [d.id for d in pkg.manifest.devices]


def notes_for(pkg: Package, provenance: DocumentProvenance, text: str) -> list[DeviceNote]:
    """Applicability notes of one chunk of ``pkg``."""
    devices = covered_devices(provenance.doc_id)
    own = {d.upper() for d in package_devices(pkg)}
    return [_note(r, own) for r in device_restrictions(text, devices)]


def _note(r: DeviceRestriction, own: set[str]) -> DeviceNote:
    return DeviceNote(
        device=r.device,
        kind=r.kind.value,
        heuristic=r.heuristic,
        excerpt=r.excerpt,
        applies_to_package=r.device.upper() in own,
    )


def coverage_notes(
    pkg: Package, chunks: list[tuple[str, str, DocumentProvenance, list[str]]]
) -> list[dict[str, object]]:
    """Every restriction of the package's visible chunks, with citation and the registers defined there."""
    out: list[dict[str, object]] = []
    for chunk_id, text, prov, defined in chunks:
        for n in notes_for(pkg, prov, text):
            out.append(
                {
                    "device": n.device,
                    "applies_to_package": n.applies_to_package,
                    "kind": n.kind,
                    "heuristic": n.heuristic,
                    "citation": format_provenance(prov),
                    "chunk_id": chunk_id,
                    "defines": defined,
                    "excerpt": n.excerpt,
                }
            )
    return out
