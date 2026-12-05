from __future__ import annotations

import pytest

from conftest import EventMaker, make_engine, ny, ticket, utc
from sla_calc.engine import explain_lines, worst
from sla_calc.models import NOTE, PRIORITY, REPLY, STATUS
from sla_calc.policy import PolicyError, load_policy, parse_minutes


def run(engine, t, ev, now):
    return engine.evaluate_ticket(t, ev.events, now)


def test_first_response_ignores_notes_and_auto_replies(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0), priority="P3")
    ev = (EventMaker(t.id)
          .add(ny(2026, 5, 4, 9, 1), REPLY, role="agent", auto=True)
          .add(ny(2026, 5, 4, 9, 2), REPLY, role="system", auto=True)
          .add(ny(2026, 5, 4, 9, 5), NOTE, public=False)
          .add(ny(2026, 5, 4, 9, 6), REPLY, role="agent", public=False)
          .add(ny(2026, 5, 4, 9, 7), REPLY, role="customer")
          .add(ny(2026, 5, 4, 10, 30), REPLY, role="agent"))
    r = run(eng, t, ev, ny(2026, 5, 5, 9, 0))
    fr = r.metrics["first_response"]
    assert fr.status == "met" and fr.elapsed == 90 and fr.stop == ny(2026, 5, 4, 10, 30)
    assert r.first_responder == "Avery Testcase"
    # the customer message before the first response does not open a next-response cycle
    assert r.metrics["next_response"].status == "n/a"


def test_auto_replies_count_when_policy_says_so(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw, count_auto_replies=True)
    t = ticket(created=ny(2026, 5, 4, 9, 0))
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 9, 1), REPLY, role="agent", auto=True)
    assert run(eng, t, ev, ny(2026, 5, 5)).metrics["first_response"].elapsed == 1


def test_pause_across_closed_hours(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 14, 10, 0))  # Thursday
    ev = (EventMaker(t.id)
          .add(ny(2026, 5, 14, 11, 0), REPLY)
          .add(ny(2026, 5, 15, 15, 0), STATUS, "pending_customer")  # Friday
          .add(ny(2026, 5, 18, 10, 0), STATUS, "open")  # Monday
          .add(ny(2026, 5, 18, 12, 30), STATUS, "solved"))
    r = run(eng, t, ev, ny(2026, 5, 20))
    res = r.metrics["resolution"]
    # Thu 10-17 (6h), Fri 8-15 (6h), Mon 10-12:30 minus nothing (2h)
    assert res.elapsed == 6 * 60 + 6 * 60 + 120
    paused = [s for s in res.trace if s.kind == "paused"]
    assert len(paused) == 1 and paused[0].minutes == 2 * 60 + 2 * 60  # Fri 15-17 and Mon 8-10 skipped
    # first response is not paused by default
    assert r.metrics["first_response"].elapsed == 60


def test_paused_status_now(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0))
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 9, 30), REPLY).add(ny(2026, 5, 4, 10, 0), STATUS, "on_hold")
    r = run(eng, t, ev, ny(2026, 5, 20))
    assert r.metrics["resolution"].status == "paused" and r.metrics["resolution"].elapsed == 60
    assert r.metrics["resolution"].due_at is None
    assert r.overall == "paused"


@pytest.mark.parametrize("mode,elapsed,status", [("from_change", 50, "breached"), ("from_creation", 50 + 270, "breached")])
def test_priority_bump_retarget(pol_raw, cal_raw, mode, elapsed, status):
    eng = make_engine(pol_raw, cal_raw, retarget=mode)
    t = ticket(created=ny(2026, 4, 6, 9, 0), priority="P3")
    ev = EventMaker(t.id).add(ny(2026, 4, 6, 13, 30), PRIORITY, "P1").add(ny(2026, 4, 6, 14, 20), REPLY)
    fr = run(eng, t, ev, ny(2026, 4, 7)).metrics["first_response"]
    assert fr.priority == "P1" and fr.calendar == "always" and fr.target == 30
    assert fr.elapsed == elapsed and fr.status == status
    if mode == "from_change":
        assert fr.window_start == ny(2026, 4, 6, 13, 30)
        assert fr.due_at == ny(2026, 4, 6, 14, 0)
    else:
        assert fr.window_start == t.created
        assert fr.due_at == ny(2026, 4, 6, 9, 30)


def test_priority_downgrade_from_change_gives_more_time(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw, retarget="from_change")
    t = ticket(created=ny(2026, 5, 4, 9, 0), priority="P2")
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 9, 50), PRIORITY, "P4").add(ny(2026, 5, 4, 11, 0), REPLY)
    fr = run(eng, t, ev, ny(2026, 5, 5)).metrics["first_response"]
    assert fr.target == 480 and fr.elapsed == 70 and fr.status == "met"


def test_priority_change_after_response_does_not_touch_it(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0), priority="P3")
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 9, 20), REPLY).add(ny(2026, 5, 4, 11, 0), PRIORITY, "P1")
    fr = run(eng, t, ev, ny(2026, 5, 5)).metrics["first_response"]
    assert fr.priority == "P3" and fr.elapsed == 20


@pytest.mark.parametrize("mode,expected", [("continue", 360 + 180), ("restart", 180)])
def test_reopen_modes(pol_raw, cal_raw, mode, expected):
    eng = make_engine(pol_raw, cal_raw, reopen=mode)
    t = ticket(created=ny(2026, 8, 3, 9, 0), priority="P2")
    ev = (EventMaker(t.id)
          .add(ny(2026, 8, 3, 9, 40), REPLY)
          .add(ny(2026, 8, 3, 16, 0), STATUS, "solved")  # 9-12 + 13-16 = 6h
          .add(ny(2026, 8, 5, 10, 0), REPLY, role="customer")
          .add(ny(2026, 8, 5, 10, 0), STATUS, "open")
          .add(ny(2026, 8, 5, 11, 0), REPLY)
          .add(ny(2026, 8, 5, 14, 0), STATUS, "solved"))  # 10-12 + 13-14 = 3h
    r = run(eng, t, ev, ny(2026, 8, 10))
    res = r.metrics["resolution"]
    assert res.elapsed == expected and res.status == "met"
    assert res.stop == ny(2026, 8, 5, 14, 0)
    assert any(s.kind == "closed" for s in res.trace) == (mode == "continue")
    nr = r.metrics["next_response"]
    assert nr.cycles == 1 and nr.elapsed == 60
    assert any(k == "reopen" for _, k, _ in r.marks)


def test_reopened_and_still_open(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw, reopen="restart")
    t = ticket(created=ny(2026, 8, 3, 9, 0), priority="P2")
    ev = (EventMaker(t.id).add(ny(2026, 8, 3, 9, 10), REPLY).add(ny(2026, 8, 3, 10, 0), STATUS, "closed")
          .add(ny(2026, 8, 4, 9, 0), STATUS, "open"))
    res = run(eng, t, ev, ny(2026, 8, 4, 10, 0)).metrics["resolution"]
    assert res.window_start == ny(2026, 8, 4, 9, 0) and res.elapsed == 60 and res.status == "running"
    assert res.due_at == ny(2026, 8, 6, 9, 0)  # 16h target: 60 used, 900 left


def test_running_at_risk_and_breached(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0), priority="P1")  # 30 min first response, 24x7
    assert run(eng, t, EventMaker(t.id), ny(2026, 5, 4, 9, 10)).metrics["first_response"].status == "running"
    assert run(eng, t, EventMaker(t.id), ny(2026, 5, 4, 9, 23)).metrics["first_response"].status == "at_risk"
    assert run(eng, t, EventMaker(t.id), ny(2026, 5, 4, 9, 30)).metrics["first_response"].status == "at_risk"
    late = run(eng, t, EventMaker(t.id), ny(2026, 5, 4, 9, 31)).metrics["first_response"]
    assert late.status == "breached" and late.due_at == ny(2026, 5, 4, 9, 30)


def test_events_after_now_are_ignored(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0))
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 12, 0), REPLY)
    fr = run(eng, t, ev, ny(2026, 5, 4, 10, 0)).metrics["first_response"]
    assert fr.stop is None and fr.elapsed == 60 and fr.status == "running"
    assert fr.due_at == ny(2026, 5, 4, 14, 0)  # 4h target: 9-12 then 13-14


def test_closed_without_response(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0))
    ev = EventMaker(t.id).add(ny(2026, 5, 4, 9, 30), STATUS, "closed")
    fr = run(eng, t, ev, ny(2026, 5, 6)).metrics["first_response"]
    assert fr.status == "met" and fr.elapsed == 30 and "closed" in fr.note


def test_next_response_worst_cycle_and_breach(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 4, 9, 0), priority="P2")  # next response 120
    ev = (EventMaker(t.id).add(ny(2026, 5, 4, 9, 10), REPLY)
          .add(ny(2026, 5, 4, 9, 20), REPLY, role="customer")
          .add(ny(2026, 5, 4, 9, 50), REPLY, role="customer")  # second message, same cycle
          .add(ny(2026, 5, 4, 10, 0), REPLY)
          .add(ny(2026, 5, 4, 13, 0), REPLY, role="customer")
          .add(ny(2026, 5, 4, 16, 0), REPLY))
    nr = run(eng, t, ev, ny(2026, 5, 5)).metrics["next_response"]
    assert nr.cycles == 2 and nr.status == "breached" and nr.elapsed == 180
    assert nr.due_at == ny(2026, 5, 4, 15, 0)


def test_unknown_priority_is_na(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(priority="P9")
    r = run(eng, t, EventMaker(t.id), ny(2026, 5, 5))
    assert {m.status for m in r.metrics.values()} == {"n/a"}


def test_tier_specific_target(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    gold = ticket(priority="P3", tier="gold")
    r = run(eng, gold, EventMaker(gold.id), ny(2026, 5, 5))
    assert r.metrics["first_response"].target == 120
    assert r.metrics["resolution"].target == 2400  # falls back to P3 / *


def test_explain_lines_mention_skips(pol_raw, cal_raw, calendars):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 5, 8, 16, 0))
    ev = EventMaker(t.id).add(ny(2026, 5, 11, 9, 0), REPLY)
    r = run(eng, t, ev, ny(2026, 5, 12))
    text = "\n".join(explain_lines(r, "first_response", calendars["standard"]))
    assert "outside business hours" in text and "counted" in text and "EDT" in text


def test_worst_order():
    assert worst(["met", "running", "breached"]) == "breached"
    assert worst(["met", "paused"]) == "paused"
    assert worst([]) == "n/a"


def test_policy_validation(pol_raw):
    with pytest.raises(PolicyError):
        load_policy({**pol_raw, "policy": {**pol_raw["policy"], "retarget": "sometimes"}})
    with pytest.raises(PolicyError):
        load_policy({"policy": {}, "targets": []})
    with pytest.raises(PolicyError):
        load_policy({**pol_raw, "policy": {**pol_raw["policy"], "pause_statuses": ["solved"]}})
    assert parse_minutes("4h") == 240 and parse_minutes("90m") == 90 and parse_minutes(15) == 15
    with pytest.raises(PolicyError):
        parse_minutes("soon")


def test_engine_rejects_missing_calendar(pol_raw, cal_raw):
    with pytest.raises(ValueError):
        make_engine(pol_raw, cal_raw, default_calendar="nope")


def test_dst_trap_minutes(pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 10, 31, 23, 30), priority="P2", team="network")
    ev = EventMaker(t.id).add(utc(2026, 11, 1, 6, 20), REPLY)
    fr = run(eng, t, ev, utc(2026, 11, 3)).metrics["first_response"]
    assert fr.elapsed == 170 and fr.calendar == "night-ops"


def test_explain_names_observed_holiday(pol_raw, cal_raw, calendars):
    eng = make_engine(pol_raw, cal_raw)
    t = ticket(created=ny(2026, 10, 9, 16, 0), tier="gold")
    ev = EventMaker(t.id).add(ny(2026, 10, 13, 9, 30), REPLY)
    r = run(eng, t, ev, ny(2026, 10, 14))
    assert r.metrics["first_response"].elapsed == 150 and r.metrics["first_response"].status == "breached"
    text = "\n".join(explain_lines(r, "first_response", calendars["standard"]))
    assert "Founders Day 2026-10-12" in text
