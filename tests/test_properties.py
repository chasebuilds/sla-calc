"""Property-style randomized tests (seeded, stdlib random, no extra dependency).

The interval calendar is checked against the simulator's per-minute calendar, which
is a separate implementation.  Set SLA_PROP_TRIALS to run more cases locally.
"""

from __future__ import annotations

import itertools
import os
import random
from datetime import UTC, datetime, timedelta

import pytest

from sla_calc.calendar import DAY_KEYS, load_calendars
from sla_calc.evaluate import EvalRow, compare, configs
from sla_calc.generate import generate
from sla_calc.simulator import SimCalendar, _minute

TRIALS = int(os.environ.get("SLA_PROP_TRIALS", "60"))
ZONES = ["America/New_York", "Europe/Berlin", "Australia/Sydney", "America/St_Johns", "Asia/Kolkata", "UTC",
         "Pacific/Chatham", "America/Santiago"]
# Windows near DST changes (UTC) so the hard cases come up often.
HOT = [datetime(2026, 3, 7, tzinfo=UTC), datetime(2026, 10, 31, tzinfo=UTC), datetime(2026, 3, 28, tzinfo=UTC),
       datetime(2026, 10, 24, tzinfo=UTC), datetime(2026, 4, 4, tzinfo=UTC), datetime(2026, 9, 5, tzinfo=UTC)]


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def random_calendar(rnd: random.Random) -> dict:
    hours = {}
    for key in DAY_KEYS:
        shifts = []
        if rnd.random() < 0.75:
            start = rnd.randrange(0, 24 * 60, 15)
            for _ in range(rnd.choice([1, 1, 2])):
                length = rnd.randrange(30, 10 * 60, 15)
                end = (start + length) % 1440
                if end == start:
                    continue
                shifts.append(f"{_hhmm(start)}-{_hhmm(end)}")
                start = (end + rnd.randrange(15, 120, 15)) % 1440
        hours[key] = shifts
    if not any(hours.values()):
        hours["mon"] = ["09:00-17:00"]
    raw = {"timezone": rnd.choice(ZONES), "hours": hours, "holidays": [], "closures": []}
    if rnd.random() < 0.5:
        raw["holidays"].append({"name": "h1", "month": rnd.choice([3, 10, 11]), "day": rnd.randint(1, 28),
                                "observed": rnd.choice(["none", "nearest_weekday", "next_monday", "previous_friday"])})
    if rnd.random() < 0.3:
        raw["holidays"].append({"name": "h2", "month": rnd.choice([3, 4, 9, 10]),
                                "weekday": rnd.choice(DAY_KEYS), "nth": rnd.choice([1, 2, -1])})
    if rnd.random() < 0.3:
        s = datetime(2026, rnd.choice([3, 10]), rnd.randint(1, 28), rnd.randint(0, 23), rnd.choice([0, 30]))
        raw["closures"].append({"start": s.isoformat(), "end": (s + timedelta(minutes=rnd.randint(30, 3000))).isoformat()})
    return raw


def brute(sim: SimCalendar, a: datetime, b: datetime) -> int:
    return sum(sim.open_at(m) for m in range(_minute(a), _minute(b)))


@pytest.mark.parametrize("seed", range(TRIALS))
def test_interval_calendar_matches_minute_brute_force(seed):
    rnd = random.Random(seed)
    raw = random_calendar(rnd)
    cal = load_calendars({"calendars": {"r": raw}})["r"]
    sim = SimCalendar(raw, {})
    base = rnd.choice(HOT) if rnd.random() < 0.7 else datetime(2026, rnd.randint(1, 12), rnd.randint(1, 28), tzinfo=UTC)
    a = base + timedelta(minutes=rnd.randrange(0, 2 * 1440))
    b = a + timedelta(minutes=rnd.randrange(1, 4 * 1440))
    assert cal.business_minutes(a, b) == brute(sim, a, b), raw

    # additivity at a random cut
    c = a + (b - a) * rnd.random()
    c = c.replace(second=0, microsecond=0)
    assert cal.business_minutes(a, b) == cal.business_minutes(a, c) + cal.business_minutes(c, b)

    # intervals are sorted, disjoint, non-touching, inside [a, b)
    ivs = cal.open_intervals(a, b)
    for (s1, e1), (s2, _e2) in itertools.pairwise(ivs):
        assert s1 < e1 < s2
    assert all(a <= s and e <= b for s, e in ivs)

    # add_business_minutes is the inverse of business_minutes
    k = rnd.randint(1, 600)
    due = cal.add_business_minutes(a, k)
    if due is not None:
        assert cal.business_minutes(a, due) == k
        assert cal.business_minutes(a, due - timedelta(minutes=1)) == k - 1


@pytest.mark.parametrize("seed", range(100, 106))
def test_engine_matches_simulator_random_policies(seed):
    rnd = random.Random(seed)
    data = generate(seed, n_tickets=18, traps=False)
    cal_raw, pol_raw = configs(rnd.choice(["from_change", "from_creation"]), rnd.choice(["continue", "restart"]))
    applies = [m for m in ("first_response", "next_response", "resolution") if rnd.random() < 0.5]
    pol_raw["policy"] = {**pol_raw["policy"], "pause_applies_to": applies, "at_risk": rnd.choice([0.5, 0.75, 0.9]),
                         "count_auto_replies": rnd.random() < 0.3}
    now = max(e.at for evs in data.events.values() for e in evs) - timedelta(minutes=rnd.randrange(0, 60 * 24 * 20))
    row = compare(data, now, cal_raw, pol_raw, EvalRow(seed, "", "", len(data.tickets)))
    assert row.ok, row.mismatches
