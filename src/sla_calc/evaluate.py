"""Engine vs brute-force agreement on generated data."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from .calendar import load_calendars
from .config import read_toml
from .engine import Engine
from .generate import DEFAULT_NOW, generate
from .models import Dataset, iso
from .policy import METRICS, load_policy
from .simulator import Simulator

MODES = (("from_change", "continue"), ("from_creation", "restart"))


@dataclass
class EvalRow:
    seed: int
    retarget: str
    reopen: str
    tickets: int
    checks: int = 0
    status_agree: int = 0
    minutes_agree: int = 0
    breach_agree: int = 0
    breaches: int = 0
    engine_s: float = 0.0
    sim_s: float = 0.0
    mismatches: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.checks == self.status_agree == self.minutes_agree == self.breach_agree

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("seed", "retarget", "reopen", "tickets", "checks", "status_agree",
                                              "minutes_agree", "breach_agree", "breaches", "engine_s", "sim_s",
                                              "mismatches")} | {"ok": self.ok}


def configs(retarget: str, reopen: str, cal_raw: dict | None = None, pol_raw: dict | None = None):
    cal_raw = cal_raw or read_toml(None, "calendars.toml")
    pol_raw = pol_raw or read_toml(None, "policy.toml")
    pol_raw = {**pol_raw, "policy": {**pol_raw["policy"], "retarget": retarget, "reopen": reopen}}
    return cal_raw, pol_raw


def compare(data: Dataset, now: datetime, cal_raw: dict, pol_raw: dict, row: EvalRow) -> EvalRow:
    engine = Engine(load_policy(pol_raw), load_calendars(cal_raw))
    sim = Simulator(cal_raw, pol_raw)
    t0 = time.perf_counter()
    results = {r.ticket.id: r for r in engine.evaluate(data, now)}
    t1 = time.perf_counter()
    truth = {t.id: sim.run_ticket(t, data.events_for(t.id), now) for t in data.tickets if t.created <= now}
    t2 = time.perf_counter()
    row.engine_s, row.sim_s = round(t1 - t0, 3), round(t2 - t1, 3)
    for tid, sim_r in truth.items():
        eng = results[tid]
        for metric in METRICS:
            e, s = eng.metrics[metric], sim_r[metric]
            row.checks += 1
            st_ok = e.status == s["status"] and e.cycles == s["cycles"]
            min_ok = e.elapsed == s["elapsed"]
            b_ok = (e.status == "breached") == (s["status"] == "breached")
            if s["status"] == "breached":
                row.breaches += 1
                b_ok = b_ok and e.due_at == s["due_at"]
            row.status_agree += st_ok
            row.minutes_agree += min_ok
            row.breach_agree += b_ok
            if not (st_ok and min_ok and b_ok) and len(row.mismatches) < 20:
                row.mismatches.append(
                    f"{tid} {metric}: engine {e.status}/{e.elapsed}/{iso(e.due_at)} "
                    f"sim {s['status']}/{s['elapsed']}/{iso(s['due_at'])}")
    return row


def run_eval(seeds=(1, 2, 3), n_tickets: int = 150, now: datetime = DEFAULT_NOW) -> list[EvalRow]:
    rows = []
    for seed in seeds:
        data = generate(seed, n_tickets, now)
        for retarget, reopen in MODES:
            cal_raw, pol_raw = configs(retarget, reopen)
            rows.append(compare(data, now, cal_raw, pol_raw, EvalRow(seed, retarget, reopen, len(data.tickets))))
    return rows


def eval_table(rows: list[EvalRow]) -> str:
    head = "| seed | retarget | reopen | tickets | checks | status | minutes | breach | breaches | engine s | sim s |"
    out = [head, "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        out.append(f"| {r.seed} | {r.retarget} | {r.reopen} | {r.tickets} | {r.checks} | {r.status_agree}/{r.checks} "
                   f"| {r.minutes_agree}/{r.checks} | {r.breach_agree}/{r.checks} | {r.breaches} | {r.engine_s} | {r.sim_s} |")
    return "\n".join(out)
