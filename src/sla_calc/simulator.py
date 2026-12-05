"""Brute-force ground truth: a minute-by-minute SLA simulator.

This is deliberately a separate code path from `calendar.py` and `engine.py`.  It
reads the raw TOML dictionaries itself, resolves holidays with its own date
arithmetic, decides "is this minute business time?" by converting every single UTC
minute to local wall time, and replays the ticket one minute at a time.  It shares
only the data classes (Ticket, Event) and the policy *definition* with the engine.
It is slow on purpose; it exists to check the interval engine.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .models import CUSTOMER, Event, Ticket

_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _minute(dt: datetime) -> int:
    return int((dt - _EPOCH).total_seconds()) // 60


def _from_minute(m: int) -> datetime:
    return _EPOCH + timedelta(minutes=m)


def _clock(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


class SimCalendar:
    def __init__(self, raw: dict, holiday_sets: dict):
        self.always = bool(raw.get("always_open", False))
        self.tz = ZoneInfo(raw.get("timezone", "UTC"))
        self.hours: dict[int, list[tuple[int, int]]] = {}
        for idx, key in enumerate(_DAYS):
            spans = raw.get("hours", {}).get(key, [])
            if isinstance(spans, str):
                spans = [spans]
            out = []
            for sp in spans:
                a, b = sp.split("-")
                start, stop = _clock(a), _clock(b)
                if stop <= start:
                    stop += 24 * 60
                out.append((start, stop))
            self.hours[idx] = out
        self.rules = []
        for h in raw.get("holidays", []):
            self.rules.extend(holiday_sets.get(h, []) if isinstance(h, str) else [h])
        self.closures = []
        for c in raw.get("closures", []):
            if "date" in c:
                d = c["date"] if isinstance(c["date"], date) else date.fromisoformat(str(c["date"]))
                self.closures.append((datetime(d.year, d.month, d.day), datetime(d.year, d.month, d.day) + timedelta(hours=24)))
            else:
                self.closures.append((_naive(c["start"]), _naive(c["end"])))
        self._holidays: dict[int, set[date]] = {}
        self._memo: dict[int, bool] = {}

    def _holiday_set(self, year: int) -> set[date]:
        if year not in self._holidays:
            found: set[date] = set()
            for y in (year - 1, year, year + 1):
                for r in self.rules:
                    d = _sim_holiday(r, y)
                    if d is not None and d.year == year:
                        found.add(d)
            self._holidays[year] = found
        return self._holidays[year]

    def open_at(self, m: int) -> bool:
        hit = self._memo.get(m)
        if hit is not None:
            return hit
        if self.always:
            ok = True
        else:
            local = _from_minute(m).astimezone(self.tz).replace(tzinfo=None)
            day = local.date()
            mod = local.hour * 60 + local.minute
            if day in self._holiday_set(day.year) or any(a <= local < b for a, b in self.closures):
                ok = False
            else:
                ok = any(a <= mod < min(b, 1440) for a, b in self.hours[day.weekday()])
                if not ok:
                    ok = any(b > 1440 and mod < b - 1440 for a, b in self.hours[(day.weekday() + 6) % 7])
        self._memo[m] = ok
        return ok


def _naive(v) -> datetime:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    return datetime.fromisoformat(str(v)).replace(tzinfo=None)


def _sim_holiday(rule: dict, year: int) -> date | None:
    if "date" in rule:
        d = rule["date"] if isinstance(rule["date"], date) else date.fromisoformat(str(rule["date"]))
        return d if d.year == year else None
    month = int(rule["month"])
    if "day" in rule:
        d = date(year, month, int(rule["day"]))
        how = rule.get("observed", "none")
        if how == "nearest_weekday":
            if d.isoweekday() == 6:
                d = d - timedelta(days=1)
            elif d.isoweekday() == 7:
                d = d + timedelta(days=1)
        elif how == "next_monday":
            while d.isoweekday() > 5:
                d = d + timedelta(days=1)
        elif how == "previous_friday":
            while d.isoweekday() > 5:
                d = d - timedelta(days=1)
        return d
    want = _DAYS.index(str(rule["weekday"]).lower()[:3])
    nth = int(rule.get("nth", 1))
    hits = []
    d = date(year, month, 1)
    while d.month == month:
        if d.weekday() == want:
            hits.append(d)
        d += timedelta(days=1)
    if nth == -1:
        return hits[-1]
    return hits[nth - 1] if nth <= len(hits) else None


class Simulator:
    """Replays tickets minute by minute against raw calendar + policy dicts."""

    def __init__(self, calendars_raw: dict, policy_raw: dict):
        sets = {k: v.get("rules", []) for k, v in calendars_raw.get("holiday_sets", {}).items()}
        self.cals = {k: SimCalendar(v, sets) for k, v in calendars_raw["calendars"].items()}
        p = policy_raw.get("policy", {})
        self.pause = {s.lower() for s in p.get("pause_statuses", ["pending_customer", "on_hold"])}
        self.closed = {s.lower() for s in p.get("closed_statuses", ["solved", "closed"])}
        self.pause_metrics = set(p.get("pause_applies_to", ["resolution"]))
        self.retarget = p.get("retarget", "from_change")
        self.reopen = p.get("reopen", "continue")
        self.at_risk = float(p.get("at_risk", 0.75))
        self.roles = {r.lower() for r in p.get("response_roles", ["agent"])}
        self.count_auto = bool(p.get("count_auto_replies", False))
        self.default_cal = p.get("default_calendar", "standard")
        self.team_cals = p.get("team_calendars", {})
        self.prio_cals = p.get("priority_calendars", {})
        self.targets = policy_raw.get("targets", [])

    def _target(self, metric: str, prio: str, tier: str) -> int | None:
        # Most specific row wins: exact/exact, exact/*, */exact, */*.
        for want_p, want_t in ((prio, tier), (prio, "*"), ("*", tier), ("*", "*")):
            for row in self.targets:
                if row.get("priority", "*") == want_p and str(row.get("tier", "*")).lower() == want_t:
                    v = row.get(metric)
                    if v is not None:
                        return _mins(v)
        return None

    def _cal(self, team: str, prio: str) -> str:
        return self.prio_cals.get(prio) or self.team_cals.get(team) or self.default_cal

    def _cls(self, status: str) -> str:
        s = status.strip().lower()
        return "closed" if s in self.closed else "paused" if s in self.pause else "open"

    def run_ticket(self, t: Ticket, events: list[Event], now: datetime) -> dict:
        c0, n = _minute(t.created), _minute(now)
        by_min: dict[int, list[Event]] = {}
        for e in sorted(events, key=lambda e: e.seq):
            m = max(_minute(e.at), c0)
            if m <= n:
                by_min.setdefault(m, []).append(e)
        cls, prio = "open", t.priority
        cls_at: list[str] = []
        prio_hist = [(c0, prio)]
        reopens: list[int] = []
        closes: list[int] = []
        first_reply = None
        cycles: list[list] = []
        awaiting = None
        for m in range(c0, n + 1):
            for e in by_min.get(m, ()):
                if e.kind == "status":
                    new = self._cls(e.value)
                    if cls == "closed" and new != "closed":
                        reopens.append(m)
                    if new == "closed" and cls != "closed":
                        closes.append(m)
                    cls = new
                elif e.kind == "priority" and e.value and e.value != prio:
                    prio = e.value
                    prio_hist.append((m, prio))
                elif e.kind == "reply" and e.public:
                    agent_like = e.role in self.roles and (self.count_auto or not e.auto)
                    if agent_like:
                        if first_reply is None:
                            first_reply = m
                        elif awaiting is not None:
                            cycles.append([awaiting, m])
                            awaiting = None
                    elif e.role == CUSTOMER and first_reply is not None and awaiting is None:
                        awaiting = m
            if m < n:
                cls_at.append(cls)
        if awaiting is not None:
            cycles.append([awaiting, None])
        final_cls = cls

        def clock(metric: str, base: int, stop: int | None) -> dict:
            end = n if stop is None else stop
            p = [pp for mm, pp in prio_hist if mm <= end][-1]
            start = base
            if self.retarget == "from_change":
                start = max(base, [mm for mm, _ in prio_hist if mm <= end][-1])
            cal = self.cals[self._cal(t.team, p)]
            target = self._target(metric, p, t.tier)
            skip = {"closed"} | ({"paused"} if metric in self.pause_metrics else set())
            used = 0
            due = None
            for m in range(start, end):
                if cls_at[m - c0] in skip or not cal.open_at(m):
                    continue
                used += 1
                if target is not None and used == target:
                    due = m + 1
            if target is None:
                status = "n/a"
            elif stop is not None or final_cls == "closed":
                status = "met" if used <= target else "breached"
            elif used > target:
                status = "breached"
            elif final_cls == "paused" and "paused" in skip:
                status = "paused"
            elif used >= self.at_risk * target:
                status = "at_risk"
            else:
                status = "running"
            return {"status": status, "elapsed": used, "target": target,
                    "due_at": None if due is None else _from_minute(due), "open": stop is None}

        out = {"first_response": clock("first_response", c0, first_reply)}
        cyc = [clock("next_response", a, b) for a, b in cycles]
        if not cyc:
            out["next_response"] = {"status": "n/a", "elapsed": 0, "due_at": None, "cycles": 0}
        else:
            ratio = [(c["elapsed"] / c["target"]) if c["target"] else -1.0 for c in cyc]
            w = cyc[ratio.index(max(ratio))]
            live = [c for c in cyc if c["open"] and c["status"] in ("running", "at_risk", "paused")]
            if any(c["status"] == "breached" for c in cyc):
                st, show = "breached", w
            elif live:
                st, show = live[0]["status"], live[0]
            elif any(c["status"] == "met" for c in cyc):
                st, show = "met", w
            else:
                st, show = "n/a", w
            out["next_response"] = {"status": st, "elapsed": show["elapsed"], "due_at": show["due_at"], "cycles": len(cyc)}
        base = reopens[-1] if (self.reopen == "restart" and reopens) else c0
        out["resolution"] = clock("resolution", base, closes[-1] if final_cls == "closed" else None)
        for k in ("first_response", "resolution"):
            out[k]["cycles"] = 0
        return out


def _mins(v) -> int:
    if isinstance(v, int | float):
        return round(v)
    s = str(v).strip().lower()
    if s.endswith("h"):
        return round(float(s[:-1]) * 60)
    return round(float(s.rstrip("m")))
