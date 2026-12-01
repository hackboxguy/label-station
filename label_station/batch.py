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


def parse_rows(template: LabelTemplate, text: str) -> dict[str, Any]:
    """Parse CSV (with or without a header row) or a plain list, one label per line.

    * header row: columns are matched to fields by name or label ("Serial number", "serial", "mac")
    * no header, one column: values go into the template's main field
    * no header, several columns: values go into the fields in form order
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return {"rows": [], "columns": [], "header": False}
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

    aliases = _field_aliases(template)
    first = records[0]
    matched = [aliases.get(_norm(c)) for c in first]
    header = sum(m is not None for m in matched) >= max(1, (len(first) + 1) // 2)
    if header:
        columns = matched
        body = records[1:]
    elif len(first) == 1:
        columns = [primary_field(template)]
        body = records
    else:
        columns = [f.name for f in template.fields][: len(first)]
        body = records

    rows = []
    for rec in body[:MAX_ROWS]:
        data = {col: val for col, val in zip(columns, rec) if col}
        try:
            template.clean(data)
            error = None
        except ValueError as exc:
            error = str(exc)
        rows.append({"data": data, "error": error})
    return {"rows": rows, "columns": columns, "header": header}

