"""CSV and JSON writers.  CSV cells are guarded against spreadsheet formula injection."""

from __future__ import annotations

import csv
import json
from pathlib import Path

FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")


def guard_cell(v):
    """Prefix a quote to text a spreadsheet would treat as a formula.  Numbers pass untouched."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int | float):
        return v
    s = str(v)
    return "'" + s if s.startswith(FORMULA_LEAD) else s


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> Path:
    fields = fields or (list(rows[0].keys()) if rows else [])
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([guard_cell(f) for f in fields])
        for r in rows:
            w.writerow([guard_cell(r.get(f)) for f in fields])
    return path


def write_json(path: Path, doc) -> Path:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path
