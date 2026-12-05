from __future__ import annotations

import csv
import json
import re

import pytest

from sla_calc.config import display_name, looks_absolute
from sla_calc.dashboard import build_dashboard
from sla_calc.export import guard_cell, write_csv, write_json
from sla_calc.generate import DEFAULT_NOW, generate
from sla_calc.reports import attainment, breach_list, forecast, summary, workload


@pytest.fixture(scope="module")
def results_and_engine():
    from sla_calc.calendar import load_calendars
    from sla_calc.config import read_toml
    from sla_calc.engine import Engine
    from sla_calc.policy import load_policy

    eng = Engine(load_policy(read_toml(None, "policy.toml")), load_calendars(read_toml(None, "calendars.toml")))
    return eng.evaluate(generate(5, 60), DEFAULT_NOW), eng


def test_guard_cell():
    for bad in ("=1+2", "+SUM(A1)", "-2+3", "@cmd", "\tx", "\rx", "\uff1d1"):
        assert guard_cell(bad).startswith("'")
    assert guard_cell("plain") == "plain"
    assert guard_cell(-5) == -5 and guard_cell(1.5) == 1.5
    assert guard_cell(None) == "" and guard_cell(True) == "true"


def test_csv_written_with_guard(tmp_path):
    p = write_csv(tmp_path / "x.csv", [{"a": "=HYPERLINK(1)", "b": 3}])
    rows = list(csv.reader(p.open(encoding="utf-8")))
    assert rows == [["a", "b"], ["'=HYPERLINK(1)", "3"]]


def test_attainment_counts_add_up(results_and_engine):
    results, _ = results_and_engine
    for by in ("team", "priority", "tier", "week"):
        rows = attainment(results, by)
        assert sum(r["tickets"] for r in rows) == len(results)
        for r in rows:
            done = r["resolution_met"] + r["resolution_breached"]
            if done:
                assert r["resolution_pct"] == round(100 * r["resolution_met"] / done, 1)
    s = summary(results)
    assert s["tickets"] == len(results)
    assert all(re.fullmatch(r"\d{4}-W\d{2}", r["week"]) for r in attainment(results, "week"))


def test_breach_list_and_forecast(results_and_engine):
    results, _ = results_and_engine
    br = breach_list(results)
    assert br and all(b["elapsed_min"] > b["target_min"] for b in br)
    assert [b["breached_at"] for b in br] == sorted(b["breached_at"] for b in br)
    fc = forecast(results, 1000)
    assert all(0 <= f["remaining_min"] <= 1000 * 60 for f in fc)
    assert all(f["remaining_min"] == f["target_min"] - f["elapsed_min"] for f in fc)
    assert len(forecast(results, 0.01)) <= len(fc)


def test_workload(results_and_engine):
    results, _ = results_and_engine
    rows = workload(results)
    assert sum(r["open"] + r["closed"] for r in rows) == len(results)
    assert sum(r["first_responses"] for r in rows) == sum(1 for r in results if r.first_responder)


def test_dashboard_is_self_contained(results_and_engine, tmp_path):
    results, eng = results_and_engine
    page = build_dashboard(results, eng.calendars, eng.policy, DEFAULT_NOW, 8, ["tickets.csv", "events.csv"])
    assert "<svg" in page and "prefers-color-scheme: dark" in page and 'data-theme="dark"' in page
    # no external requests of any kind
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", page)
    assert "@import" not in page and "fonts.googleapis" not in page and "url(http" not in page
    assert "http://" not in page and "https://" not in page
    # the embedded JSON cannot close its own script tag
    blob = re.search(r'<script id="sla-data" type="application/json">(.*?)</script>', page, re.S).group(1)
    assert "</" not in blob
    json.loads(blob.replace("<\\/", "</"))
    assert chr(0x2014) not in page


def test_no_absolute_paths_in_outputs(results_and_engine, tmp_path):
    results, _eng = results_and_engine
    doc = {"tickets": [r.as_dict(with_trace=True) for r in results]}
    p = write_json(tmp_path / "r.json", doc)

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                yield from walk(x)
        elif isinstance(v, list):
            for x in v:
                yield from walk(x)
        elif isinstance(v, str):
            yield v

    assert not any(looks_absolute(s) for s in walk(json.loads(p.read_text(encoding="utf-8"))))


@pytest.mark.parametrize("raw,name", [
    ("C:\\exports\\tickets.csv", "tickets.csv"), ("/srv/exports/tickets.csv", "tickets.csv"),
    ("data/tickets.csv", "tickets.csv"), (None, "(bundled default)"),
])
def test_display_name(raw, name):
    assert display_name(raw) == name


def test_looks_absolute_both_flavours():
    assert looks_absolute("C:\\x\\y") and looks_absolute("/etc/x") and looks_absolute("\\\\server\\share\\x")
    assert looks_absolute("D:relative-on-drive")
    assert not looks_absolute("out/report.json") and not looks_absolute("2026-05-04T09:00Z")
