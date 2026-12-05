"""Interval SLA engine.

For each ticket and metric the engine finds a counting window, removes the time the
clock is stopped (ticket closed, and paused statuses where the policy says so), and
sums the calendar's open intervals over what is left.  Every piece of the window is
kept as a trace segment so a result can be explained line by line.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .calendar import Calendar
from .models import CUSTOMER, NOTE, PRIORITY, REPLY, STATUS, Dataset, Event, Ticket, iso, to_minute
from .policy import METRICS, Policy

SEVERITY = ("breached", "at_risk", "paused", "running", "met", "n/a")
INITIAL_STATUS = "new"


@dataclass
class Segment:
    start: datetime
    end: datetime
    kind: str  # counted | outside_hours | paused | closed | before_window
    minutes: int  # business minutes in this piece (counted or skipped)

    def as_dict(self) -> dict:
        return {"start": iso(self.start), "end": iso(self.end), "kind": self.kind, "minutes": self.minutes}


@dataclass
class MetricResult:
    metric: str
    status: str
    target: int | None
    elapsed: int
    due_at: datetime | None
    window_start: datetime | None
    stop: datetime | None
    priority: str
    calendar: str
    cycles: int = 0
    note: str = ""
    trace: list[Segment] = field(default_factory=list)

    @property
    def percent(self) -> float | None:
        return None if not self.target else round(100.0 * self.elapsed / self.target, 1)

    @property
    def remaining(self) -> int | None:
        return None if self.target is None else self.target - self.elapsed

    def as_dict(self, with_trace: bool = False) -> dict:
        d = {
            "metric": self.metric, "status": self.status, "target_min": self.target, "elapsed_min": self.elapsed,
            "percent": self.percent, "due_at": iso(self.due_at), "window_start": iso(self.window_start),
            "stop": iso(self.stop), "priority": self.priority, "calendar": self.calendar,
            "cycles": self.cycles, "note": self.note,
        }
        if with_trace:
            d["trace"] = [s.as_dict() for s in self.trace]
        return d


@dataclass
class TicketResult:
    ticket: Ticket
    now: datetime
    metrics: dict[str, MetricResult]
    overall: str
    status: str  # raw ticket status at now
    state: str  # open | paused | closed at now
    priority: str  # priority at now
    assignee: str
    first_responder: str
    responses: int
    timeline: list[Segment]
    marks: list[tuple[datetime, str, str]]  # (time, kind, label) for the timeline view

    def as_dict(self, with_trace: bool = False) -> dict:
        t = self.ticket
        return {
            "id": t.id, "created": iso(t.created), "team": t.team, "tier": t.tier,
            "priority_initial": t.priority, "priority": self.priority, "assignee": self.assignee,
            "status": self.status, "state": self.state, "overall": self.overall,
            "first_responder": self.first_responder,
            "metrics": {k: v.as_dict(with_trace) for k, v in self.metrics.items()},
        }


def worst(statuses) -> str:
    seen = set(statuses)
    for s in SEVERITY:
        if s in seen:
            return s
    return "n/a"


class Engine:
    def __init__(self, policy: Policy, calendars: dict[str, Calendar]):
        missing = policy.check_calendars(calendars)
        if missing:
            raise ValueError(f"policy names calendars that are not defined: {missing}")
        self.policy = policy
        self.calendars = calendars

    # ------------------------------------------------------------------ public
    def evaluate(self, data: Dataset, now: datetime) -> list[TicketResult]:
        now = to_minute(now)
        return [self.evaluate_ticket(t, data.events_for(t.id), now) for t in data.tickets if t.created <= now]

    def evaluate_ticket(self, ticket: Ticket, events: list[Event], now: datetime) -> TicketResult:
        pol = self.policy
        created = ticket.created
        evs = sorted((e for e in events if e.at <= now), key=lambda e: (max(e.at, created), e.seq))

        # Sequential replay: status classes, reopens, priorities, replies.
        status, cls = INITIAL_STATUS, "open"
        class_changes: list[tuple[datetime, str]] = [(created, "open")]
        reopens: list[datetime] = []
        closes: list[datetime] = []
        prio = ticket.priority
        prio_changes: list[tuple[datetime, str]] = [(created, prio)]
        assignee = ticket.assignee
        agent_replies: list[tuple[datetime, str]] = []
        cycles: list[tuple[datetime, datetime | None]] = []
        awaiting: datetime | None = None
        marks: list[tuple[datetime, str, str]] = []
        for e in evs:
            at = max(e.at, created)
            if e.kind == STATUS:
                new_cls = pol.status_class(e.value)
                if cls == "closed" and new_cls != "closed":
                    reopens.append(at)
                    marks.append((at, "reopen", f"reopened ({e.value})"))
                if new_cls == "closed" and cls != "closed":
                    closes.append(at)
                status, cls = e.value, new_cls
                class_changes.append((at, cls))
            elif e.kind == PRIORITY:
                if e.value and e.value != prio:
                    marks.append((at, "priority", f"{prio} to {e.value}"))
                    prio = e.value
                    prio_changes.append((at, prio))
            elif e.kind == "assign":
                assignee = e.value
            elif e.kind == REPLY and e.public:
                if self._qualifies(e):
                    if agent_replies and awaiting is not None:
                        cycles.append((awaiting, at))
                        awaiting = None
                    agent_replies.append((at, e.author))
                    marks.append((at, "reply", f"agent reply ({e.author or 'agent'})"))
                elif e.role == CUSTOMER:
                    if agent_replies and awaiting is None:
                        awaiting = at
                    marks.append((at, "customer", "customer reply"))
            elif e.kind == NOTE or (e.kind == REPLY and not e.public):
                marks.append((at, "note", "internal note (does not count)"))
        if awaiting is not None:
            cycles.append((awaiting, None))

        class_ivs = _class_intervals(class_changes, now)
        ctx = _Ctx(ticket, now, class_ivs, cls, prio_changes, reopens)

        metrics: dict[str, MetricResult] = {}
        fr_stop = agent_replies[0][0] if agent_replies else None
        metrics["first_response"] = self._metric(ctx, "first_response", created, fr_stop)
        metrics["next_response"] = self._next_response(ctx, cycles)
        res_base = reopens[-1] if (pol.reopen == "restart" and reopens) else created
        res_stop = closes[-1] if cls == "closed" else None
        metrics["resolution"] = self._metric(ctx, "resolution", res_base, res_stop)

        cal = self.calendars[pol.calendar_name(ticket.team, prio)]
        timeline, _, _ = _walk(created, now, class_ivs, {"paused", "closed"}, cal, created)
        return TicketResult(
            ticket=ticket, now=now, metrics=metrics,
            overall=worst(m.status for m in metrics.values()),
            status=status, state=cls, priority=prio, assignee=assignee,
            first_responder=agent_replies[0][1] if agent_replies else "",
            responses=len(agent_replies), timeline=timeline, marks=marks,
        )

    # ------------------------------------------------------------------ helpers
    def _qualifies(self, e: Event) -> bool:
        return e.role in self.policy.response_roles and (self.policy.count_auto_replies or not e.auto)

    def _metric(self, ctx: _Ctx, metric: str, base: datetime, stop: datetime | None) -> MetricResult:
        pol = self.policy
        end = stop or ctx.now
        prio = _priority_at(ctx.prio_changes, end)
        start = base
        if pol.retarget == "from_change":
            last = max(at for at, _ in ctx.prio_changes if at <= end)
            start = max(base, last)
        cal_name = pol.calendar_name(ctx.ticket.team, prio)
        cal = self.calendars[cal_name]
        target = pol.target_for(metric, prio, ctx.ticket.tier)
        excluded = {"closed"} | ({"paused"} if metric in pol.pause_applies_to else set())
        trace, elapsed, counted = _walk(start, end, ctx.class_ivs, excluded, cal, ctx.ticket.created)

        due = None
        if target is not None:
            cum = 0
            for s, e in counted:
                span = int((e - s).total_seconds()) // 60
                if cum + span >= target:
                    due = s + timedelta(minutes=target - cum)
                    break
                cum += span
        note = ""
        if target is None:
            status = "n/a"
            note = "no target configured"
        elif stop is not None:
            status = "met" if elapsed <= target else "breached"
        elif ctx.state == "closed":
            status = "met" if elapsed <= target else "breached"
            note = "ticket closed before this clock stopped"
        elif elapsed > target:
            status = "breached"
        elif ctx.state == "paused" and "paused" in excluded:
            status = "paused"
        else:
            if due is None:
                due = cal.add_business_minutes(ctx.now, target - elapsed)
            status = "at_risk" if elapsed >= pol.at_risk * target else "running"
        return MetricResult(metric, status, target, elapsed, due, start, stop, prio, cal_name, note=note, trace=trace)

    def _next_response(self, ctx: _Ctx, cycles) -> MetricResult:
        results = [self._metric(ctx, "next_response", s, e) for s, e in cycles]
        if not results:
            prio = _priority_at(ctx.prio_changes, ctx.now)
            return MetricResult("next_response", "n/a", self.policy.target_for("next_response", prio, ctx.ticket.tier),
                                0, None, None, None, prio, self.policy.calendar_name(ctx.ticket.team, prio),
                                note="no customer follow-up awaiting a reply")
        worst_r = max(results, key=lambda r: (r.elapsed / r.target) if r.target else -1.0)
        open_r = next((r for r in results if r.stop is None and r.status in ("running", "at_risk", "paused")), None)
        if any(r.status == "breached" for r in results):
            status = "breached"
        elif open_r is not None:
            status = open_r.status
        elif any(r.status == "met" for r in results):
            status = "met"
        else:
            status = "n/a"
        shown = worst_r if status in ("breached", "met", "n/a") else open_r
        out = MetricResult(**{**shown.__dict__})
        out.status = status
        out.cycles = len(results)
        out.note = f"{len(results)} follow-up cycle(s); showing the {'worst' if shown is worst_r else 'open'} one"
        return out


@dataclass
class _Ctx:
    ticket: Ticket
    now: datetime
    class_ivs: list[tuple[datetime, datetime, str]]
    state: str
    prio_changes: list[tuple[datetime, str]]
    reopens: list[datetime]


def _priority_at(changes: list[tuple[datetime, str]], t: datetime) -> str:
    cur = changes[0][1]
    for at, p in changes:
        if at <= t:
            cur = p
    return cur


def _class_intervals(changes: list[tuple[datetime, str]], now: datetime) -> list[tuple[datetime, datetime, str]]:
    """Collapse sequential class changes into [start, end) pieces; the last change at a minute wins."""
    out: list[tuple[datetime, datetime, str]] = []
    for i, (at, cls) in enumerate(changes):
        end = changes[i + 1][0] if i + 1 < len(changes) else now
        if at < end:
            if out and out[-1][2] == cls and out[-1][1] == at:
                out[-1] = (out[-1][0], end, cls)
            else:
                out.append((at, end, cls))
    return out


def _walk(start, end, class_ivs, excluded, cal: Calendar, created):
    """Trace [created, end): before_window, then counted / outside_hours / paused / closed."""
    trace: list[Segment] = []
    counted: list[tuple[datetime, datetime]] = []
    elapsed = 0
    if created < start:
        trace.append(Segment(created, min(start, end), "before_window", 0))
    for cs, ce, cls in class_ivs:
        s, e = max(cs, start), min(ce, end)
        if s >= e:
            continue
        opens = cal.open_intervals(s, e)
        if cls in excluded:
            trace.append(Segment(s, e, cls, sum(int((b - a).total_seconds()) // 60 for a, b in opens)))
            continue
        cursor = s
        for a, b in opens:
            if cursor < a:
                trace.append(Segment(cursor, a, "outside_hours", 0))
            mins = int((b - a).total_seconds()) // 60
            trace.append(Segment(a, b, "counted", mins))
            counted.append((a, b))
            elapsed += mins
            cursor = b
        if cursor < e:
            trace.append(Segment(cursor, e, "outside_hours", 0))
    return trace, elapsed, counted


def explain_lines(r: TicketResult, metric: str, cal: Calendar | None = None) -> list[str]:
    m = r.metrics[metric]
    tz = cal.tz if cal else None

    def fmt(dt):
        return iso(dt) if tz is None else f"{iso(dt)} ({dt.astimezone(tz):%a %Y-%m-%d %H:%M %Z})"

    lines = [
        f"ticket {r.ticket.id}  metric {metric}  status {m.status.upper()}",
        f"  priority {m.priority}  tier {r.ticket.tier}  team {r.ticket.team}  calendar {m.calendar}",
        f"  target {m.target} business min  elapsed {m.elapsed}  used {m.percent}%",
        f"  window starts {fmt(m.window_start) if m.window_start else '-'}  stops {fmt(m.stop) if m.stop else '(running at now)'}",
        f"  due {fmt(m.due_at) if m.due_at else '-'}",
    ]
    if m.note:
        lines.append(f"  note: {m.note}")
    lines.append("  intervals:")
    run = 0
    for s in m.trace:
        if s.kind == "counted":
            run += s.minutes
            lines.append(f"    + {fmt(s.start)} -> {fmt(s.end)}  counted {s.minutes:>5} min  (running {run})")
        elif s.kind in ("paused", "closed"):
            lines.append(f"    - {fmt(s.start)} -> {fmt(s.end)}  skipped: ticket {s.kind} ({s.minutes} business min not counted)")
        elif s.kind == "before_window":
            lines.append(f"    . {fmt(s.start)} -> {fmt(s.end)}  skipped: before the window (re-target or reopen)")
        else:
            lines.append(f"    . {fmt(s.start)} -> {fmt(s.end)}  skipped: outside business hours{_holidays_in(s, cal)}")
    return lines


def _holidays_in(seg: Segment, cal: Calendar | None) -> str:
    if cal is None or cal.always_open:
        return ""
    d, last = seg.start.astimezone(cal.tz).date(), seg.end.astimezone(cal.tz).date()
    names = []
    while d <= last:
        name = cal.holiday_dates(d.year).get(d)
        if name:
            names.append(f"{name} {d.isoformat()}")
        d += timedelta(days=1)
    return f" (includes holiday: {', '.join(names)})" if names else ""


__all__ = ["METRICS", "Engine", "MetricResult", "Segment", "TicketResult", "explain_lines", "worst"]
