from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import ny, utc
from sla_calc.calendar import CalendarError, HolidayRule, load_calendars, parse_holiday, parse_shift


def one(hours: dict, tz="America/New_York", **extra):
    return load_calendars({"calendars": {"c": {"timezone": tz, "hours": hours, **extra}}})["c"]


def test_split_shift_skips_lunch(calendars):
    std = calendars["standard"]
    # Monday 2026-05-04, 08:00-17:00 local with a 12:00-13:00 break
    assert std.business_minutes(ny(2026, 5, 4, 8, 0), ny(2026, 5, 4, 17, 0)) == 480
    assert std.business_minutes(ny(2026, 5, 4, 11, 30), ny(2026, 5, 4, 13, 30)) == 60


def test_spring_forward_inside_hours():
    c = one({"sun": "00:00-08:00"})
    # 2026-03-08: 02:00 local jumps to 03:00, so the 8-hour wall-clock shift has 7 real hours
    assert c.business_minutes(utc(2026, 3, 7), utc(2026, 3, 9)) == 7 * 60
    # the week before is a normal 8 hours
    assert c.business_minutes(utc(2026, 2, 28), utc(2026, 3, 2)) == 8 * 60


def test_fall_back_inside_hours():
    c = one({"sun": "00:00-08:00"})
    # 2026-11-01: 01:00-02:00 local happens twice, both inside the shift
    assert c.business_minutes(utc(2026, 10, 31), utc(2026, 11, 2)) == 9 * 60
    ivs = c.open_intervals(utc(2026, 10, 31), utc(2026, 11, 2))
    assert ivs == [(utc(2026, 11, 1, 4, 0), utc(2026, 11, 1, 13, 0))]


def test_fall_back_shift_starting_in_repeated_hour():
    c = one({"sun": "01:30-03:00"})
    # 01:30-02:00 EDT, then 01:30-02:00 EST again, then 02:00-03:00 EST
    ivs = c.open_intervals(utc(2026, 10, 31), utc(2026, 11, 2))
    assert ivs == [(utc(2026, 11, 1, 5, 30), utc(2026, 11, 1, 6, 0)), (utc(2026, 11, 1, 6, 30), utc(2026, 11, 1, 8, 0))]


def test_overnight_shift_spans_midnight():
    c = one({"mon": "22:00-06:00"})
    ivs = c.open_intervals(utc(2026, 5, 4), utc(2026, 5, 6))
    assert ivs == [(ny(2026, 5, 4, 22, 0), ny(2026, 5, 5, 6, 0))]
    # the tail on Tuesday morning counts even though Tuesday has no shift of its own
    assert c.business_minutes(ny(2026, 5, 5, 0, 0), ny(2026, 5, 5, 12, 0)) == 360


def test_overnight_shift_across_spring_forward(calendars):
    night = calendars["night-ops"]
    # Sat 2026-03-07 22:00 to Sun 06:00 loses the 02:00 hour: 7 hours
    assert night.business_minutes(ny(2026, 3, 7, 21, 0), ny(2026, 3, 8, 7, 0)) == 7 * 60


def test_holiday_closes_tail_of_overnight_shift():
    c = one({"thu": "22:00-06:00"}, holidays=[{"name": "Day", "date": "2026-12-25"}])
    # Thu 2026-12-24 22:00 to midnight counts, Fri 12-25 00:00-06:00 is a holiday
    assert c.business_minutes(ny(2026, 12, 24, 20, 0), ny(2026, 12, 25, 8, 0)) == 120


def test_observed_rules():
    sat = HolidayRule("x", month=7, day=4, observed="nearest_weekday")  # 2026-07-04 is a Saturday
    assert sat.observed_date(2026) == date(2026, 7, 3)
    sun = HolidayRule("x", month=10, day=11, observed="next_monday")  # 2026-10-11 is a Sunday
    assert sun.observed_date(2026) == date(2026, 10, 12)
    prev = HolidayRule("x", month=10, day=11, observed="previous_friday")
    assert prev.observed_date(2026) == date(2026, 10, 9)
    plain = HolidayRule("x", month=10, day=11)
    assert plain.observed_date(2026) == date(2026, 10, 11)


def test_observed_holiday_crosses_new_year():
    c = one({"fri": "09:00-17:00"}, holidays=[{"name": "NY", "month": 1, "day": 1, "observed": "nearest_weekday"}])
    # 2028-01-01 is a Saturday: observed Friday 2027-12-31
    assert c.is_holiday(date(2027, 12, 31))
    assert c.business_minutes(ny(2027, 12, 31, 0, 0), ny(2028, 1, 1, 0, 0)) == 0


def test_observed_monday_holiday_in_default_calendar(calendars):
    std = calendars["standard"]
    assert std.is_holiday(date(2026, 10, 12))
    assert not std.is_holiday(date(2026, 10, 11))
    assert std.business_minutes(ny(2026, 10, 12, 0, 0), ny(2026, 10, 13, 0, 0)) == 0


def test_nth_and_last_weekday():
    assert parse_holiday({"name": "a", "month": 9, "weekday": "mon", "nth": 1}).observed_date(2026) == date(2026, 9, 7)
    assert parse_holiday({"name": "b", "month": 11, "weekday": "thu", "nth": 4}).observed_date(2026) == date(2026, 11, 26)
    assert parse_holiday({"name": "c", "month": 5, "weekday": "mon", "nth": -1}).observed_date(2026) == date(2026, 5, 25)
    assert parse_holiday({"name": "d", "month": 2, "weekday": "mon", "nth": 5}).observed_date(2026) is None


def test_one_off_closure(calendars):
    std = calendars["standard"]
    # 2026-06-12 closed 13:00-17:00 local
    assert std.business_minutes(ny(2026, 6, 12, 8, 0), ny(2026, 6, 12, 18, 0)) == 240


def test_always_open_ignores_dst():
    c = load_calendars({"calendars": {"a": {"always_open": True, "timezone": "America/New_York"}}})["a"]
    assert c.business_minutes(utc(2026, 3, 8), utc(2026, 3, 9)) == 1440


def test_add_business_minutes(calendars):
    std = calendars["standard"]
    start = ny(2026, 5, 8, 16, 30)  # Friday
    assert std.add_business_minutes(start, 30) == ny(2026, 5, 8, 17, 0)
    assert std.add_business_minutes(start, 31) == ny(2026, 5, 11, 8, 1)
    assert std.add_business_minutes(start, 0) == start


def test_zone_with_half_hour_offset():
    c = one({"mon": "09:00-17:00"}, tz="Asia/Kolkata")
    assert c.open_intervals(utc(2026, 5, 4), utc(2026, 5, 5)) == [(utc(2026, 5, 4, 3, 30), utc(2026, 5, 4, 11, 30))]


@pytest.mark.parametrize("bad", ["9-5", "25:00-26:00", "09:00", "24:00-02:00"])
def test_bad_shifts(bad):
    with pytest.raises(CalendarError):
        parse_shift(bad)


def test_bad_calendar_config():
    with pytest.raises(CalendarError):
        load_calendars({"calendars": {"x": {"timezone": "Not/AZone", "hours": {"mon": "09:00-17:00"}}}})
    with pytest.raises(CalendarError):
        load_calendars({"calendars": {"x": {"timezone": "UTC"}}})
    with pytest.raises(CalendarError):
        load_calendars({"calendars": {"x": {"hours": {"mon": "09:00-17:00"}, "holidays": ["missing"]}}})
    with pytest.raises(CalendarError):
        parse_holiday({"name": "x", "month": 1, "day": 1, "observed": "whenever"})


def test_24_hour_shift_and_full_day():
    c = one({"mon": "00:00-24:00"})
    assert c.business_minutes(ny(2026, 5, 4, 0, 0), ny(2026, 5, 5, 0, 0)) == 1440
    assert c.business_minutes(ny(2026, 5, 4, 0, 0) - timedelta(hours=1), ny(2026, 5, 4, 1, 0)) == 60
