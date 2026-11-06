"""Register source parser for the hand-written ``register_json`` format.

Layer: sources/registers. The file is validated against
:class:`tamga.core.register_json.RegisterJsonDocument` (a datasheet citation is mandatory for
every register). Each register's provenance is the ``register_json`` file and the line of its
``"name"`` entry, plus the cited datasheet's id, revision, section and table; the cited page
stays in the file entry the line points at (page locators are only valid for PDF provenance).
A field with its own datasheet citation gets its own provenance.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import ValidationError

from tamga.core.enums import SourceKind
from tamga.core.parsers import ParseContext, RegisterParseResult
from tamga.core.provenance import DocumentProvenance, LineRange
from tamga.core.register_json import DatasheetReference, RegisterJsonDocument
from tamga.core.registers import FieldDefinition, RegisterAddress, RegisterDefinition
from tamga.core.structured_log import log_source_access
from tamga.sources.registers.hints import SourceHints


def _line_of(lines: list[str], name: str, start: int) -> int:
    rx = re.compile(r'"name"\s*:\s*' + re.escape(json.dumps(name)))
    for i in range(start, len(lines)):
        if rx.search(lines[i]):
            return i + 1
    return start + 1


class RegisterJsonParser:
    """``register_json`` parser (schema-validated)."""

    parser_id = "register_json"
    source_kinds = frozenset({SourceKind.REGISTER_JSON})

    def can_parse(self, path: Path) -> float:
        """A JSON object with ``device_id`` and a ``registers`` list."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return 0.0
        if isinstance(data, dict) and isinstance(data.get("registers"), list) and "device_id" in data:
            return 0.95 if "schema_version" in data else 0.85
        return 0.0

    def parse(self, path: Path, context: ParseContext) -> RegisterParseResult:
        """Validate and convert; a schema violation raises ``ValueError`` with the location."""
        return self.parse_with_hints(path, context)[0]

    def _prov(self, context: ParseContext, line: int, ref: DatasheetReference) -> DocumentProvenance:
        return DocumentProvenance(
            source_kind=SourceKind.REGISTER_JSON,
            file=context.relative_path,
            source_hash=context.source_hash,
            lines=LineRange(start=line, end=line),
            doc_id=ref.doc_id,
            revision=ref.revision,
            section=ref.section,
            table=ref.table,
        )

    def parse_with_hints(self, path: Path, context: ParseContext) -> tuple[RegisterParseResult, SourceHints]:
        """Parse ``path``; register_json defines no hints."""
        text = path.read_text(encoding="utf-8")
        log_source_access(context.relative_path, lines=(1, text.count("\n") + 1))
        try:
            doc = RegisterJsonDocument.model_validate_json(text)
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(str(x) for x in first["loc"])
            raise ValueError(f"{context.relative_path}: {loc}: {first['msg']}") from exc
        if context.device_id is not None and doc.device_id != context.device_id:
            raise ValueError(
                f"{context.relative_path}: device_id {doc.device_id!r} does not match device {context.device_id!r}"
            )
        lines = text.splitlines()
        registers: list[RegisterDefinition] = []
        cursor = 0
        for entry in doc.registers:
            line = _line_of(lines, entry.name, cursor)
            cursor = line
            fields: list[FieldDefinition] = []
            fcursor = line
            for f in entry.fields:
                fline = _line_of(lines, f.name, fcursor)
                fcursor = fline
                fields.append(
                    FieldDefinition(
                        name=f.name,
                        bit_offset=f.bit_offset,
                        bit_width=f.bit_width,
                        access=f.access,
                        modified_write_values=f.modified_write_values,
                        read_action=f.read_action,
                        enumerated_values=f.enumerated_values,
                        description=f.description,
                        provenance=self._prov(context, fline, f.datasheet) if f.datasheet else None,
                    )
                )
            registers.append(
                RegisterDefinition(
                    name=entry.name,
                    package_id=context.package_id,
                    device_id=doc.device_id,
                    block=entry.block,
                    address=RegisterAddress(kind=entry.address_kind, value=entry.address, base_block=entry.base_block),
                    data_width_bits=entry.data_width_bits,
                    access=entry.access,
                    fields=fields,
                    reset_value=entry.reset_value,
                    reset_mask=entry.reset_mask,
                    description=entry.description,
                    provenance=self._prov(context, line, entry.datasheet),
                )
            )
        return RegisterParseResult(registers=registers), SourceHints()
