from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from conftest import make_engine
from sla_calc.generate import DEFAULT_NOW, generate, write_dataset
from sla_calc.loaders import LoadError, detect_shape, load_dataset, load_mapping


def _summary(engine, data):
    return {r.ticket.id: {m: (x.status, x.elapsed, x.cycles) for m, x in r.metrics.items()}
            for r in engine.evaluate(data, DEFAULT_NOW)}


@pytest.fixture(scope="module")
def generated():
    return generate(4, 30)


def test_three_shapes_load_to_the_same_results(tmp_path, generated, pol_raw, cal_raw):
    eng = make_engine(pol_raw, cal_raw)
    expected = _summary(eng, generated)
    for shape in ("flat", "nested", "audit"):
        files = write_dataset(generated, tmp_path / shape, shape)
        data = load_dataset(files[0], files[1] if len(files) > 1 else None)
        assert data.shape == shape
        assert len(data.tickets) == len(generated.tickets)
        assert _summary(eng, data) == expected, shape


def test_detect_shape(tmp_path, generated):
    flat = write_dataset(generated, tmp_path / "f", "flat")
    audit = write_dataset(generated, tmp_path / "a", "audit")
    nested = write_dataset(generated, tmp_path / "n", "nested")
    assert detect_shape(flat[0], flat[1]) == "flat"
    assert detect_shape(audit[0], audit[1]) == "audit"
    assert detect_shape(nested[0], None) == "nested"


def test_mapping_renames_and_value_aliases(tmp_path, pol_raw, cal_raw):
    (tmp_path / "t.csv").write_text(
        "Ticket #,Opened,Urgency,Plan,Owner,Queue\n"
        "A-1,05/04/2026 09:00,Urgent,Gold,Robin Sample,service-desk\n"
        "A-2,05/04/2026 09:00,Normal,,Robin Sample,service-desk\n", encoding="utf-8")
    (tmp_path / "e.csv").write_text(
        "Ticket #,When,Action,New value,By,Author type,Visibility\n"
        "A-1,05/04/2026 09:10,Public comment,,Robin Sample,Technician,public\n"
        "A-2,05/04/2026 09:05,Public comment,,Robin Sample,Technician,internal\n"
        "A-2,05/04/2026 10:00,Status change,Waiting on customer,Robin Sample,Technician,public\n", encoding="utf-8")
    (tmp_path / "m.toml").write_text(
        '[input]\ntimezone = "America/New_York"\ndatetime_format = "%m/%d/%Y %H:%M"\n'
        '[tickets]\nid = "Ticket #"\ncreated = "Opened"\npriority = "Urgency"\n'
        '[events]\nticket_id = "Ticket #"\nat = "When"\nkind = "Action"\n'
        '[priority_values]\nUrgent = "P1"\nNormal = "P3"\n'
        '[status_values]\n"Waiting on customer" = "pending_customer"\n'
        '[kind_values]\n"Public comment" = "reply"\n"Status change" = "status"\n', encoding="utf-8")
    data = load_dataset(tmp_path / "t.csv", tmp_path / "e.csv", load_mapping(tmp_path / "m.toml"))
    a1, a2 = data.tickets
    assert a1.priority == "P1" and a1.tier == "gold" and a1.team == "service-desk"
    assert a1.created == datetime(2026, 5, 4, 13, 0, tzinfo=UTC)  # 09:00 EDT
    assert a2.tier == "standard"
    e2 = data.events_for("A-2")
    assert e2[0].kind == "note" and e2[1].value == "pending_customer"
    r = {x.ticket.id: x for x in make_engine(pol_raw, cal_raw).evaluate(data, datetime(2026, 5, 5, tzinfo=UTC))}
    assert r["A-1"].metrics["first_response"].elapsed == 10
    assert r["A-2"].metrics["first_response"].stop is None  # the internal comment did not count
    assert r["A-2"].state == "paused"


def test_offsets_seconds_and_epoch(tmp_path):
    (tmp_path / "t.json").write_text(json.dumps([
        {"id": "1", "created_at": "2026-05-04T09:00:59-04:00", "priority": "P2"},
        {"id": "2", "created_at": "1777900000", "priority": "P2"},
        {"id": "2", "created_at": "2026-05-04T09:00:00Z", "priority": "P2"},
        {"id": "3", "created_at": "not a date", "priority": "P2"},
    ]), encoding="utf-8")
    data = load_dataset(tmp_path / "t.json")
    assert data.tickets[0].created == datetime(2026, 5, 4, 13, 0, tzinfo=UTC)
    assert data.tickets[1].created.second == 0
    assert len(data.tickets) == 2
    assert any("duplicate" in w for w in data.warnings) and any("bad created" in w for w in data.warnings)


def test_missing_required_column(tmp_path):
    (tmp_path / "t.csv").write_text("name,when\nx,2026-01-01\n", encoding="utf-8")
    with pytest.raises(LoadError):
        load_dataset(tmp_path / "t.csv")


def test_unknown_event_types_and_orphans(tmp_path):
    (tmp_path / "t.csv").write_text("id,created,priority\n1,2026-05-04T13:00:00Z,P2\n", encoding="utf-8")
    (tmp_path / "e.csv").write_text(
        "ticket_id,timestamp,type,role\n1,2026-05-04T13:05:00Z,survey,agent\n9,2026-05-04T13:05:00Z,reply,agent\n",
        encoding="utf-8")
    data = load_dataset(tmp_path / "t.csv", tmp_path / "e.csv")
    assert data.events_for("1") == []
    assert any("unknown event type" in w for w in data.warnings)
    assert any("unknown tickets" in w for w in data.warnings)


def test_reply_without_role_column_counts_as_agent(tmp_path):
    (tmp_path / "t.csv").write_text("id,created,priority\n1,2026-05-04T13:00:00Z,P2\n", encoding="utf-8")
    (tmp_path / "e.csv").write_text("ticket_id,timestamp,type\n1,2026-05-04T13:05:00Z,reply\n", encoding="utf-8")
    data = load_dataset(tmp_path / "t.csv", tmp_path / "e.csv")
    assert data.events_for("1")[0].role == "agent"
    assert any("no author role column" in w for w in data.warnings)


def test_bad_mapping(tmp_path):
    (tmp_path / "m.toml").write_text('[input]\nshape = "weird"\n', encoding="utf-8")
    with pytest.raises(LoadError):
        load_mapping(tmp_path / "m.toml")
    (tmp_path / "m2.toml").write_text('[input]\ntimezone = "Mars/Base"\n', encoding="utf-8")
    with pytest.raises(LoadError):
        load_mapping(tmp_path / "m2.toml")


def test_xlsx_round_trip(tmp_path, generated):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["id", "created", "priority", "team"])
    for t in generated.tickets[:5]:
        ws.append([t.id, t.created.replace(tzinfo=None), t.priority, t.team])
    wb.save(tmp_path / "t.xlsx")
    data = load_dataset(tmp_path / "t.xlsx")
    assert [t.id for t in data.tickets] == [t.id for t in generated.tickets[:5]]
    assert data.tickets[0].created == generated.tickets[0].created


def test_xlsx_without_openpyxl_message(tmp_path, monkeypatch):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "openpyxl":
            raise ImportError("no")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    (tmp_path / "t.xlsx").write_bytes(b"PK")
    with pytest.raises(LoadError, match="optional extra"):
        load_dataset(tmp_path / "t.xlsx")
