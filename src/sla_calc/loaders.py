"""Read ticket and event exports into the engine's data types.

Three generic export shapes are supported:

* ``flat``   - a tickets file plus an events file with one row per event
               (``ticket_id, at, type, value, author, role, public, auto``).
* ``nested`` - one JSON document whose tickets each carry an ``events`` list.
* ``audit``  - a tickets file plus a field-change audit log
               (``ticket, changed_at, field, old_value, new_value, actor, actor_type, visibility``).

Column names are matched by alias (case and punctuation ignored); a mapping TOML can
name the source column for any field and translate status, priority, role and
event-type values.
"""

from __future__ import annotations

import csv
import io
import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .models import (
    AGENT,
    ASSIGN,
    CUSTOMER,
    NOTE,
    PRIORITY,
    REPLY,
    STATUS,
    SYSTEM,
    Dataset,
    Event,
    Ticket,
    to_minute,
)

TICKET_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "ticket_id", "ticket", "ticket_number", "number", "key", "case_id", "case", "ref"),
    "created": ("created", "created_at", "opened", "opened_at", "date_created", "created_time", "submitted", "submitted_at"),
    "priority": ("priority", "severity", "urgency", "prio", "sla_priority"),
    "tier": ("tier", "customer_tier", "support_tier", "sla_tier", "plan", "segment", "customer_plan"),
    "assignee": ("assignee", "assigned_to", "owner", "agent", "assignee_name"),
    "team": ("team", "group", "queue", "assignment_group", "team_name"),
    "subject": ("subject", "title", "summary", "short_description"),
}
EVENT_ALIASES: dict[str, tuple[str, ...]] = {
    "ticket_id": ("ticket_id", "ticket", "ticket_number", "case_id", "case", "key", "parent_id", "id"),
    "at": ("at", "timestamp", "time", "event_time", "created_at", "changed_at", "date", "when"),
    "kind": ("type", "kind", "event", "event_type", "action"),
    "value": ("value", "new_value", "to", "new", "body_value"),
    "author": ("author", "actor", "user", "by", "author_name", "changed_by"),
    "role": ("role", "author_role", "actor_type", "user_type", "author_type"),
    "public": ("public", "visibility", "is_public", "channel_visibility"),
    "auto": ("auto", "automated", "is_auto", "auto_reply", "is_automated"),
    "field": ("field", "attribute", "property", "changed_field"),
}
REQUIRED_TICKET = ("id", "created", "priority")
REQUIRED_EVENT = ("ticket_id", "at", "kind")

KIND_WORDS = {
    STATUS: ("status", "status_change", "state", "state_change", "status_changed"),
    REPLY: ("reply", "public_reply", "comment", "public_comment", "message", "response", "email"),
    NOTE: ("note", "internal_note", "private_note", "internal_comment", "work_note"),
    PRIORITY: ("priority", "priority_change", "priority_changed", "severity", "urgency"),
    ASSIGN: ("assign", "assignment", "reassign", "reassignment", "assignee", "owner", "assigned_to"),
}
ROLE_WORDS = {
    AGENT: ("agent", "staff", "support", "technician", "tech", "analyst", "engineer"),
    CUSTOMER: ("customer", "end_user", "enduser", "requester", "requestor", "contact", "client", "user"),
    SYSTEM: ("system", "automation", "bot", "trigger", "workflow", "macro"),
}
TRUE_WORDS = {"1", "true", "yes", "y", "t", "public", "external", "customer_visible"}
FALSE_WORDS = {"0", "false", "no", "n", "f", "internal", "private", "hidden", ""}


class LoadError(ValueError):
    pass


def canon(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


@dataclass
class Mapping:
    timezone: str = "UTC"
    datetime_format: str = ""
    tickets: dict[str, str] = field(default_factory=dict)
    events: dict[str, str] = field(default_factory=dict)
    status_values: dict[str, str] = field(default_factory=dict)
    priority_values: dict[str, str] = field(default_factory=dict)
    role_values: dict[str, str] = field(default_factory=dict)
    kind_values: dict[str, str] = field(default_factory=dict)
    tier_values: dict[str, str] = field(default_factory=dict)
    shape: str = "auto"


def load_mapping(path: str | Path | None) -> Mapping:
    if path is None:
        return Mapping()
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    inp = raw.get("input", {})
    shape = str(inp.get("shape", "auto"))
    if shape not in ("auto", "flat", "nested", "audit"):
        raise LoadError("input.shape must be auto, flat, nested or audit")

    def lowmap(key):
        return {canon(k): str(v) for k, v in raw.get(key, {}).items()}

    m = Mapping(
        timezone=str(inp.get("timezone", "UTC")), datetime_format=str(inp.get("datetime_format", "")),
        tickets={k: str(v) for k, v in raw.get("tickets", {}).items()},
        events={k: str(v) for k, v in raw.get("events", {}).items()},
        status_values=lowmap("status_values"), priority_values=lowmap("priority_values"),
        role_values=lowmap("role_values"), kind_values=lowmap("kind_values"), tier_values=lowmap("tier_values"),
        shape=shape,
    )
    try:
        ZoneInfo(m.timezone)
    except Exception as exc:
        raise LoadError(f"input.timezone {m.timezone!r} is not a known zone") from exc
    return m


# ---------------------------------------------------------------- raw rows

def read_rows(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        text = path.read_text(encoding="utf-8-sig")
        return [dict(r) for r in csv.DictReader(io.StringIO(text))]
    if suffix in (".json", ".jsonl"):
        text = path.read_text(encoding="utf-8-sig")
        if suffix == ".jsonl":
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        doc = json.loads(text)
        if isinstance(doc, dict):
            for key in ("tickets", "events", "records", "rows", "data", "items"):
                if isinstance(doc.get(key), list):
                    return doc[key]
            raise LoadError(f"{path.name}: JSON object has no list under tickets/events/records/rows/data/items")
        if not isinstance(doc, list):
            raise LoadError(f"{path.name}: expected a JSON list of records")
        return doc
    if suffix == ".xlsx":
        try:
            import openpyxl  # optional extra
        except ImportError as exc:
            raise LoadError("reading .xlsx needs the optional extra: pip install 'sla-calc[xlsx]'") from exc
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        rows = list(wb.active.iter_rows(values_only=True))
        wb.close()
        if not rows:
            return []
        head = [str(h) if h is not None else "" for h in rows[0]]
        return [{h: ("" if v is None else v) for h, v in zip(head, r, strict=False)} for r in rows[1:]]
    raise LoadError(f"{path.name}: unsupported file type {suffix!r} (use .csv, .json, .jsonl or .xlsx)")


def detect_columns(headers, aliases: dict[str, tuple[str, ...]], explicit: dict[str, str]) -> dict[str, str]:
    """Map canonical field -> source header.  Explicit mapping wins, then exact alias order."""
    by_canon = {canon(h): h for h in headers}
    out: dict[str, str] = {}
    for fld, src in explicit.items():
        if src in headers:
            out[fld] = src
        elif canon(src) in by_canon:
            out[fld] = by_canon[canon(src)]
        else:
            raise LoadError(f"mapping names column {src!r} for {fld!r}, but the file has {sorted(headers)}")
    used = set(out.values())
    for fld, names in aliases.items():
        if fld in out:
            continue
        for n in names:
            h = by_canon.get(n)
            if h is not None and h not in used:
                out[fld] = h
                used.add(h)
                break
    return out


# ---------------------------------------------------------------- value parsing

class _Parser:
    def __init__(self, mapping: Mapping):
        self.m = mapping
        self.tz = ZoneInfo(mapping.timezone)

    def when(self, v) -> datetime:
        if isinstance(v, datetime):
            dt = v
        else:
            s = str(v).strip()
            if not s:
                raise ValueError("empty timestamp")
            if self.m.datetime_format:
                dt = datetime.strptime(s, self.m.datetime_format)
            else:
                if re.fullmatch(r"\d{9,11}", s):
                    return to_minute(datetime.fromtimestamp(int(s), ZoneInfo("UTC")))
                dt = datetime.fromisoformat(s.replace("Z", "+00:00") if s.endswith("Z") else s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.tz)
        return to_minute(dt)

    def status(self, v) -> str:
        c = canon(v)
        return self.m.status_values.get(c, c)

    def priority(self, v) -> str:
        s = str(v).strip()
        return self.m.priority_values.get(canon(s), s)

    def tier(self, v) -> str:
        c = canon(v) or "standard"
        return self.m.tier_values.get(c, c)

    def role(self, v) -> str:
        c = canon(v)
        if c in self.m.role_values:
            return self.m.role_values[c]
        for role, words in ROLE_WORDS.items():
            if c in words:
                return role
        return c

    def kind(self, v) -> str:
        c = canon(v)
        if c in self.m.kind_values:
            return self.m.kind_values[c]
        for kind, words in KIND_WORDS.items():
            if c in words:
                return kind
        return c

    @staticmethod
    def flag(v, default: bool) -> bool:
        if isinstance(v, bool):
            return v
        if v is None:
            return default
        c = canon(v)
        if c in TRUE_WORDS:
            return True
        if c in FALSE_WORDS:
            return False if c else default
        return default


def _tickets(rows: list[dict], p: _Parser, mapping: Mapping, warnings: list[str], label: str) -> list[Ticket]:
    if not rows:
        return []
    cols = detect_columns(list(rows[0].keys()), TICKET_ALIASES, mapping.tickets)
    missing = [f for f in REQUIRED_TICKET if f not in cols]
    if missing:
        raise LoadError(f"{label}: cannot find ticket column(s) {missing}; add them under [tickets] in a mapping TOML")
    seen: set[str] = set()
    out = []
    for i, r in enumerate(rows, start=2):
        def g(f, default="", r=r):
            v = r.get(cols[f]) if f in cols else None
            return default if v is None or v == "" else v
        tid = str(g("id")).strip()
        if not tid:
            warnings.append(f"{label} row {i}: empty id, skipped")
            continue
        if tid in seen:
            warnings.append(f"{label} row {i}: duplicate id {tid}, kept the first")
            continue
        try:
            created = p.when(g("created"))
        except ValueError as exc:
            warnings.append(f"{label} row {i}: bad created time ({exc}), skipped")
            continue
        seen.add(tid)
        out.append(Ticket(
            id=tid, created=created, priority=p.priority(g("priority")), tier=p.tier(g("tier", "standard")),
            assignee=str(g("assignee")).strip(), team=str(g("team", "default")).strip() or "default",
            subject=str(g("subject")).strip(),
        ))
    return out


def _flat_events(rows: list[dict], p: _Parser, mapping: Mapping, warnings: list[str], label: str,
                 fixed_ticket: str | None = None, start_seq: int = 0) -> list[Event]:
    if not rows:
        return []
    cols = detect_columns(list(rows[0].keys()), EVENT_ALIASES, mapping.events)
    need = [f for f in REQUIRED_EVENT if f not in cols and not (f == "ticket_id" and fixed_ticket)]
    if need:
        raise LoadError(f"{label}: cannot find event column(s) {need}; add them under [events] in a mapping TOML")
    if "role" not in cols:
        warnings.append(f"{label}: no author role column; every public reply is treated as an agent reply")
    reply_role = "" if "role" in cols else AGENT
    out = []
    for i, r in enumerate(rows, start=2):
        def g(f, default="", r=r):
            v = r.get(cols[f]) if f in cols else None
            return default if v is None or v == "" else v
        tid = fixed_ticket or str(g("ticket_id")).strip()
        try:
            at = p.when(g("at"))
        except ValueError as exc:
            warnings.append(f"{label} row {i}: bad time ({exc}), skipped")
            continue
        kind = p.kind(g("kind"))
        if kind not in (STATUS, REPLY, NOTE, PRIORITY, ASSIGN):
            warnings.append(f"{label} row {i}: unknown event type {g('kind')!r}, skipped")
            continue
        public = p.flag(g("public", None), default=(kind == REPLY))
        if kind == NOTE:
            public = False
        if kind == REPLY and not public:
            kind = NOTE
        value = g("value")
        if kind == STATUS:
            value = p.status(value)
        elif kind == PRIORITY:
            value = p.priority(value)
        role = p.role(g("role", AGENT if kind != REPLY else reply_role))
        auto = p.flag(g("auto", None), default=False) or role == SYSTEM
        out.append(Event(tid, at, kind, str(value).strip(), str(g("author")).strip(), role, public, auto,
                         seq=start_seq + len(out)))
    return out


def _audit_events(rows: list[dict], p: _Parser, mapping: Mapping, warnings: list[str], label: str) -> list[Event]:
    """Field-change audit log: one row per changed field; comments carry a visibility flag."""
    if not rows:
        return []
    cols = detect_columns(list(rows[0].keys()), EVENT_ALIASES, mapping.events)
    need = [f for f in ("ticket_id", "at", "field") if f not in cols]
    if need:
        raise LoadError(f"{label}: audit log needs columns {need}")
    out = []
    for i, r in enumerate(rows, start=2):
        def g(f, default="", r=r):
            v = r.get(cols[f]) if f in cols else None
            return default if v is None or v == "" else v
        try:
            at = p.when(g("at"))
        except ValueError as exc:
            warnings.append(f"{label} row {i}: bad time ({exc}), skipped")
            continue
        kind = p.kind(g("field"))
        if kind == NOTE:
            kind, public = REPLY, False
        elif kind == REPLY:
            public = p.flag(g("public", None), default=True)
        else:
            public = True
        if kind not in (STATUS, REPLY, PRIORITY, ASSIGN):
            continue  # audit logs carry many fields the engine does not need
        value = g("value")
        if kind == STATUS:
            value = p.status(value)
        elif kind == PRIORITY:
            value = p.priority(value)
        if kind == REPLY and not public:
            kind = NOTE
        role = p.role(g("role", "agent"))
        auto = p.flag(g("auto", None), default=False) or role == SYSTEM
        out.append(Event(str(g("ticket_id")).strip(), at, kind, str(value).strip(), str(g("author")).strip(),
                         role, public, auto, seq=len(out)))
    return out


def detect_shape(tickets_path: Path, events_path: Path | None) -> str:
    if events_path is None:
        if tickets_path.suffix.lower() == ".json":
            rows = read_rows(tickets_path)
            if rows and isinstance(rows[0], dict) and any(canon(k) in ("events", "history", "activity") for k in rows[0]):
                return "nested"
        return "flat"
    rows = read_rows(events_path)
    if rows:
        heads = {canon(h) for h in rows[0]}
        if heads & set(EVENT_ALIASES["field"]) and not heads & set(EVENT_ALIASES["kind"]):
            return "audit"
    return "flat"


def load_dataset(tickets_path: str | Path, events_path: str | Path | None = None,
                 mapping: Mapping | None = None) -> Dataset:
    mapping = mapping or Mapping()
    tp = Path(tickets_path)
    ep = Path(events_path) if events_path else None
    shape = mapping.shape if mapping.shape != "auto" else detect_shape(tp, ep)
    p = _Parser(mapping)
    warnings: list[str] = []
    events: list[Event] = []
    if shape == "nested":
        rows = read_rows(tp)
        tickets = _tickets(rows, p, mapping, warnings, tp.name)
        known = {t.id for t in tickets}
        id_col = detect_columns(list(rows[0].keys()), TICKET_ALIASES, mapping.tickets)["id"] if rows else "id"
        for r in rows:
            tid = str(r.get(id_col, "")).strip()
            if tid not in known:
                continue
            sub = next((v for k, v in r.items() if canon(k) in ("events", "history", "activity")), []) or []
            events += _flat_events(sub, p, mapping, warnings, f"{tp.name}[{tid}]", fixed_ticket=tid, start_seq=len(events))
    else:
        tickets = _tickets(read_rows(tp), p, mapping, warnings, tp.name)
        if ep is not None:
            rows = read_rows(ep)
            events = (_audit_events if shape == "audit" else _flat_events)(rows, p, mapping, warnings, ep.name)
    by_ticket: dict[str, list[Event]] = {}
    known = {t.id for t in tickets}
    orphans = 0
    for e in events:
        if e.ticket_id not in known:
            orphans += 1
            continue
        by_ticket.setdefault(e.ticket_id, []).append(e)
    if orphans:
        warnings.append(f"{orphans} event(s) refer to unknown tickets and were ignored")
    return Dataset(tickets=tickets, events=by_ticket, shape=shape, warnings=warnings)
