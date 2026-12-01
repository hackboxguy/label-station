"""Batch input: turn pasted CSV / lists into rows of template data."""
from __future__ import annotations

import csv
import io
import re
from typing import Any

from .templates import LabelTemplate

MAX_ROWS = 500


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _field_aliases(template: LabelTemplate) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for f in template.fields:
        aliases[_norm(f.name)] = f.name
        aliases[_norm(f.label)] = f.name
        # first word of the label, e.g. "Serial / asset number" -> "serial"
        first = _norm(re.split(r"[\s/(]", f.label.strip())[0])
        aliases.setdefault(first, f.name)
    # common synonyms
    for syn, target in {"host": "hostname", "name": "hostname", "sn": "serial", "serialnumber": "serial", "ipaddress": "ip", "macaddress": "mac"}.items():
        if target in {f.name for f in template.fields}:
            aliases.setdefault(syn, target)
    return aliases


def primary_field(template: LabelTemplate) -> str:
    for f in template.fields:
        if f.required:
            return f.name
    for f in template.fields:
        if f.type in ("text", "textarea", "mac"):
            return f.name
    return template.fields[0].name


def _known_names() -> set[str]:
    """Normalised field names/labels of every template: recognises a header row even when its
    columns belong to another label type (e.g. hostname,mac,ip loaded into Serial/barcode)."""
    from .templates import all_templates

    names: set[str] = set()
    for t in all_templates():
        names.update(_field_aliases(t))
    return names


def _is_header(first: list[str], aliases: dict[str, str], body_rows: int) -> bool:
    half = max(1, (len(first) + 1) // 2)
    if sum(_norm(c) in aliases for c in first) >= half:
        return True
    return body_rows > 0 and sum(_norm(c) in _known_names() for c in first) >= half


def parse_rows(template: LabelTemplate, text: str, mapping: dict[str, str | None] | None = None) -> dict[str, Any]:
    """Parse CSV (with or without a header row) or a plain list, one label per line.

    * header row: columns are matched to fields by name or label ("Serial number", "serial", "mac");
      ``mapping`` ({field: column header or None}) overrides the automatic matching
    * no header, one column: values go into the template's main field
    * no header, several columns: values go into the fields in form order

    Returns rows, the header (if any) and the mapping in use ({field: header}).
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return {"rows": [], "header": False, "headers": [], "mapping": {}}
    if len(lines) > MAX_ROWS + 1:
        raise ValueError(f"too many rows (max {MAX_ROWS})")

    sample = "\n".join(lines[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    if not any(delimiter in ln for ln in lines):
        records = [[ln.strip()] for ln in lines]
    else:
        records = [[c.strip() for c in r] for r in csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)]

    fields = [f.name for f in template.fields]
    aliases = _field_aliases(template)
    first = records[0]
    header = _is_header(first, aliases, len(records) - 1)
    field_index: dict[str, int] = {}  # field -> column
    if header:
        body = records[1:]
        if mapping is not None:
            positions = {h: i for i, h in enumerate(first)}
            field_index = {f: positions[c] for f, c in mapping.items() if f in fields and c in positions}
        else:
            for i, c in enumerate(first):
                f = aliases.get(_norm(c))
                if f and f not in field_index:
                    field_index[f] = i
    elif len(first) == 1:
        body = records
        field_index = {primary_field(template): 0}
    else:
        body = records
        field_index = {f: i for i, f in enumerate(fields[: len(first)])}

    rows = []
    for rec in body[:MAX_ROWS]:
        data = {f: rec[i] for f, i in field_index.items() if i < len(rec)}
        try:
            template.clean(data)
            error = None
        except ValueError as exc:
            error = str(exc)
        rows.append({"data": data, "error": error})
    return {
        "rows": rows,
        "header": header,
        "headers": first if header else [],
        "mapping": {f: first[i] for f, i in field_index.items()} if header else {},
    }
