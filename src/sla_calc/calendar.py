"""Business calendars as data.

A calendar answers one question: which UTC instants are business time?  An instant
is open when its local wall-clock time (in the calendar's zone) falls inside a weekly
shift, its local date is not a holiday, and it is not inside a one-off closure.

The interval code below never steps minute by minute.  It splits the UTC range at
the zone's offset transitions; inside one offset segment local time is UTC plus a
constant, so the local open intervals can be shifted back to UTC exactly.  That is
what makes DST correct: on a fall-back night a shift covering 01:00-02:00 local is
open twice, on a spring-forward night the missing local hour is simply never seen.
"""

from __future__ import annotations

import calendar as _cal
import itertools
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OBSERVED_RULES = ("none", "nearest_weekday", "next_monday", "previous_friday")
DAY = 1440


class CalendarError(ValueError):
    pass


@dataclass(frozen=True)
class HolidayRule:
    name: str
    fixed: date | None = None  # one exact date
    month: int = 0
    day: int = 0  # fixed day of month (with month)
    weekday: int = -1  # 0=Mon, with month + nth
    nth: int = 0  # 1..5, or -1 for the last one
    observed: str = "none"

    def actual(self, year: int) -> date | None:
        if self.fixed is not None:
            return self.fixed if self.fixed.year == year else None
        if self.day:
            return date(year, self.month, self.day)
        days = [d for d in range(1, _cal.monthrange(year, self.month)[1] + 1)
                if date(year, self.month, d).weekday() == self.weekday]
        if self.nth == -1:
            return date(year, self.month, days[-1])
        if 1 <= self.nth <= len(days):
            return date(year, self.month, days[self.nth - 1])
        return None

    def observed_date(self, year: int) -> date | None:
        d = self.actual(year)
        if d is None or self.fixed is not None:
            return d
        wd = d.weekday()
        if self.observed == "nearest_weekday":
            return d - timedelta(days=1) if wd == 5 else d + timedelta(days=1) if wd == 6 else d
        if self.observed == "next_monday":
            return d + timedelta(days=7 - wd) if wd >= 5 else d
        if self.observed == "previous_friday":
            return d - timedelta(days=wd - 4) if wd >= 5 else d
        return d


@dataclass
class Calendar:
    name: str
    tz: ZoneInfo
    # weekday -> [(start_minute, end_minute)], end may exceed 1440 for shifts that cross midnight
    shifts: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    holidays: list[HolidayRule] = field(default_factory=list)
    closures: list[tuple[datetime, datetime]] = field(default_factory=list)  # naive local
    always_open: bool = False

    def __hash__(self) -> int:
        return id(self)

    # ---- holidays ---------------------------------------------------------------
    def holiday_dates(self, year: int) -> dict[date, str]:
        return _holiday_dates(self, year)

    def is_holiday(self, d: date) -> bool:
        return d in self.holiday_dates(d.year)

    # ---- local wall-clock intervals ----------------------------------------------
    def day_open(self, d: date) -> tuple[tuple[datetime, datetime], ...]:
        """Open intervals (naive local) clipped to the local date d."""
        return _day_open(self, d)

    def _local_open(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        out: list[tuple[datetime, datetime]] = []
        d = start.date()
        while d <= end.date():
            for s, e in self.day_open(d):
                s, e = max(s, start), min(e, end)
                if s < e:
                    if out and out[-1][1] == s:
                        out[-1] = (out[-1][0], e)
                    else:
                        out.append((s, e))
            d += timedelta(days=1)
        return out

    # ---- UTC intervals -------------------------------------------------------------
    def open_intervals(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """Disjoint, sorted open intervals (aware UTC) inside [start, end)."""
        if start >= end:
            return []
        if self.always_open:
            return [(start, end)]
        out: list[tuple[datetime, datetime]] = []
        for seg_s, seg_e, off in offset_segments(self.tz, start, end):
            ls = (seg_s + off).replace(tzinfo=None)
            le = (seg_e + off).replace(tzinfo=None)
            for s, e in self._local_open(ls, le):
                us, ue = (s - off).replace(tzinfo=UTC), (e - off).replace(tzinfo=UTC)
                if out and out[-1][1] == us:
                    out[-1] = (out[-1][0], ue)
                else:
                    out.append((us, ue))
        return out

    def business_minutes(self, start: datetime, end: datetime) -> int:
        return sum(int((e - s).total_seconds()) // 60 for s, e in self.open_intervals(start, end))

    def add_business_minutes(self, start: datetime, minutes: int, horizon_days: int = 1100) -> datetime | None:
        """Instant at which `minutes` of business time have elapsed after start."""
        if minutes <= 0:
            return start
        left = minutes
        cursor = start
        limit = start + timedelta(days=horizon_days)
        while cursor < limit:
            chunk_end = min(cursor + timedelta(days=21), limit)
            for s, e in self.open_intervals(cursor, chunk_end):
                span = int((e - s).total_seconds()) // 60
                if span >= left:
                    return s + timedelta(minutes=left)
                left -= span
            cursor = chunk_end
        return None

    def describe(self) -> dict:
        return {
            "name": self.name,
            "timezone": self.tz.key,
            "always_open": self.always_open,
            "hours": {DAY_KEYS[d]: [f"{_hm(s)}-{_hm(e % DAY if e != DAY else DAY)}" for s, e in v]
                      for d, v in sorted(self.shifts.items())},
            "holiday_rules": [h.name for h in self.holidays],
            "closures": len(self.closures),
        }


def _hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


@lru_cache(maxsize=4096)
def _holiday_dates(cal: Calendar, year: int) -> dict[date, str]:
    out: dict[date, str] = {}
    for rule in cal.holidays:
        for y in (year - 1, year, year + 1):  # observed dates can cross New Year
            d = rule.observed_date(y)
            if d is not None and d.year == year:
                out.setdefault(d, rule.name)
    return out


@lru_cache(maxsize=65536)
def _day_open(cal: Calendar, d: date) -> tuple[tuple[datetime, datetime], ...]:
    if cal.is_holiday(d):
        return ()
    midnight = datetime.combine(d, time())
    mins: list[tuple[int, int]] = []
    for s, e in cal.shifts.get(d.weekday(), []):
        mins.append((s, min(e, DAY)))
    for _s, e in cal.shifts.get((d.weekday() - 1) % 7, []):
        if e > DAY:  # tail of yesterday's overnight shift
            mins.append((0, e - DAY))
    mins.sort()
    merged: list[list[int]] = []
    for s, e in mins:
        if s >= e:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    ivs = [(midnight + timedelta(minutes=s), midnight + timedelta(minutes=e)) for s, e in merged]
    for cs, ce in cal.closures:
        ivs = _subtract(ivs, cs, ce)
    return tuple(ivs)


def _subtract(ivs, cs, ce):
    out = []
    for s, e in ivs:
        if ce <= s or cs >= e:
            out.append((s, e))
            continue
        if s < cs:
            out.append((s, cs))
        if ce < e:
            out.append((ce, e))
    return out


# ---- zone offset segments -------------------------------------------------------------

def _offset(tz: ZoneInfo, t: datetime) -> timedelta:
    return t.astimezone(tz).utcoffset() or timedelta(0)


@lru_cache(maxsize=512)
def _year_transitions(tz: ZoneInfo, year: int) -> tuple[datetime, ...]:
    """UTC instants (minute precision) where the zone's offset changes during `year`.

    Probes hourly and bisects to the minute.  Assumes no zone changes offset twice
    within one hour, which holds for every zone in use today.
    """
    t = datetime(year, 1, 1, tzinfo=UTC)
    stop = datetime(year + 1, 1, 1, tzinfo=UTC)
    out = []
    prev = _offset(tz, t)
    step = timedelta(hours=1)
    while t < stop:
        nxt = t + step
        off = _offset(tz, nxt)
        if off != prev:
            lo, hi = t, nxt  # offset(lo) == prev, offset(hi) != prev
            while hi - lo > timedelta(minutes=1):
                mid = lo + timedelta(minutes=((hi - lo).total_seconds() // 60) // 2)
                if _offset(tz, mid) == prev:
                    lo = mid
                else:
                    hi = mid
            out.append(hi)
            prev = off
        t = nxt
    return tuple(out)


def offset_segments(tz: ZoneInfo, start: datetime, end: datetime) -> list[tuple[datetime, datetime, timedelta]]:
    cuts = [start]
    for year in range(start.year, end.year + 1):
        cuts += [x for x in _year_transitions(tz, year) if start < x < end]
    cuts.append(end)
    return [(a, b, _offset(tz, a)) for a, b in itertools.pairwise(cuts) if a < b]


# ---- loading --------------------------------------------------------------------------

def _parse_hhmm(s: str) -> int:
    try:
        hh, mm = s.strip().split(":")
        v = int(hh) * 60 + int(mm)
    except ValueError as exc:
        raise CalendarError(f"bad time of day: {s!r} (use HH:MM)") from exc
    if not 0 <= v <= DAY or int(mm) >= 60:
        raise CalendarError(f"bad time of day: {s!r}")
    return v


def parse_shift(text: str) -> tuple[int, int]:
    try:
        a, b = text.split("-")
    except ValueError as exc:
        raise CalendarError(f"shift must look like HH:MM-HH:MM, got {text!r}") from exc
    s, e = _parse_hhmm(a), _parse_hhmm(b)
    if s == DAY:
        raise CalendarError(f"shift cannot start at 24:00: {text!r}")
    if e <= s:
        e += DAY  # crosses midnight
    return s, e


def parse_holiday(raw: dict) -> HolidayRule:
    name = str(raw.get("name", "Holiday"))
    observed = str(raw.get("observed", "none"))
    if observed not in OBSERVED_RULES:
        raise CalendarError(f"holiday {name!r}: observed must be one of {OBSERVED_RULES}")
    if "date" in raw:
        d = raw["date"]
        return HolidayRule(name, fixed=d if isinstance(d, date) else date.fromisoformat(str(d)))
    month = int(raw.get("month", 0))
    if not 1 <= month <= 12:
        raise CalendarError(f"holiday {name!r}: needs date, or month with day or weekday+nth")
    if "day" in raw:
        return HolidayRule(name, month=month, day=int(raw["day"]), observed=observed)
    wd = str(raw.get("weekday", "")).lower()[:3]
    if wd not in DAY_KEYS:
        raise CalendarError(f"holiday {name!r}: weekday must be mon..sun")
    nth = int(raw.get("nth", 1))
    if nth not in (-1, 1, 2, 3, 4, 5):
        raise CalendarError(f"holiday {name!r}: nth must be 1..5 or -1 (last)")
    return HolidayRule(name, month=month, weekday=DAY_KEYS.index(wd), nth=nth, observed=observed)


def _parse_local(v) -> datetime:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, date):
        return datetime.combine(v, time())
    return datetime.fromisoformat(str(v)).replace(tzinfo=None)


def build_calendar(name: str, raw: dict, holiday_sets: dict[str, list[dict]] | None = None) -> Calendar:
    holiday_sets = holiday_sets or {}
    try:
        tz = ZoneInfo(str(raw.get("timezone", "UTC")))
    except Exception as exc:  # ZoneInfoNotFoundError, ValueError
        raise CalendarError(f"calendar {name!r}: unknown time zone {raw.get('timezone')!r}") from exc
    shifts: dict[int, list[tuple[int, int]]] = {}
    for i, key in enumerate(DAY_KEYS):
        val = raw.get("hours", {}).get(key, [])
        if isinstance(val, str):
            val = [val]
        shifts[i] = sorted(parse_shift(x) for x in val)
    holidays: list[HolidayRule] = []
    for h in raw.get("holidays", []):
        if isinstance(h, str):
            if h not in holiday_sets:
                raise CalendarError(f"calendar {name!r}: unknown holiday set {h!r}")
            holidays += [parse_holiday(x) for x in holiday_sets[h]]
        else:
            holidays.append(parse_holiday(h))
    closures = []
    for c in raw.get("closures", []):
        if "date" in c:
            s = _parse_local(c["date"])
            closures.append((s, s + timedelta(days=1)))
        else:
            s, e = _parse_local(c["start"]), _parse_local(c["end"])
            if e <= s:
                raise CalendarError(f"calendar {name!r}: closure ends before it starts")
            closures.append((s, e))
    always = bool(raw.get("always_open", False))
    if not always and not any(shifts.values()):
        raise CalendarError(f"calendar {name!r}: no hours and not always_open")
    return Calendar(name, tz, shifts, holidays, closures, always)


def load_calendars(source: str | Path | dict) -> dict[str, Calendar]:
    raw = source if isinstance(source, dict) else tomllib.loads(Path(source).read_text(encoding="utf-8"))
    sets = {k: v.get("rules", []) for k, v in raw.get("holiday_sets", {}).items()}
    cals = {name: build_calendar(name, body, sets) for name, body in raw.get("calendars", {}).items()}
    if not cals:
        raise CalendarError("no [calendars.<name>] tables found")
    return cals
