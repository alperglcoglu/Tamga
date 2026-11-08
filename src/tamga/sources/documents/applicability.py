"""Device applicability statements in documents that cover several devices.

Layer: sources/documents. A data sheet may cover several parts (``doc_id`` ``X1/X2``). Text that
restricts a fact to one of them must not be cited for the other. Recognized statements (device
names come from the document's ``doc_id``; no vendor naming is built in):

| Kind | Example | Certainty |
|---|---|---|
| ``only`` | ``AIN6 (X1 only)``, ``GPIO5 is available on X1 only``, ``only available on the X2`` | explicit |
| ``names_one_device`` | ``The X1 features eight GPIO pins``, ``X1: 48-lead LFCSP`` | heuristic |

``names_one_device`` is a sentence naming exactly one covered device as its subject. A sentence
naming several covered devices (``X1/X2``, ``X1 and X2``) restricts nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class RestrictionKind(StrEnum):
    """How a restriction was recognized."""

    ONLY = "only"
    NAMES_ONE_DEVICE = "names_one_device"


@dataclass(frozen=True)
class DeviceRestriction:
    """A statement restricting some content to one device."""

    device: str
    kind: RestrictionKind
    excerpt: str

    @property
    def heuristic(self) -> bool:
        """True when the restriction was inferred from sentence shape, not an explicit 'only'."""
        return self.kind is RestrictionKind.NAMES_ONE_DEVICE


def covered_devices(doc_id: str | None) -> list[str]:
    """Devices a document covers, from a ``doc_id`` such as ``X1/X2`` (fewer than two: none)."""
    if not doc_id:
        return []
    parts = [p.strip() for p in re.split(r"[/,]", doc_id) if p.strip()]
    return parts if len(parts) >= 2 else []


_CONTEXT = 80


def _sentences(text: str) -> list[tuple[str, str]]:
    """(sentence, excerpt) pairs; the excerpt adds up to 80 characters of preceding context."""
    flat = " ".join(text.split())
    out: list[tuple[str, str]] = []
    pos = 0
    for part in re.split(r"(?<=[.;])\s+|\s*►\s*", flat):
        start = flat.find(part, pos)
        pos = start + len(part)
        if part.strip():
            before = flat[max(0, start - _CONTEXT) : start]
            out.append((part.strip(), (("…" + before) if start > _CONTEXT else before) + part))
    return out


def device_restrictions(text: str, devices: list[str]) -> list[DeviceRestriction]:
    """Restrictions in ``text`` to one of ``devices`` (empty when fewer than two devices)."""
    if len(devices) < 2:
        return []
    names = "|".join(re.escape(d) for d in sorted(devices, key=len, reverse=True))
    word = rf"(?<![A-Za-z0-9/])(?P<dev>{names})(?![A-Za-z0-9/])"
    only = re.compile(
        rf"\(\s*{word}\s+only\s*\)|{word}\s+only\b|(?:available|supported|present)\s+(?:on|in|for)\s+(?:the\s+)?{word}\s+only"
        rf"|only\s+(?:available|supported|present)\s+(?:on|in|for)\s+(?:the\s+)?{word}".replace("(?P<dev>", "(?:"),
        re.I,
    )
    dev_rx = re.compile(word, re.I)
    subjects = [
        re.compile(rf"(?:^|\bthe\s+){word}\s+(?:has|have|features|provides|supports|contains|is|offers)\b", re.I),
        re.compile(rf"^{word}\s*:", re.I),
    ]
    found: dict[tuple[str, RestrictionKind, str], None] = {}
    for sentence, excerpt in _sentences(text):
        named = {m.group("dev").upper() for m in dev_rx.finditer(sentence)}
        canonical = {d.upper(): d for d in devices}
        if only.search(sentence):
            for om in only.finditer(sentence):
                hit = dev_rx.search(om.group(0))
                if hit is not None:
                    found[(canonical[hit.group("dev").upper()], RestrictionKind.ONLY, excerpt[-320:].strip())] = None
            continue
        subject: re.Match[str] | None = None
        for rx in subjects:
            subject = rx.search(sentence)
            if subject is not None:
                break
        if subject is not None and len(named) == 1:
            found[(canonical[subject.group("dev").upper()], RestrictionKind.NAMES_ONE_DEVICE, sentence[:240])] = None
    return [DeviceRestriction(device=d, kind=k, excerpt=e) for d, k, e in found]
