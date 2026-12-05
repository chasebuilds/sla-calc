from __future__ import annotations

import json

from sla_calc.cli import main
from sla_calc.config import looks_absolute


def test_generate_report_explain(tmp_path, capsys):
    sample = tmp_path / "sample"
    out = tmp_path / "out"
    assert main(["generate", "--out", str(sample), "--seed", "3", "--tickets", "25"]) == 0
    truth = json.loads((sample / "truth.json").read_text(encoding="utf-8"))
    assert "TRAP-HOLIDAY-OBSERVED" in truth["tickets"] and "Synthetic" in truth["note"]
    assert main(["report", "--tickets", str(sample / "tickets.csv"), "--events", str(sample / "events.csv"),
                 "--calendars", str(sample / "calendars.toml"), "--policy", str(sample / "policy.toml"),
                 "--now", "2026-12-14T15:00Z", "--out", str(out), "--trace"]) == 0
    names = {p.name for p in out.iterdir()}
    assert {"results.csv", "breaches.csv", "at_risk.csv", "workload.csv", "report.json", "dashboard.html",
            "attainment_week.csv"} <= names
    rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert rep["sources"] == ["tickets.csv", "events.csv"]
    # report statuses equal the brute-force truth written by generate (same default policy)
    for t in rep["tickets"]:
        for m, v in t["metrics"].items():
            assert v["status"] == truth["tickets"][t["id"]][m]["status"], (t["id"], m)
            assert v["elapsed_min"] == truth["tickets"][t["id"]][m]["elapsed"], (t["id"], m)
    for p in out.iterdir():
        text = p.read_text(encoding="utf-8")
        assert str(tmp_path) not in text
        assert chr(0x2014) not in text
    capsys.readouterr()
    assert main(["explain", "--tickets", str(sample / "tickets.csv"), "--events", str(sample / "events.csv"),
                 "--now", "2026-12-14T15:00Z", "--ticket", "TRAP-DST-FALL", "--metric", "first_response"]) == 0
    text = capsys.readouterr().out
    assert "counted" in text and "EST" in text and "EDT" in text and "elapsed 170" in text


def test_report_nested_and_audit(tmp_path):
    for shape in ("nested", "audit"):
        d = tmp_path / shape
        assert main(["generate", "--out", str(d), "--tickets", "8", "--shape", shape, "--no-traps"]) == 0
        args = ["report", "--out", str(d / "out"), "--format", "json", "--now", "2026-12-14T15:00Z"]
        if shape == "nested":
            args += ["--tickets", str(d / "export.json")]
        else:
            args += ["--tickets", str(d / "tickets.csv"), "--events", str(d / "audit.csv")]
        assert main(args) == 0
        assert json.loads((d / "out" / "report.json").read_text(encoding="utf-8"))["shape"] == shape


def test_mode_overrides_and_errors(tmp_path, capsys):
    sample = tmp_path / "s"
    main(["generate", "--out", str(sample), "--tickets", "5"])
    assert main(["report", "--tickets", str(sample / "tickets.csv"), "--events", str(sample / "events.csv"),
                 "--out", str(tmp_path / "o"), "--format", "csv", "--retarget", "from_creation", "--reopen", "restart"]) == 0
    assert main(["explain", "--tickets", str(sample / "tickets.csv"), "--ticket", "NOPE"]) == 2
    assert main(["report", "--tickets", str(tmp_path / "missing.csv"), "--out", str(tmp_path / "o")]) == 2
    (tmp_path / "bad.toml").write_text("[policy]\nretarget = 'never'\n[[targets]]\npriority='P1'\nfirst_response=5\n",
                                       encoding="utf-8")
    assert main(["report", "--tickets", str(sample / "tickets.csv"), "--policy", str(tmp_path / "bad.toml"),
                 "--out", str(tmp_path / "o")]) == 2
    assert "retarget" in capsys.readouterr().err


def test_detect_and_init(tmp_path, capsys):
    sample = tmp_path / "s"
    main(["generate", "--out", str(sample), "--tickets", "3", "--shape", "audit"])
    capsys.readouterr()
    assert main(["detect", "--tickets", str(sample / "tickets.csv"), "--events", str(sample / "audit.csv")]) == 0
    out = capsys.readouterr().out
    assert "shape: audit" in out and "field" in out
    assert main(["init", "--out", str(tmp_path / "cfg")]) == 0
    assert {p.name for p in (tmp_path / "cfg").iterdir()} == {"calendars.toml", "policy.toml", "mapping.toml"}
    assert main(["init", "--out", str(tmp_path / "cfg")]) == 0
    assert "skip" in capsys.readouterr().out


def test_eval_command(tmp_path, capsys):
    j = tmp_path / "eval.json"
    assert main(["eval", "--seeds", "1", "2", "3", "--tickets", "12", "--json", str(j)]) == 0
    out = capsys.readouterr().out
    assert "ALL AGREE" in out
    rows = json.loads(j.read_text(encoding="utf-8"))
    assert len(rows) == 6 and all(r["ok"] for r in rows)
    assert not any(looks_absolute(str(v)) for r in rows for v in r.values() if isinstance(v, str))
