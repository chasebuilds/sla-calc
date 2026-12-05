"""Aggregate engine results into attainment, breach, forecast and workload tables."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC
from statistics import median

from .engine import TicketResult
from .models import iso
from .policy import METRICS

OPEN_STATES = ("running", "at_risk", "paused")


def week_of(r: TicketResult) -> str:
    y, w, _ = r.ticket.created.astimezone(UTC).isocalendar()
    return f"{y}-W{w:02d}"


GROUPS = {
    "team": lambda r: r.ticket.team,
    "priority": lambda r: r.priority,
    "tier": lambda r: r.ticket.tier,
    "week": week_of,
}


def attainment(results: list[TicketResult], by: str) -> list[dict]:
    key = GROUPS[by]
    buckets: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: {m: defaultdict(int) for m in METRICS})
    for r in results:
        for m in METRICS:
            buckets[key(r)][m][r.metrics[m].status] += 1
    rows = []
    for k in sorted(buckets):
        row = {by: k, "tickets": sum(1 for r in results if key(r) == k)}
        for m in METRICS:
            c = buckets[k][m]
            done = c["met"] + c["breached"]
            row[f"{m}_met"] = c["met"]
            row[f"{m}_breached"] = c["breached"]
            row[f"{m}_open"] = sum(c[s] for s in OPEN_STATES)
            row[f"{m}_pct"] = round(100.0 * c["met"] / done, 1) if done else None
        rows.append(row)
    return rows


def summary(results: list[TicketResult]) -> dict:
    out = {"tickets": len(results), "open": sum(1 for r in results if r.state != "closed")}
    for m in METRICS:
        c = defaultdict(int)
        for r in results:
            c[r.metrics[m].status] += 1
        done = c["met"] + c["breached"]
        out[m] = {"met": c["met"], "breached": c["breached"], "at_risk": c["at_risk"], "paused": c["paused"],
                  "running": c["running"], "pct": round(100.0 * c["met"] / done, 1) if done else None}
    return out


def breach_list(results: list[TicketResult]) -> list[dict]:
    rows = []
    for r in results:
        for m in METRICS:
            x = r.metrics[m]
            if x.status != "breached":
                continue
            rows.append({
                "ticket": r.ticket.id, "metric": m, "priority": x.priority, "tier": r.ticket.tier,
                "team": r.ticket.team, "assignee": r.assignee, "target_min": x.target, "elapsed_min": x.elapsed,
                "over_by_min": x.elapsed - (x.target or 0), "breached_at": iso(x.due_at),
                "still_open": x.stop is None and r.state != "closed",
            })
    rows.sort(key=lambda d: (d["breached_at"], d["ticket"], d["metric"]))
    return rows


def forecast(results: list[TicketResult], horizon_hours: float) -> list[dict]:
    """Running clocks whose remaining business time fits inside the horizon (no pauses assumed)."""
    horizon = round(horizon_hours * 60)
    rows = []
    for r in results:
        for m in METRICS:
            x = r.metrics[m]
            if x.status not in ("running", "at_risk") or x.remaining is None:
                continue
            if x.remaining <= horizon:
                rows.append({
                    "ticket": r.ticket.id, "metric": m, "priority": x.priority, "team": r.ticket.team,
                    "assignee": r.assignee, "target_min": x.target, "elapsed_min": x.elapsed,
                    "remaining_min": x.remaining, "percent": x.percent, "due_at": iso(x.due_at),
                    "calendar": x.calendar,
                })
    rows.sort(key=lambda d: (d["remaining_min"], d["ticket"]))
    return rows


def workload(results: list[TicketResult]) -> list[dict]:
    agg: dict[str, dict] = defaultdict(lambda: {"open": 0, "closed": 0, "first_responses": 0, "fr_minutes": [],
                                                 "breached": 0, "at_risk": 0})
    for r in results:
        a = agg[r.assignee or "(unassigned)"]
        a["closed" if r.state == "closed" else "open"] += 1
        a["breached"] += any(x.status == "breached" for x in r.metrics.values())
        a["at_risk"] += any(x.status == "at_risk" for x in r.metrics.values())
        if r.first_responder:
            fr = agg[r.first_responder]
            fr["first_responses"] += 1
            fr["fr_minutes"].append(r.metrics["first_response"].elapsed)
    rows = []
    for name in sorted(agg):
        a = agg[name]
        rows.append({
            "assignee": name, "open": a["open"], "closed": a["closed"], "with_breach": a["breached"],
            "at_risk": a["at_risk"], "first_responses": a["first_responses"],
            "median_first_response_min": median(a["fr_minutes"]) if a["fr_minutes"] else None,
        })
    return rows


def results_rows(results: list[TicketResult]) -> list[dict]:
    rows = []
    for r in results:
        row = {"ticket": r.ticket.id, "created": iso(r.ticket.created), "team": r.ticket.team, "tier": r.ticket.tier,
               "priority": r.priority, "assignee": r.assignee, "status": r.status, "overall": r.overall}
        for m in METRICS:
            x = r.metrics[m]
            row[f"{m}_status"] = x.status
            row[f"{m}_elapsed_min"] = x.elapsed
            row[f"{m}_target_min"] = x.target
            row[f"{m}_pct"] = x.percent
            row[f"{m}_due"] = iso(x.due_at)
        rows.append(row)
    return rows
