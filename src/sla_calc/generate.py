"""Synthetic ticket data with seeded traps, plus writers for the three export shapes.

Everything here is invented: ids, people (obviously fake names), teams, holidays.
Ground truth for generated data comes from `simulator.py`, never from the engine.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .models import ASSIGN, NOTE, PRIORITY, REPLY, STATUS, Dataset, Event, Ticket

NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")
AGENTS = ["Avery Testcase", "Robin Sample", "Jordan Placeholder", "Casey Fixture", "Morgan Mockwell", "Quinn Dummyfield"]
CUSTOMER_EMAIL = "requester@example.com"
TEAMS = (("service-desk", 0.6), ("network", 0.2), ("emea", 0.2))
TIERS = (("standard", 0.6), ("silver", 0.25), ("gold", 0.15))
PRIOS = (("P1", 0.08), ("P2", 0.22), ("P3", 0.45), ("P4", 0.25))
DEFAULT_NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
RANGE_START = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
RANGE_END = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)

TRAPS = {
    "TRAP-DST-SPRING": "night-ops shift crosses the spring-forward hour (2026-03-08)",
    "TRAP-DST-FALL": "night-ops shift crosses the fall-back hour twice (2026-11-01)",
    "TRAP-DST-EMEA": "weekend window in Berlin crosses the spring-forward hour (2026-03-29)",
    "TRAP-HOLIDAY-OBSERVED": "Founders Day falls on Sunday 2026-10-11 and is observed Monday 2026-10-12",
    "TRAP-PAUSE-WEEKEND": "pending_customer pause runs from Friday to Monday",
    "TRAP-PRIORITY-BUMP": "P3 bumped to P1 mid-ticket (moves to the 24x7 calendar)",
    "TRAP-REOPEN": "solved, reopened by the customer, solved again",
    "TRAP-INTERNAL-NOTE": "auto-reply and internal note before the real first reply",
    "TRAP-CLOSURE": "one-off afternoon closure on 2026-06-12",
    "TRAP-OVERNIGHT": "ticket opened mid-shift on an overnight calendar, answered after midnight",
    "TRAP-SAME-MINUTE": "status change and reply in the same minute",
}


def _pick(rnd: random.Random, table):
    x, acc = rnd.random(), 0.0
    for v, w in table:
        acc += w
        if x < acc:
            return v
    return table[-1][0]


def _local(tz, *args) -> datetime:
    return datetime(*args, tzinfo=tz).astimezone(UTC)


class _Builder:
    def __init__(self):
        self.tickets: list[Ticket] = []
        self.events: dict[str, list[Event]] = {}
        self._seq = 0

    def ticket(self, tid, created, priority, tier="standard", team="service-desk", assignee=AGENTS[0], subject=""):
        self.tickets.append(Ticket(tid, created, priority, tier, assignee, team, subject or f"Synthetic request {tid}"))
        self.events[tid] = []
        return tid

    def ev(self, tid, at, kind, value="", author="", role="agent", public=True, auto=False):
        self.events[tid].append(Event(tid, at.replace(second=0, microsecond=0), kind, value, author, role,
                                      public, auto, seq=self._seq))
        self._seq += 1

    def reply(self, tid, at, author=AGENTS[0]):
        self.ev(tid, at, REPLY, "", author, "agent")

    def customer(self, tid, at):
        self.ev(tid, at, REPLY, "", CUSTOMER_EMAIL, "customer")

    def status(self, tid, at, value, author=AGENTS[0]):
        self.ev(tid, at, STATUS, value, author, "agent")


def _traps(b: _Builder) -> None:
    # Night-ops shift (22:00-06:00 New York) across spring forward: Sat 2026-03-07 23:00 local.
    t = b.ticket("TRAP-DST-SPRING", _local(NY, 2026, 3, 7, 23, 0), "P3", team="network", assignee=AGENTS[1])
    b.reply(t, _local(NY, 2026, 3, 8, 4, 30), AGENTS[1])
    b.status(t, _local(NY, 2026, 3, 9, 23, 15), "solved", AGENTS[1])
    # Fall back: local 01:00-02:00 happens twice on 2026-11-01, both inside the shift.
    t = b.ticket("TRAP-DST-FALL", _local(NY, 2026, 10, 31, 23, 30), "P2", team="network", assignee=AGENTS[1])
    b.reply(t, datetime(2026, 11, 1, 6, 20, tzinfo=UTC), AGENTS[1])  # 01:20 EST, the second 01:20
    b.status(t, datetime(2026, 11, 2, 9, 0, tzinfo=UTC), "solved", AGENTS[1])
    # Berlin weekend window 01:00-05:00 across 2026-03-29 02:00 -> 03:00.
    t = b.ticket("TRAP-DST-EMEA", _local(BERLIN, 2026, 3, 28, 4, 0), "P3", team="emea", assignee=AGENTS[2])
    b.reply(t, _local(BERLIN, 2026, 3, 29, 4, 10), AGENTS[2])
    b.status(t, _local(BERLIN, 2026, 3, 30, 12, 0), "solved", AGENTS[2])
    # Founders Day (Sun 2026-10-11) observed Mon 2026-10-12; ticket Fri afternoon, answered Tue.
    t = b.ticket("TRAP-HOLIDAY-OBSERVED", _local(NY, 2026, 10, 9, 16, 0), "P3", tier="gold", assignee=AGENTS[0])
    b.reply(t, _local(NY, 2026, 10, 13, 9, 30))
    b.status(t, _local(NY, 2026, 10, 14, 11, 0), "solved")
    # Pause across a weekend.
    t = b.ticket("TRAP-PAUSE-WEEKEND", _local(NY, 2026, 5, 14, 10, 0), "P3", assignee=AGENTS[3])
    b.reply(t, _local(NY, 2026, 5, 14, 11, 0), AGENTS[3])
    b.status(t, _local(NY, 2026, 5, 15, 15, 0), "pending_customer", AGENTS[3])
    b.customer(t, _local(NY, 2026, 5, 18, 10, 0))
    b.status(t, _local(NY, 2026, 5, 18, 10, 0), "open", AGENTS[3])
    b.reply(t, _local(NY, 2026, 5, 18, 11, 30), AGENTS[3])
    b.status(t, _local(NY, 2026, 5, 19, 14, 0), "solved", AGENTS[3])
    # Priority bump P3 -> P1 before the first reply.
    t = b.ticket("TRAP-PRIORITY-BUMP", _local(NY, 2026, 4, 6, 9, 0), "P3", assignee=AGENTS[4])
    b.ev(t, _local(NY, 2026, 4, 6, 13, 30), PRIORITY, "P1", AGENTS[4])
    b.reply(t, _local(NY, 2026, 4, 6, 14, 20), AGENTS[4])
    b.status(t, _local(NY, 2026, 4, 6, 19, 0), "solved", AGENTS[4])
    # Reopen.
    t = b.ticket("TRAP-REOPEN", _local(NY, 2026, 8, 3, 9, 0), "P2", assignee=AGENTS[5])
    b.reply(t, _local(NY, 2026, 8, 3, 9, 40), AGENTS[5])
    b.status(t, _local(NY, 2026, 8, 3, 15, 0), "solved", AGENTS[5])
    b.customer(t, _local(NY, 2026, 8, 5, 10, 0))
    b.status(t, _local(NY, 2026, 8, 5, 10, 0), "open", AGENTS[5])
    b.reply(t, _local(NY, 2026, 8, 5, 13, 0), AGENTS[5])
    b.status(t, _local(NY, 2026, 8, 6, 16, 30), "solved", AGENTS[5])
    # Auto-reply and internal note must not count as the first response.
    t = b.ticket("TRAP-INTERNAL-NOTE", _local(NY, 2026, 2, 10, 9, 0), "P2", tier="gold", assignee=AGENTS[0])
    b.ev(t, _local(NY, 2026, 2, 10, 9, 1), REPLY, "", "autoresponder", "agent", True, True)
    b.ev(t, _local(NY, 2026, 2, 10, 9, 5), NOTE, "", AGENTS[0], "agent", False)
    b.reply(t, _local(NY, 2026, 2, 10, 10, 15))
    b.status(t, _local(NY, 2026, 2, 10, 16, 0), "solved")
    # One-off closure 13:00-17:00 on 2026-06-12.
    t = b.ticket("TRAP-CLOSURE", _local(NY, 2026, 6, 12, 11, 30), "P2", assignee=AGENTS[2])
    b.reply(t, _local(NY, 2026, 6, 15, 8, 45), AGENTS[2])
    b.status(t, _local(NY, 2026, 6, 15, 12, 0), "solved", AGENTS[2])
    # Overnight calendar, opened mid-shift.
    t = b.ticket("TRAP-OVERNIGHT", _local(NY, 2026, 9, 15, 23, 10), "P2", team="network", assignee=AGENTS[1])
    b.reply(t, _local(NY, 2026, 9, 16, 1, 5), AGENTS[1])
    b.status(t, _local(NY, 2026, 9, 16, 5, 50), "solved", AGENTS[1])
    # Same-minute ordering: pending then reply then open, all at 10:00.
    t = b.ticket("TRAP-SAME-MINUTE", _local(NY, 2026, 7, 14, 9, 0), "P3", assignee=AGENTS[3])
    b.reply(t, _local(NY, 2026, 7, 14, 9, 20), AGENTS[3])
    b.status(t, _local(NY, 2026, 7, 14, 10, 0), "pending_customer", AGENTS[3])
    b.customer(t, _local(NY, 2026, 7, 14, 10, 0))
    b.status(t, _local(NY, 2026, 7, 14, 10, 0), "open", AGENTS[3])
    b.status(t, _local(NY, 2026, 7, 15, 10, 0), "solved", AGENTS[3])


def _random_ticket(b: _Builder, rnd: random.Random, idx: int, now: datetime) -> None:
    span = int((RANGE_END - RANGE_START).total_seconds() // 60)
    created = RANGE_START + timedelta(minutes=rnd.randrange(span))
    if idx % 7 == 0:  # some tickets close to "now" so the forecast has work
        created = now - timedelta(minutes=rnd.randrange(30, 60 * 24 * 3))
    prio = _pick(rnd, PRIOS)
    team = _pick(rnd, TEAMS)
    agent = rnd.choice(AGENTS)
    t = b.ticket(f"T-{idx:04d}", created, prio, _pick(rnd, TIERS), team, agent)
    clock = created

    def later(lo, hi):
        nonlocal clock
        clock = clock + timedelta(minutes=rnd.randint(lo, hi))
        return clock

    if rnd.random() < 0.35:
        auto_role = rnd.choice(["agent", "system"])
        b.ev(t, created + timedelta(minutes=1), REPLY, "", "autoresponder", auto_role, True, True)
    if rnd.random() < 0.3:
        b.ev(t, created + timedelta(minutes=rnd.randint(2, 90)), NOTE, "", agent, "agent", False)
    if rnd.random() < 0.15:
        others = [p for p, _ in PRIOS if p != prio]
        b.ev(t, created + timedelta(minutes=rnd.randint(10, 900)), PRIORITY, rnd.choice(others), agent)
    if rnd.random() < 0.1:
        b.ev(t, created + timedelta(minutes=rnd.randint(5, 600)), ASSIGN, rnd.choice(AGENTS), agent)
    delay = rnd.choice([(3, 60), (3, 60), (20, 240), (20, 240), (120, 900), (600, 3000)])
    b.reply(t, later(*delay), agent)
    for _ in range(rnd.choice([0, 0, 1, 1, 2])):
        if rnd.random() < 0.5:
            b.status(t, later(1, 30), rnd.choice(["pending_customer", "pending_customer", "on_hold"]), agent)
            at = later(30, 4000)
            b.customer(t, at)
            b.status(t, at, "open", agent)
        else:
            b.customer(t, later(10, 3000))
        b.reply(t, later(5, 1800), agent)
    if rnd.random() < 0.9:
        b.status(t, later(20, 2400), "solved", agent)
        if rnd.random() < 0.12:
            at = later(30, 4000)
            b.customer(t, at)
            b.status(t, at, "open", agent)
            b.reply(t, later(10, 900), agent)
            if rnd.random() < 0.8:
                b.status(t, later(30, 3000), "solved", agent)


def generate(seed: int = 1, n_tickets: int = 150, now: datetime = DEFAULT_NOW, traps: bool = True) -> Dataset:
    rnd = random.Random(seed)
    b = _Builder()
    if traps:
        _traps(b)
    for i in range(1, n_tickets + 1):
        _random_ticket(b, rnd, i, now)
    return Dataset(tickets=b.tickets, events=b.events, shape="generated")


# ---------------------------------------------------------------- writers

def _ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ticket_rows(data: Dataset):
    return [{"id": t.id, "created": _ts(t.created), "priority": t.priority, "tier": t.tier,
             "assignee": t.assignee, "team": t.team, "subject": t.subject} for t in data.tickets]


def _event_rows(data: Dataset):
    rows = []
    for t in data.tickets:
        for e in sorted(data.events_for(t.id), key=lambda e: e.seq):
            rows.append({"ticket_id": e.ticket_id, "at": _ts(e.at), "type": e.kind, "value": e.value,
                         "author": e.author, "role": e.role, "public": str(e.public).lower(),
                         "auto": str(e.auto).lower()})
    return rows


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def write_dataset(data: Dataset, out_dir: Path, shape: str = "flat") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    trows, erows = _ticket_rows(data), _event_rows(data)
    tfields = ["id", "created", "priority", "tier", "assignee", "team", "subject"]
    if shape == "nested":
        by: dict[str, list] = {}
        for r in erows:
            tid = r.pop("ticket_id")
            by.setdefault(tid, []).append(r)
        doc = {"tickets": [{**t, "events": by.get(t["id"], [])} for t in trows]}
        p = out_dir / "export.json"
        p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        return [p]
    tp = out_dir / "tickets.csv"
    _write_csv(tp, trows, tfields)
    if shape == "audit":
        field_of = {STATUS: "status", PRIORITY: "priority", ASSIGN: "assignee", REPLY: "comment", NOTE: "comment"}
        arows = []
        for r in erows:
            kind = r["type"]
            arows.append({
                "ticket": r["ticket_id"], "changed_at": r["at"], "field": field_of[kind],
                "old_value": "", "new_value": r["value"] if kind not in (REPLY, NOTE) else "(comment body)",
                "actor": r["author"], "actor_type": "automation" if r["auto"] == "true" else
                ("end_user" if r["role"] == "customer" else "agent"),
                "visibility": "public" if r["public"] == "true" else "internal",
            })
        ep = out_dir / "audit.csv"
        _write_csv(ep, arows, ["ticket", "changed_at", "field", "old_value", "new_value", "actor", "actor_type", "visibility"])
        return [tp, ep]
    ep = out_dir / "events.csv"
    _write_csv(ep, erows, ["ticket_id", "at", "type", "value", "author", "role", "public", "auto"])
    return [tp, ep]
