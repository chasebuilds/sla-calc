"""Command line: sla-calc report | explain | generate | eval | detect | init."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .calendar import CalendarError, load_calendars
from .config import DEFAULT_FILES, default_text, display_name, read_toml
from .dashboard import build_dashboard
from .engine import Engine, explain_lines
from .evaluate import eval_table, run_eval
from .export import write_csv, write_json
from .generate import DEFAULT_NOW, TRAPS, generate, write_dataset
from .loaders import (
    EVENT_ALIASES,
    TICKET_ALIASES,
    LoadError,
    detect_columns,
    detect_shape,
    load_dataset,
    load_mapping,
    read_rows,
)
from .models import iso, to_minute
from .policy import METRICS, PolicyError, load_policy
from .reports import attainment, breach_list, forecast, results_rows, summary, workload
from .simulator import Simulator


def _now(text: str | None, fallback: datetime | None) -> datetime:
    if text:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
        return to_minute(dt if dt.tzinfo else dt.replace(tzinfo=UTC))
    if fallback is None:
        raise SystemExit("no tickets found and no --now given")
    return fallback


def _inputs(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tickets", required=True, help="tickets export (.csv, .json, .jsonl, .xlsx) or a nested JSON export")
    p.add_argument("--events", help="event log or audit log (omit for a nested JSON export)")
    p.add_argument("--calendars", help="calendars TOML (default: bundled example)")
    p.add_argument("--policy", help="policy TOML (default: bundled example)")
    p.add_argument("--mapping", help="column mapping TOML (default: auto-detect)")
    p.add_argument("--now", help="evaluate as of this instant, ISO 8601 (default: latest timestamp in the data)")
    p.add_argument("--retarget", choices=["from_change", "from_creation"], help="override the policy's retarget mode")
    p.add_argument("--reopen", choices=["continue", "restart"], help="override the policy's reopen mode")


def _setup(args):
    cal_raw = read_toml(args.calendars, "calendars.toml")
    pol_raw = read_toml(args.policy, "policy.toml")
    policy = load_policy(pol_raw).with_modes(args.retarget, args.reopen)
    calendars = load_calendars(cal_raw)
    data = load_dataset(args.tickets, args.events, load_mapping(args.mapping))
    for w in data.warnings[:20]:
        print(f"warning: {w}", file=sys.stderr)
    if len(data.warnings) > 20:
        print(f"warning: ... {len(data.warnings) - 20} more", file=sys.stderr)
    now = _now(args.now, data.latest_time())
    return policy, calendars, data, now


def cmd_report(args) -> int:
    policy, calendars, data, now = _setup(args)
    results = Engine(policy, calendars).evaluate(data, now)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fmts = {f.strip() for f in args.format.split(",")}
    sources = [display_name(args.tickets)] + ([display_name(args.events)] if args.events else [])
    written = []
    if "csv" in fmts:
        written.append(write_csv(out / "results.csv", results_rows(results)))
        written.append(write_csv(out / "breaches.csv", breach_list(results),
                                 ["ticket", "metric", "priority", "tier", "team", "assignee", "target_min", "elapsed_min",
                                  "over_by_min", "breached_at", "still_open"]))
        written.append(write_csv(out / "at_risk.csv", forecast(results, args.horizon),
                                 ["ticket", "metric", "priority", "team", "assignee", "target_min", "elapsed_min",
                                  "remaining_min", "percent", "due_at", "calendar"]))
        written.append(write_csv(out / "workload.csv", workload(results)))
        for by in ("team", "priority", "tier", "week"):
            written.append(write_csv(out / f"attainment_{by}.csv", attainment(results, by)))
    if "json" in fmts:
        doc = {
            "generated_by": f"sla-calc {__version__}", "now": iso(now), "sources": sources, "shape": data.shape,
            "policy": {"name": policy.name, "retarget": policy.retarget, "reopen": policy.reopen},
            "summary": summary(results), "attainment": {b: attainment(results, b) for b in ("team", "priority", "tier", "week")},
            "breaches": breach_list(results), "at_risk": forecast(results, args.horizon), "workload": workload(results),
            "tickets": [r.as_dict(with_trace=args.trace) for r in results], "warnings": data.warnings,
        }
        written.append(write_json(out / "report.json", doc))
    if "html" in fmts:
        page = build_dashboard(results, calendars, policy, now, args.horizon, sources, args.goal)
        p = out / "dashboard.html"
        p.write_text(page, encoding="utf-8")
        written.append(p)
    s = summary(results)
    print(f"as of {iso(now)}: {s['tickets']} tickets, {s['open']} open")
    for m in METRICS:
        x = s[m]
        print(f"  {m:<15} met {x['met']:>4}  breached {x['breached']:>4}  at risk {x['at_risk']:>3}  "
              f"paused {x['paused']:>3}  attainment {x['pct'] if x['pct'] is not None else 'n/a'}%")
    for w in written:
        print(f"wrote {Path(args.out) / w.name}")
    return 0


def cmd_explain(args) -> int:
    policy, calendars, data, now = _setup(args)
    eng = Engine(policy, calendars)
    t = next((x for x in data.tickets if x.id == args.ticket), None)
    if t is None:
        print(f"ticket {args.ticket!r} not found", file=sys.stderr)
        return 2
    r = eng.evaluate_ticket(t, data.events_for(t.id), now)
    metrics = [args.metric] if args.metric else list(METRICS)
    for m in metrics:
        print("\n".join(explain_lines(r, m, calendars[r.metrics[m].calendar])))
        print()
    return 0


def cmd_generate(args) -> int:
    out = Path(args.out)
    now = _now(args.now, DEFAULT_NOW)
    data = generate(args.seed, args.tickets, now, traps=not args.no_traps)
    files = write_dataset(data, out, args.shape)
    for name in ("calendars.toml", "policy.toml"):
        (out / name).write_text(default_text(name), encoding="utf-8")
    cal_raw, pol_raw = read_toml(None, "calendars.toml"), read_toml(None, "policy.toml")
    sim = Simulator(cal_raw, pol_raw)
    truth = {}
    for t in data.tickets:
        res = sim.run_ticket(t, data.events_for(t.id), now)
        truth[t.id] = {m: {**v, "due_at": iso(v["due_at"])} for m, v in res.items()}
    write_json(out / "truth.json", {
        "note": "Synthetic data. Ground truth from the minute-by-minute simulator, not from the interval engine.",
        "seed": args.seed, "now": iso(now), "policy": {"retarget": pol_raw["policy"]["retarget"], "reopen": pol_raw["policy"]["reopen"]},
        "traps": TRAPS, "tickets": truth,
    })
    print(f"generated {len(data.tickets)} tickets (seed {args.seed}, shape {args.shape}), now {iso(now)}")
    for f in [*files, out / "calendars.toml", out / "policy.toml", out / "truth.json"]:
        print(f"wrote {Path(args.out) / f.name}")
    return 0


def cmd_eval(args) -> int:
    rows = run_eval(tuple(args.seeds), args.tickets)
    print(eval_table(rows))
    bad = [r for r in rows if not r.ok]
    for r in bad:
        for m in r.mismatches:
            print(f"  mismatch seed {r.seed}: {m}")
    if args.json:
        write_json(Path(args.json), [r.as_dict() for r in rows])
    print("ALL AGREE" if not bad else f"{len(bad)} run(s) disagree")
    return 0 if not bad else 1


def cmd_detect(args) -> int:
    mapping = load_mapping(args.mapping)
    tp, ep = Path(args.tickets), Path(args.events) if args.events else None
    shape = mapping.shape if mapping.shape != "auto" else detect_shape(tp, ep)
    print(f"shape: {shape}")
    trows = read_rows(tp)
    if trows:
        print("ticket columns:")
        for k, v in detect_columns(list(trows[0].keys()), TICKET_ALIASES, mapping.tickets).items():
            print(f"  {k:<10} <- {v}")
    erows = read_rows(ep) if ep else []
    if erows:
        print("event columns:")
        for k, v in detect_columns(list(erows[0].keys()), EVENT_ALIASES, mapping.events).items():
            print(f"  {k:<10} <- {v}")
    return 0


def cmd_init(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in DEFAULT_FILES:
        p = out / name
        if p.exists() and not args.force:
            print(f"skip {Path(args.out) / name} (exists; use --force)")
            continue
        p.write_text(default_text(name), encoding="utf-8")
        print(f"wrote {Path(args.out) / name}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sla-calc", description="Offline support-ticket SLA engine in business time.")
    ap.add_argument("--version", action="version", version=f"sla-calc {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("report", help="compute SLA status and write CSV, JSON and an HTML dashboard")
    _inputs(p)
    p.add_argument("--out", default="out", help="output folder (default: out)")
    p.add_argument("--format", default="csv,json,html", help="comma list of csv, json, html")
    p.add_argument("--horizon", type=float, default=8.0, help="at-risk forecast window in business hours (default 8)")
    p.add_argument("--goal", type=float, default=90.0, help="attainment goal shown on the dashboard (default 90)")
    p.add_argument("--trace", action="store_true", help="include per-interval traces in report.json")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("explain", help="print the interval trace for one ticket")
    _inputs(p)
    p.add_argument("--ticket", required=True)
    p.add_argument("--metric", choices=METRICS)
    p.set_defaults(fn=cmd_explain)

    p = sub.add_parser("generate", help="write synthetic tickets, events, configs and brute-force ground truth")
    p.add_argument("--out", default="sample", help="output folder (default: sample)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--tickets", type=int, default=150)
    p.add_argument("--shape", choices=["flat", "nested", "audit"], default="flat")
    p.add_argument("--now", help="as-of instant for the ground truth (default 2026-12-14T15:00Z)")
    p.add_argument("--no-traps", action="store_true", help="leave out the hand-built trap tickets")
    p.set_defaults(fn=cmd_generate)

    p = sub.add_parser("eval", help="engine vs brute-force agreement on generated data")
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    p.add_argument("--tickets", type=int, default=150)
    p.add_argument("--json", help="also write the table as JSON here")
    p.set_defaults(fn=cmd_eval)

    p = sub.add_parser("detect", help="show the detected export shape and column mapping")
    p.add_argument("--tickets", required=True)
    p.add_argument("--events")
    p.add_argument("--mapping")
    p.set_defaults(fn=cmd_detect)

    p = sub.add_parser("init", help="write editable calendars, policy and mapping TOML")
    p.add_argument("--out", default=".")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (LoadError, CalendarError, PolicyError, ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
