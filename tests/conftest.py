from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from sla_calc.calendar import load_calendars
from sla_calc.config import read_toml
from sla_calc.engine import Engine
from sla_calc.models import Event, Ticket
from sla_calc.policy import load_policy

NY = ZoneInfo("America/New_York")


def utc(*a) -> datetime:
    return datetime(*a, tzinfo=UTC)


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY).astimezone(UTC)


@pytest.fixture
def cal_raw():
    return read_toml(None, "calendars.toml")


@pytest.fixture
def pol_raw():
    return read_toml(None, "policy.toml")


@pytest.fixture
def calendars(cal_raw):
    return load_calendars(cal_raw)


def make_engine(pol_raw, cal_raw, **policy_overrides) -> Engine:
    raw = {**pol_raw, "policy": {**pol_raw["policy"], **policy_overrides}}
    return Engine(load_policy(raw), load_calendars(cal_raw))


class EventMaker:
    def __init__(self, tid: str):
        self.tid = tid
        self.events: list[Event] = []

    def add(self, at, kind, value="", role="agent", public=True, auto=False, author="Avery Testcase"):
        self.events.append(Event(self.tid, at, kind, value, author, role, public, auto, seq=len(self.events)))
        return self


def ticket(tid="T-1", created=None, priority="P3", tier="standard", team="service-desk") -> Ticket:
    return Ticket(tid, created or ny(2026, 5, 4, 9, 0), priority, tier, "Avery Testcase", team)
