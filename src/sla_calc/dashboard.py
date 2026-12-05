"""Self-contained HTML dashboard (frosted-glass look, light and dark, no external requests)."""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta

from .calendar import Calendar
from .engine import TicketResult
from .models import iso
from .policy import METRICS
from .reports import attainment, breach_list, forecast, summary, workload

MAX_TIMELINES = 400
MAX_TRACE = 120
SEV_RANK = {"breached": 0, "at_risk": 1, "paused": 2, "running": 3, "met": 4, "n/a": 5}


def _x(t: datetime, t0: datetime, span: float, width: float) -> float:
    return round((t - t0).total_seconds() / span * width, 1)

STEPS_H = (1, 2, 3, 6, 12, 24, 48, 168, 336, 720)


def _ticks(t0: datetime, end: datetime, cal: Calendar) -> list[datetime]:
    """Round local times (whole hours or local midnights) giving about 4 to 8 ticks."""
    hours = (end - t0).total_seconds() / 3600
    step = next((h for h in STEPS_H if hours / h <= 8), STEPS_H[-1])
    local = t0.astimezone(cal.tz).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    local = local.replace(hour=0) if step >= 24 else local.replace(hour=local.hour - local.hour % step)
    out = []
    while len(out) < 40:
        local += timedelta(hours=step)
        t = local.replace(tzinfo=cal.tz).astimezone(t0.tzinfo)
        if t >= end:
            break
        if t > t0:
            out.append(t)
    return out


def timeline_svg(r: TicketResult, cal: Calendar) -> str:
    """Business (counted) vs outside hours vs paused vs closed, with event marks and metric windows."""
    t0 = r.ticket.created
    last_live = max((s.end for s in r.timeline if s.kind != "closed"), default=r.now)
    end = r.now if r.state != "closed" else min(r.now, last_live + max(timedelta(hours=2), (last_live - t0) * 0.06))
    if end <= t0:
        end = t0 + timedelta(hours=1)
    span = (end - t0).total_seconds()
    left, width = 110, 860
    rows = []
    track_y = 26
    rows.append(f'<text x="0" y="{track_y + 13}" class="tl-lbl">ticket clock</text>')
    rows.append(f'<rect x="{left}" y="{track_y}" width="{width}" height="18" class="seg-outside_hours">'
                '<title>outside business hours</title></rect>')
    for s in r.timeline:
        if s.start >= end:
            break
        if s.kind == "outside_hours":
            continue
        x1, x2 = _x(s.start, t0, span, width), _x(min(s.end, end), t0, span, width)
        w = max(x2 - x1, 0.4)
        title = "" if s.kind == "counted" else f"<title>{s.kind}: {iso(s.start)} to {iso(min(s.end, end))}</title>"
        rows.append(f'<rect x="{left + x1}" y="{track_y}" width="{w:.1f}" height="18" class="seg-{s.kind}">{title}</rect>')
    # Event marks
    mark_y = track_y + 34
    rows.append(f'<text x="0" y="{mark_y + 4}" class="tl-lbl">events</text>')
    for at, kind, label in r.marks:
        if at > end:
            continue
        x = left + _x(at, t0, span, width)
        tip = f"<title>{html.escape(label)} at {iso(at)}</title>"
        if kind == "reply":
            rows.append(f'<circle cx="{x}" cy="{mark_y}" r="5" class="mk-reply">{tip}</circle>')
        elif kind == "customer":
            rows.append(f'<rect x="{x - 4}" y="{mark_y - 4}" width="8" height="8" class="mk-customer">{tip}</rect>')
        elif kind == "note":
            rows.append(f'<circle cx="{x}" cy="{mark_y}" r="4" class="mk-note">{tip}</circle>')
        else:
            rows.append(f'<path d="M{x} {mark_y - 6} L{x + 6} {mark_y} L{x} {mark_y + 6} L{x - 6} {mark_y} Z" '
                        f'class="mk-{kind}">{tip}</path>')
    # Metric windows
    y = mark_y + 22
    for m in METRICS:
        x = r.metrics[m]
        rows.append(f'<text x="0" y="{y + 8}" class="tl-lbl">{m.replace("_", " ")}</text>')
        if x.window_start is not None:
            stop = x.stop or (r.now if r.state != "closed" else end)
            a, b = _x(x.window_start, t0, span, width), _x(min(stop, end), t0, span, width)
            rows.append(f'<rect x="{left + a}" y="{y + 2}" width="{max(b - a, 1.5):.1f}" height="8" rx="4" '
                        f'class="win-{x.status}"><title>{m}: {x.status}, {x.elapsed} of {x.target} business min'
                        f'</title></rect>')
            if x.due_at is not None and x.due_at <= end:
                d = left + _x(x.due_at, t0, span, width)
                rows.append(f'<line x1="{d}" x2="{d}" y1="{y - 2}" y2="{y + 14}" class="due"><title>due {iso(x.due_at)}'
                            f'</title></line>')
        else:
            rows.append(f'<text x="{left}" y="{y + 9}" class="tl-na">no clock ({html.escape(x.note or x.status)})</text>')
        y += 22
    # Axis: ticks on round local times of the ticket's calendar
    for t in _ticks(t0, end, cal):
        x = left + _x(t, t0, span, width)
        lt = t.astimezone(cal.tz)
        label = f"{lt:%a %b %d}" if (lt.hour, lt.minute) == (0, 0) else f"{lt:%H:%M}"
        rows.append(f'<line x1="{x}" x2="{x}" y1="{track_y - 6}" y2="{y}" class="grid"/>')
        rows.append(f'<text x="{x}" y="{y + 14}" text-anchor="middle" class="tl-axis">{label}</text>')
    h = y + 22
    return (f'<svg viewBox="0 0 {left + width + 10} {h}" role="img" class="tl" '
            f'aria-label="Timeline for {html.escape(r.ticket.id)}">{"".join(rows)}</svg>')


def _pick_timelines(results: list[TicketResult]) -> list[TicketResult]:
    ranked = sorted(results, key=lambda r: (SEV_RANK.get(r.overall, 9), -r.ticket.created.timestamp()))
    return ranked[:MAX_TIMELINES]


def build_dashboard(results: list[TicketResult], calendars: dict[str, Calendar], policy, now: datetime,
                    horizon_hours: float, sources: list[str], goal: float = 90.0, title: str = "SLA Desk") -> str:
    tl = {}
    tickets = []
    for r in _pick_timelines(results):
        cal = calendars[policy.calendar_name(r.ticket.team, r.priority)]
        tl[r.ticket.id] = timeline_svg(r, cal)
        tickets.append({"id": r.ticket.id, "overall": r.overall, "priority": r.priority, "team": r.ticket.team,
                        "tier": r.ticket.tier, "assignee": r.assignee, "status": r.status,
                        "metrics": {m: r.metrics[m].as_dict(with_trace=(m == "resolution")) for m in METRICS},
                        "calendar": policy.calendar_name(r.ticket.team, r.priority)})
    for t in tickets:
        tr = t["metrics"]["resolution"]["trace"]
        if len(tr) > MAX_TRACE:
            t["metrics"]["resolution"]["trace"] = [*tr[:MAX_TRACE // 2], {"kind": "gap", "start": "", "end": "", "minutes": len(tr) - MAX_TRACE}, *tr[-MAX_TRACE // 2:]]
    data = {
        "now": iso(now), "horizon": horizon_hours, "goal": goal, "sources": sources, "policy": policy.name,
        "retarget": policy.retarget, "reopen": policy.reopen, "summary": summary(results),
        "by": {k: attainment(results, k) for k in ("priority", "team", "tier", "week")},
        "breaches": breach_list(results), "forecast": forecast(results, horizon_hours), "workload": workload(results),
        "tickets": tickets, "calendars": {k: v.describe() for k, v in calendars.items()},
    }
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    svgs = "\n".join(f'<template id="tl-{html.escape(k, quote=True)}">{v}</template>' for k, v in tl.items())
    return (_PAGE.replace("__TITLE__", html.escape(title)).replace("__DATA__", blob).replace("__SVGS__", svgs))


_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  --wall: #cdb9a3; --wall-2: #e9ddcf; --wood: #6b4a33; --wood-2: #8a6447; --floor: #b89a80; --glow: #fff6e6; --leaf: #6f7f52; --sofa-1: #4a3a30; --sofa-2: #2c221c;
  --ink: #2a2019; --ink-2: rgba(42, 32, 25, .66); --ink-3: rgba(42, 32, 25, .40);
  --glass: rgba(255, 250, 244, .20); --glass-edge: rgba(255, 255, 255, .55); --card: rgba(255, 252, 248, .52); --card-hi: rgba(255, 255, 255, .78); --solidcard: rgba(255, 252, 248, .86);
  --shadow: rgba(70, 40, 20, .22);
  --me: #e2583a; --good: #1f8a66; --good-bg: rgba(31, 154, 114, .14); --bad: #c0412a; --bad-bg: rgba(226, 88, 58, .14); --warn: #9a5f0e; --warn-bg: rgba(200, 130, 20, .15);
  --pause: #c98a1e; --closed: #6d5f55; --off: rgba(42, 32, 25, .12);
  --solid: #2a2019; --solid-fg: #fbf5ee; --orb-hi: #fff; --orb-lo: #3f6532;
  --f-ui: system-ui, -apple-system, sans-serif; --f-num: ui-monospace, monospace;
  --r-lg: 28px; --r-md: 18px; --r-pill: 999px; color-scheme: light;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .40);
  --glass: rgba(34, 24, 18, .32); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .55); --card-hi: rgba(70, 54, 42, .75); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --pause: #f0b45a; --closed: #8d7f74; --off: rgba(246, 236, 226, .10);
  --solid: #f6ece2; --solid-fg: #2a2019; color-scheme: dark } }
:root[data-theme="dark"] {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .40);
  --glass: rgba(34, 24, 18, .32); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .55); --card-hi: rgba(70, 54, 42, .75); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --pause: #f0b45a; --closed: #8d7f74; --off: rgba(246, 236, 226, .10);
  --solid: #f6ece2; --solid-fg: #2a2019; color-scheme: dark }
* { box-sizing: border-box }
html, body { min-height: 100%; margin: 0 }
body { background: var(--wall); color: var(--ink); font-family: var(--f-ui); font-size: 14px; line-height: 1.5; -webkit-font-smoothing: antialiased }
.num { font-family: var(--f-num); font-variant-numeric: tabular-nums; letter-spacing: -.02em }
.room { position: fixed; inset: 0; z-index: 0; overflow: hidden;
  background: radial-gradient(60% 50% at 78% 18%, var(--glow), transparent 70%), linear-gradient(180deg, var(--wall-2) 0%, var(--wall) 62%, var(--floor) 62.2%, var(--floor) 100%) }
.room i { position: absolute; display: block }
.room .panel { left: 0; top: 0; width: 13%; height: 70%; background: repeating-linear-gradient(90deg, var(--wood) 0 18px, var(--wood-2) 18px 22px) }
.room .shelf { right: 6%; top: 8%; width: 30%; height: 46%; border-radius: 6px; background: linear-gradient(180deg, var(--wood-2), var(--wood)); box-shadow: inset 0 -14px 0 rgba(0,0,0,.18) }
.room .window { right: 9%; top: 11%; width: 24%; height: 34%; border-radius: 4px; background: linear-gradient(160deg, var(--glow), var(--wall-2)); opacity: .9 }
.room .sofa { left: -4%; bottom: 8%; width: 34%; height: 22%; border-radius: 40px 40px 12px 12px; background: linear-gradient(180deg, var(--sofa-1), var(--sofa-2)) }
.room .plant { right: 2%; bottom: 14%; width: 120px; height: 240px; border-radius: 60px 60px 20px 20px; background: radial-gradient(ellipse at 50% 30%, var(--leaf), transparent 70%) }
.room .table { left: 40%; bottom: 4%; width: 26%; height: 9%; border-radius: 50%; background: radial-gradient(ellipse, var(--wood-2), var(--wood) 70%, transparent 72%) }
/* Subject object: a wall clock instead of the lamp */
.room .clock { left: 22%; top: 12%; width: 150px; height: 150px; border-radius: 50%; background: radial-gradient(circle, var(--glow) 0 58%, var(--wood-2) 60% 66%, var(--wood) 67% 70%, transparent 71%) }
.room .clock::before, .room .clock::after { content: ""; position: absolute; left: 50%; top: 50%; background: var(--wood); border-radius: 3px; transform-origin: 50% 100% }
.room .clock::before { width: 6px; height: 40px; margin: -40px 0 0 -3px; transform: rotate(-60deg) }
.room .clock::after { width: 4px; height: 55px; margin: -55px 0 0 -2px; transform: rotate(40deg) }
.glass { background: var(--glass); -webkit-backdrop-filter: blur(26px) saturate(150%); backdrop-filter: blur(26px) saturate(150%);
  border: 1px solid var(--glass-edge); box-shadow: inset 0 1px 0 var(--glass-edge), 0 24px 60px -20px var(--shadow) }
.card { background: var(--card); border: 1px solid var(--glass-edge); border-radius: var(--r-md); box-shadow: inset 0 1px 0 var(--glass-edge); transition: transform .25s cubic-bezier(.2,.8,.2,1), background .25s }
.card.lift:hover { transform: translateY(-4px); background: var(--card-hi) }
.card.solid-read { background: var(--solidcard) }
.app { position: relative; z-index: 1; max-width: 1180px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; padding: 18px 16px 110px }
.bar { display: flex; align-items: center; gap: 12px; padding: 7px 8px; border-radius: var(--r-pill) }
.who { display: flex; align-items: center; gap: 10px; font-weight: 600; font-size: 13px; white-space: nowrap }
.who b { width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; background: var(--solid); color: var(--solid-fg); font-size: 11px; letter-spacing: .04em }
.mid { flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; max-width: 460px; margin: 0 auto; padding: 7px 14px; border-radius: var(--r-pill); background: var(--card); font-size: 13px; color: var(--ink-2); overflow: hidden; white-space: nowrap; text-overflow: ellipsis }
.mid .orb { flex: none; width: 14px; height: 14px; border-radius: 50%; background: radial-gradient(circle at 35% 35%, var(--orb-hi), var(--me) 55%, var(--orb-lo)) }
.chip { font: inherit; font-size: 12px; padding: 6px 12px; border-radius: var(--r-pill); background: var(--card); white-space: nowrap; color: var(--ink-2); border: 0 }
button.chip { cursor: pointer }
.stage { border-radius: var(--r-lg); padding: clamp(18px, 3vw, 30px); min-height: 60vh }
.head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px; margin-bottom: 20px }
h1 { margin: 0; font-family: ui-serif, serif; font-size: clamp(24px, 3.4vw, 32px); font-weight: 600; letter-spacing: -.02em }
.sub { margin: 4px 0 0; color: var(--ink-2); max-width: 70ch }
.tag { font-family: var(--f-num); font-size: 11px; padding: 7px 12px; border-radius: var(--r-pill); background: var(--solid); color: var(--solid-fg); white-space: nowrap }
.view { animation: unfrost .45s cubic-bezier(.2,.8,.2,1) both; display: flex; flex-direction: column; gap: 14px }
@keyframes unfrost { from { filter: blur(14px); opacity: .25; transform: scale(.985) } to { filter: none; opacity: 1; transform: none } }
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px }
.tile { padding: 16px 18px; display: flex; flex-direction: column; gap: 6px; min-width: 0 }
.tile .lbl { font-size: 12px; color: var(--ink-2); display: flex; align-items: center; gap: 6px; font-family: var(--f-num); text-transform: uppercase; letter-spacing: .04em }
.tile .big { font-size: 30px; font-weight: 500 }
.tile .big small { font-size: 16px; opacity: .55 }
.tile.solid { background: var(--solid); color: var(--solid-fg); border-color: transparent }
.tile.solid .lbl, .tile.solid .note { color: inherit; opacity: .8 }
.note { font-size: 12px; color: var(--ink-2) }
.tile .pill { white-space: normal; width: auto }
.pill { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: var(--r-pill); width: fit-content; white-space: nowrap }
.pill.good, .pill.met { background: var(--good-bg); color: var(--good) }
.pill.bad, .pill.breached { background: var(--bad-bg); color: var(--bad) }
.pill.warn, .pill.at_risk, .pill.paused { background: var(--warn-bg); color: var(--warn) }
.pill.flat, .pill.running, .pill.n\/a { background: var(--card); color: var(--ink-2) }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 14px }
.panel-card { padding: 18px 20px; min-width: 0 }
.panel-card h2 { margin: 0 0 8px; font-size: 15px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.panel-card p { margin: 0 0 10px; max-width: 72ch }
.row-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 14px }
.row-head h2 { margin: 0 }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--ink-2); flex-wrap: wrap }
.legend span { display: inline-flex; align-items: center; gap: 6px }
.legend .sw { width: 14px; height: 8px; border-radius: 3px; background: var(--c) }
.legend .tk { width: 2px; height: 12px; border-radius: 1px; background: var(--ink) }
.fc { display: grid; grid-template-columns: minmax(110px, 200px) minmax(0, 1fr) auto; column-gap: 14px; row-gap: 4px; align-items: center }
.fc .row { display: contents }
.fc .name { font-size: 13px; padding: 4px 0; min-width: 0 }
.fc .name small { display: block; font-size: 11px; color: var(--ink-3) }
.fc .row:hover .name, .fc .row:focus-visible .name { color: var(--me) }
.fc .row:focus-visible { outline: none }
.ftrack { position: relative; height: 26px; border-radius: 6px }
.fc .row:hover .ftrack, .fc .row:focus-visible .ftrack { background: var(--card) }
.ftrack::before { content: ""; position: absolute; inset: 11px 0 auto; height: 4px; background: var(--ink-3); opacity: .25; border-radius: 4px }
.ftrack .fill { position: absolute; left: 0; top: 7px; height: 12px; border-radius: 0 4px 4px 0; background: var(--c) }
.ftrack .base { position: absolute; top: 2px; width: 3px; height: 22px; margin-left: -1.5px; border-radius: 2px; background: var(--ink); box-shadow: 0 0 0 2px var(--card-hi) }
.fc .val { font-size: 12px; white-space: nowrap; text-align: right }
.axis { position: relative; height: 16px; font-size: 10.5px; color: var(--ink-3); margin-top: 4px }
.axis span { position: absolute; transform: translateX(-50%) }
table { width: 100%; border-collapse: collapse; font-size: 13px }
th { text-align: left; font-weight: 500; color: var(--ink-2); font-size: 12px; padding: 0 10px 10px; white-space: nowrap }
td { padding: 8px 10px; border-top: 1px solid var(--glass-edge); vertical-align: top }
tbody tr:hover td { background: var(--card) }
td.n, th.n { text-align: right; white-space: nowrap }
.scroll { overflow-x: auto }
.scroll table { min-width: 560px }
.hint { font-size: 11.5px; color: var(--ink-3); margin-top: 12px }
.steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 8px; max-width: 74ch }
a.tid { color: var(--me); text-decoration: none; font-family: var(--f-num); cursor: pointer }
a.tid:hover { text-decoration: underline }
select, input[type=search] { font: inherit; color: var(--ink); background: var(--card-hi); border: 1px solid var(--glass-edge); border-radius: var(--r-pill); padding: 7px 12px; max-width: 100% }
.controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center }
.tl { width: 100%; height: auto; display: block }
.tl text { font-family: var(--f-ui) }
.tl-lbl { font-size: 11px; fill: var(--ink-2) }
.tl-axis { font-size: 10px; fill: var(--ink-3); font-family: var(--f-num) }
.tl-na { font-size: 11px; fill: var(--ink-3) }
.tl .grid { stroke: var(--ink-3); stroke-width: .5; opacity: .5 }
.seg-counted { fill: var(--good) }
.seg-outside_hours { fill: var(--off) }
.seg-paused { fill: var(--pause) }
.seg-closed { fill: var(--closed) }
.mk-reply { fill: var(--good); stroke: var(--card-hi); stroke-width: 1.5 }
.mk-customer { fill: var(--me) }
.mk-note { fill: none; stroke: var(--ink-2); stroke-width: 1.5 }
.mk-priority { fill: var(--warn) }
.mk-reopen { fill: var(--bad) }
.win-met { fill: var(--good) } .win-breached { fill: var(--bad) } .win-at_risk, .win-paused { fill: var(--warn) } .win-running, .win-n\/a { fill: var(--ink-3) }
.due { stroke: var(--ink); stroke-width: 2 }
pre.trace { margin: 0; font: 12px/1.6 var(--f-num); overflow-x: auto; white-space: pre }
.trace .c { color: var(--good) } .trace .s { color: var(--ink-3) } .trace .p { color: var(--warn) }
[data-tip], [data-f] { cursor: help }
.i { flex: none; display: inline-grid; place-items: center; width: 15px; height: 15px; border-radius: 50%; font-size: 10px; font-weight: 700; line-height: 1; border: 1px solid currentColor; opacity: .7 }
.i:hover, .i:focus-visible { opacity: 1 }
.tip { position: fixed; z-index: 30; left: 0; top: 0; max-width: min(320px, calc(100vw - 24px)); padding: 11px 13px; border-radius: 14px; background: var(--solid); color: var(--solid-fg); font-size: 12.5px; line-height: 1.5; box-shadow: 0 14px 34px -10px var(--shadow); pointer-events: none; opacity: 0; transform: translateY(4px); transition: opacity .15s, transform .15s }
.tip.on { opacity: 1; transform: none }
.tip .t { display: block; font-weight: 600; margin-bottom: 3px }
.tip .r { display: flex; justify-content: space-between; gap: 14px }
.tip .v { font-family: var(--f-num) }
.tip hr { border: 0; border-top: 1px solid currentColor; opacity: .2; margin: 7px 0 }
.dock { position: fixed; z-index: 5; left: 50%; transform: translateX(-50%); bottom: 16px; display: flex; gap: 4px; padding: 6px; border-radius: var(--r-pill); max-width: calc(100vw - 24px); overflow-x: auto }
.dock button { font: inherit; font-size: 13px; font-weight: 500; color: var(--ink-2); background: transparent; border: 0; padding: 9px 15px; border-radius: var(--r-pill); cursor: pointer; transition: background .2s, color .2s; white-space: nowrap }
.dock button:hover { color: var(--ink) }
.dock button[aria-current="page"] { background: var(--card-hi); color: var(--ink); box-shadow: 0 4px 14px -6px var(--shadow) }
button:focus-visible, [tabindex]:focus-visible, a:focus-visible, select:focus-visible { outline: 2px solid var(--me); outline-offset: 2px }
.empty { color: var(--ink-2); padding: 10px 0 }
@media (prefers-reduced-motion: reduce) { .view { animation: none } .card, .tip { transition: none } }
@media (max-width: 860px) { .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)) } .bar .chip.src { display: none } }
@media (max-width: 520px) { .who span { display: none } .fc { grid-template-columns: minmax(0, 1fr) auto } .fc .name { grid-column: 1 / -1; margin-top: 6px } .tile .big { font-size: 24px } .dock button { padding: 9px 11px; font-size: 12.5px } }
</style></head>
<body>
<div class="room" aria-hidden="true"><i class="panel"></i><i class="shelf"></i><i class="window"></i><i class="clock"></i><i class="sofa"></i><i class="plant"></i><i class="table"></i></div>
<div class="app">
  <header class="bar glass">
    <div class="who" data-tip="who" tabindex="0"><b>SLA</b><span>Support desk</span></div>
    <div class="mid" id="mid"><span class="orb" aria-hidden="true"></span><span id="midtext"></span></div>
    <span class="chip src" data-tip="data" tabindex="0" id="srcchip"></span>
    <button type="button" class="chip" id="theme" aria-label="Switch light or dark">Theme</button>
  </header>
  <main class="stage glass" id="stage"></main>
</div>
<nav class="dock glass" aria-label="Views">
  <button type="button" data-view="overview">Overview</button>
  <button type="button" data-view="breaches">Breaches</button>
  <button type="button" data-view="forecast">At risk</button>
  <button type="button" data-view="workload">Workload</button>
  <button type="button" data-view="timeline">Timeline</button>
  <button type="button" data-view="about">How it works</button>
</nav>
<div class="tip" id="tip" role="tooltip"></div>
__SVGS__
<script id="sla-data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById("sla-data").textContent);
const stage = document.getElementById("stage"), tip = document.getElementById("tip");
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const info = key => `<span class="i" data-tip="${key}" tabindex="0" aria-label="What does this mean?">?</span>`;
const pct = v => v == null ? "n/a" : v.toFixed(1) + "%";
const hm = m => m == null ? "-" : (m >= 60 ? Math.floor(m / 60) + "h " + String(m % 60).padStart(2, "0") + "m" : m + "m");
const pill = s => `<span class="pill ${esc(s)}">${esc(String(s).replace("_", " "))}</span>`;
const S = D.summary;
const TIPS = {
  who: `<span class="t">Who this is for</span>A small support or IT team checking how its tickets track against the SLA policy.`,
  data: `<span class="t">Where the numbers come from</span>Files: ${esc(D.sources.join(", "))}. Status is as of ${esc(D.now)} (UTC). Policy: ${esc(D.policy)}.`,
  attain: `<span class="t">Attainment</span>Clocks that stopped inside the target, divided by all clocks that have stopped (met plus breached). Open clocks are not counted yet.`,
  goal: `<span class="t">Goal tick</span>The dark tick marks a ${D.goal}% attainment goal. Bars past it are meeting the goal.`,
  bm: `<span class="t">Business minutes</span>Only minutes inside the team's calendar count: weekly hours in its own time zone, minus holidays and one-off closures. P1 tickets use a 24x7 calendar.`,
  risk: `<span class="t">At-risk forecast</span>Clocks still running whose remaining business time is ${D.horizon} business hours or less. If nobody acts, these breach inside that window.`,
  paused: `<span class="t">Paused</span>The ticket is waiting on the customer or on hold. The resolution clock does not count while paused.`,
  fr: `<span class="t">First response</span>Time to the first public reply by an agent. Internal notes and automatic replies do not count.`,
  nr: `<span class="t">Next response</span>After the first response, each customer follow-up starts a clock that stops at the next agent reply. The worst cycle is shown.`,
  res: `<span class="t">Resolution</span>Time from creation to solved, skipping paused and closed time. Reopen policy: ${esc(D.reopen)}.`,
  median: `<span class="t">Median first response</span>Middle value of business minutes to first response, over the tickets this person answered first.`
};
const colorOf = (v, goal) => v == null ? "var(--ink-3)" : v >= goal ? "var(--good)" : v >= goal - 15 ? "var(--warn)" : "var(--me)";
const NAMES = {first_response: "First response", next_response: "Next response", resolution: "Resolution"};
const MKEY = {first_response: "fr", next_response: "nr", resolution: "res"};

function bars(rows, key, metric) {
  const shown = rows.filter(r => r[metric + "_pct"] != null);
  if (!shown.length) return `<p class="empty">No stopped clocks yet.</p>`;
  return `<div class="fc">${shown.map((r, i) => { const v = r[metric + "_pct"]; return `<div class="row" data-f="${key}|${metric}|${i}" tabindex="0" aria-label="${esc(r[key])}: ${pct(v)}">
    <div class="name">${esc(r[key])}<small>${r[metric + "_met"] + r[metric + "_breached"]} stopped, ${r[metric + "_open"]} open</small></div>
    <div class="ftrack"><i class="fill" style="width:${v}%;--c:${colorOf(v, D.goal)}"></i><i class="base" style="left:${D.goal}%"></i></div>
    <div class="val num">${pct(v)}</div></div>`; }).join("")}
    <div></div><div class="axis">${[0, 25, 50, 75, 100].map(t => `<span class="num" style="left:${t}%">${t}%</span>`).join("")}</div><div></div></div>`;
}
function rowTip(spec) {
  const [key, metric, i] = spec.split("|");
  const r = D.by[key].filter(x => x[metric + "_pct"] != null)[+i];
  if (!r) return "";
  return `<span class="t">${esc(r[key])}: ${NAMES[metric]}</span><div class="r"><span>Met</span><span class="v">${r[metric + "_met"]}</span></div>
    <div class="r"><span>Breached</span><span class="v">${r[metric + "_breached"]}</span></div><div class="r"><span>Still open</span><span class="v">${r[metric + "_open"]}</span></div><hr>
    <div class="r"><span>Attainment</span><span class="v">${pct(r[metric + "_pct"])}</span></div><div class="r"><span>Goal</span><span class="v">${D.goal}%</span></div>`;
}
function tile(label, metric, solid) {
  const m = S[metric];
  return `<div class="card lift tile${solid ? " solid" : ""}"><span class="lbl">${label} ${info(MKEY[metric])}</span><span class="big num">${pct(m.pct)}</span>
    <span class="note">${m.met} met, ${m.breached} breached${m.at_risk ? ", " + m.at_risk + " at risk" : ""}</span></div>`;
}
let groupBy = "priority", metricSel = "resolution";
function overview() {
  const openBreach = D.breaches.filter(b => b.still_open).length;
  return `<div class="head"><div><h1>SLA attainment, ${esc(D.now.slice(0, 10))}</h1>
    <p class="sub">${S.tickets} tickets, ${S.open} still open. Times are business minutes on each team's calendar ${info("bm")}. Policy re-targets priority changes ${esc(D.retarget.replace("_", " "))}.</p></div>
    <span class="tag">as of ${esc(D.now)}</span></div>
  <div class="tiles">${tile("First response", "first_response", true)}${tile("Next response", "next_response")}${tile("Resolution", "resolution")}
    <div class="card lift tile"><span class="lbl">At risk ${info("risk")}</span><span class="big num">${D.forecast.length}</span>
    <span class="pill ${openBreach ? "bad" : "good"}">${openBreach} open ticket clocks already breached</span></div></div>
  <section class="card panel-card"><div class="row-head"><h2>Attainment ${info("attain")}</h2>
    <div class="controls"><select id="gb" aria-label="Group by">${["priority", "team", "tier", "week"].map(k => `<option ${k === groupBy ? "selected" : ""}>${k}</option>`).join("")}</select>
    <select id="ms" aria-label="Metric">${Object.keys(NAMES).map(k => `<option value="${k}" ${k === metricSel ? "selected" : ""}>${NAMES[k]}</option>`).join("")}</select></div></div>
    <div class="legend" style="margin-bottom:10px"><span><i class="sw" style="--c:var(--good)"></i>At or above goal</span><span><i class="sw" style="--c:var(--warn)"></i>Within 15 points</span><span><i class="sw" style="--c:var(--me)"></i>Below</span><span><i class="tk"></i>Goal ${D.goal}% ${info("goal")}</span></div>
    <div id="barsbox">${bars(D.by[groupBy], groupBy, metricSel)}</div><p class="hint">Hover or tap a row for counts.</p></section>`;
}
function table(rows, cols, empty) {
  if (!rows.length) return `<p class="empty">${empty}</p>`;
  return `<div class="scroll"><table><thead><tr>${cols.map(c => `<th class="${c[2] || ""}">${c[1]}</th>`).join("")}</tr></thead><tbody>
    ${rows.map(r => `<tr>${cols.map(c => `<td class="${c[2] || ""}">${c[3] ? c[3](r[c[0]], r) : esc(r[c[0]])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
const tidCell = v => D.tickets.some(t => t.id === v) ? `<a class="tid" data-go="${esc(v)}" tabindex="0">${esc(v)}</a>` : `<span class="num">${esc(v)}</span>`;
let breachFilter = "";
function breaches() {
  const rows = D.breaches.filter(b => !breachFilter || JSON.stringify(b).toLowerCase().includes(breachFilter));
  return `<div class="head"><div><h1>Breaches</h1><p class="sub">Every clock that ran past its target. Breached at is the moment the target ran out.</p></div><span class="tag">${D.breaches.length} breached clocks</span></div>
  <section class="card panel-card solid-read"><div class="row-head"><h2>Breach list</h2><input type="search" id="bf" placeholder="Filter (team, agent, metric)" value="${esc(breachFilter)}" aria-label="Filter breaches"></div>
  ${table(rows.slice(0, 500), [["ticket", "Ticket", "", tidCell], ["metric", "Metric", "", v => esc(NAMES[v])], ["priority", "Prio"], ["team", "Team"], ["assignee", "Assignee"],
    ["target_min", "Target", "n num", hm], ["elapsed_min", "Elapsed", "n num", hm], ["over_by_min", "Over by", "n num", hm], ["breached_at", "Breached at (UTC)", "num"],
    ["still_open", "Open", "", v => v ? pill("breached") : ""]], "No breaches.")}
  ${rows.length > 500 ? `<p class="hint">Showing 500 of ${rows.length}. The CSV export has all of them.</p>` : ""}</section>`;
}
function forecastView() {
  return `<div class="head"><div><h1>At risk in the next ${D.horizon} business hours</h1><p class="sub">Running clocks that will breach inside the window if nobody replies or resolves. Paused clocks are left out until they resume.</p></div><span class="tag">${D.forecast.length} clocks</span></div>
  <section class="card panel-card solid-read"><h2>Forecast ${info("risk")}</h2>
  ${table(D.forecast, [["ticket", "Ticket", "", tidCell], ["metric", "Metric", "", v => esc(NAMES[v])], ["priority", "Prio"], ["team", "Team"], ["assignee", "Assignee"],
    ["remaining_min", "Left", "n num", hm], ["percent", "Used", "n num", v => pct(v)], ["due_at", "Due (UTC)", "num"], ["calendar", "Calendar"]], "Nothing breaches inside the window.")}</section>`;
}
function workloadView() {
  return `<div class="head"><div><h1>Agent workload</h1><p class="sub">Open and closed tickets by current assignee, and median business time to first response by the agent who sent it.</p></div></div>
  <section class="card panel-card solid-read"><h2>By agent ${info("median")}</h2>
  ${table(D.workload, [["assignee", "Agent"], ["open", "Open", "n num"], ["closed", "Closed", "n num"], ["with_breach", "With a breach", "n num"], ["at_risk", "At risk", "n num"],
    ["first_responses", "First replies", "n num"], ["median_first_response_min", "Median first reply", "n num", v => hm(v == null ? null : Math.round(v))]], "No tickets.")}</section>`;
}
let current = "overview", tlId = D.tickets.length ? D.tickets[0].id : null;
function traceHTML(m) {
  if (!m.trace || !m.trace.length) return `<span class="s">no intervals</span>`;
  let run = 0;
  return m.trace.map(s => { if (s.kind === "counted") { run += s.minutes; return `<span class="c">+ ${s.start} to ${s.end}  counted ${String(s.minutes).padStart(5)} min (total ${run})</span>`; }
    if (s.kind === "paused" || s.kind === "closed") return `<span class="p">- ${s.start} to ${s.end}  skipped, ticket ${s.kind} (${s.minutes} business min)</span>`;
    if (s.kind === "gap") return `<span class="s">  ... ${s.minutes} more intervals (see sla-calc explain) ...</span>`;
    if (s.kind === "before_window") return `<span class="s">. ${s.start} to ${s.end}  before the window (re-target or reopen)</span>`;
    return `<span class="s">. ${s.start} to ${s.end}  outside business hours</span>`; }).join("\n");
}
function timeline() {
  if (!tlId) return `<p class="empty">No tickets.</p>`;
  const t = D.tickets.find(x => x.id === tlId) || D.tickets[0];
  const tpl = document.getElementById("tl-" + t.id);
  return `<div class="head"><div><h1>Ticket ${esc(t.id)}</h1><p class="sub">${esc(t.team)} team, ${esc(t.tier)} tier, ${esc(t.priority)}, calendar <b>${esc(t.calendar)}</b>, assigned to ${esc(t.assignee || "nobody")}. Axis in the calendar's local time.</p></div>
    <div class="controls"><select id="tsel" aria-label="Ticket">${D.tickets.map(x => `<option value="${esc(x.id)}" ${x.id === t.id ? "selected" : ""}>${esc(x.id)} (${esc(x.overall.replace("_", " "))})</option>`).join("")}</select></div></div>
  <section class="card panel-card solid-read"><div class="row-head"><h2>Timeline</h2><div class="legend"><span><i class="sw" style="--c:var(--good)"></i>Business time</span><span><i class="sw" style="--c:var(--off)"></i>Outside hours</span><span><i class="sw" style="--c:var(--pause)"></i>Paused</span><span><i class="sw" style="--c:var(--closed)"></i>Closed</span><span><i class="tk"></i>Due</span></div></div>
    ${tpl ? tpl.innerHTML : ""}<p class="hint">Circles are agent replies, squares customer replies, rings internal notes, diamonds priority changes and reopens. Hover a shape for its time.</p></section>
  <div class="grid2">${Object.keys(NAMES).map(k => { const m = t.metrics[k]; return `<section class="card panel-card"><h2>${NAMES[k]} ${info(MKEY[k])} ${pill(m.status)}</h2>
    <p class="num">${m.target_min == null ? "no target" : hm(m.elapsed_min) + " of " + hm(m.target_min) + " (" + pct(m.percent) + ")"}${m.due_at ? "<br>due " + esc(m.due_at) : ""}</p>${m.note ? `<p class="note">${esc(m.note)}</p>` : ""}</section>`; }).join("")}</div>
  <section class="card panel-card solid-read"><h2>Explain trace, resolution</h2><pre class="trace">${traceHTML(t.metrics.resolution)}</pre></section>`;
}
function about() {
  return `<div class="head"><div><h1>How the clock works</h1><p class="sub">The rules this page applies, in order.</p></div></div>
  <div class="grid2"><section class="card panel-card"><h2>Business time</h2><ol class="steps">
    <li>Each team has a calendar: weekly shifts (split and overnight shifts allowed) in its own time zone.</li>
    <li>A minute counts when its local wall-clock time is inside a shift, its local date is not a holiday, and it is not in a one-off closure.</li>
    <li>Daylight saving is handled by local time: a shift loses an hour on the spring-forward night and gains one on the fall-back night.</li>
    <li>P1 tickets use a 24x7 calendar.</li></ol></section>
  <section class="card panel-card"><h2>Clocks</h2><ol class="steps">
    <li>First response stops at the first public agent reply. Notes and auto-replies do not count.</li>
    <li>Next response starts at each customer follow-up and stops at the next agent reply.</li>
    <li>Resolution stops when the ticket is solved or closed. Paused statuses stop it for a while. Reopen: ${esc(D.reopen)}.</li>
    <li>Priority change: re-target ${esc(D.retarget.replace("_", " "))}.</li>
    <li>Status: met, breached, at risk (at least the policy's at-risk share used), paused, or running.</li></ol></section></div>
  <section class="card panel-card solid-read"><h2>Calendars</h2>${table(Object.values(D.calendars), [["name", "Name"], ["timezone", "Zone"], ["always_open", "24x7", "", v => v ? "yes" : ""],
    ["hours", "Hours", "", v => esc(Object.entries(v).filter(e => e[1].length).map(e => e[0] + " " + e[1].join(", ")).join("; "))], ["holiday_rules", "Holidays", "", v => esc(v.join(", "))]], "")}</section>`;
}
const VIEWS = {overview, breaches, forecast: forecastView, workload: workloadView, timeline, about};
function wire() {
  const gb = document.getElementById("gb"), ms = document.getElementById("ms"), bf = document.getElementById("bf"), ts = document.getElementById("tsel");
  if (gb) gb.onchange = () => { groupBy = gb.value; document.getElementById("barsbox").innerHTML = bars(D.by[groupBy], groupBy, metricSel); };
  if (ms) ms.onchange = () => { metricSel = ms.value; document.getElementById("barsbox").innerHTML = bars(D.by[groupBy], groupBy, metricSel); };
  if (bf) bf.oninput = () => { breachFilter = bf.value.toLowerCase(); show("breaches", true); const n = document.getElementById("bf"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); };
  if (ts) ts.onchange = () => { tlId = ts.value; show("timeline", true); };
  stage.querySelectorAll("[data-go]").forEach(a => { const go = () => { tlId = a.dataset.go; show("timeline"); };
    a.addEventListener("click", go); a.addEventListener("keydown", e => { if (e.key === "Enter") go(); }); });
}
const SEL = "[data-tip],[data-f]";
let tipFor = null;
function tipHTML(el) { if (el.dataset.tip) return TIPS[el.dataset.tip] || ""; if (el.dataset.f) return rowTip(el.dataset.f); return ""; }
function showTip(el) {
  const h = tipHTML(el); if (!h) return hideTip();
  tipFor = el; tip.innerHTML = h; tip.classList.add("on");
  const r = (el.classList.contains("row") ? el.querySelector(".ftrack") : el).getBoundingClientRect();
  const t = tip.getBoundingClientRect(), pad = 12;
  let left = Math.max(pad, Math.min(r.left + r.width / 2 - t.width / 2, innerWidth - t.width - pad));
  let top = r.top - t.height - 10; if (top < pad) top = Math.min(r.bottom + 10, innerHeight - t.height - pad);
  tip.style.left = left + "px"; tip.style.top = Math.max(pad, top) + "px";
}
function hideTip() { tipFor = null; tip.classList.remove("on"); }
document.addEventListener("pointerover", e => { if (e.pointerType !== "mouse") return; const el = e.target.closest(SEL); if (el && el !== tipFor) showTip(el); else if (!el && tipFor) hideTip(); });
document.addEventListener("click", e => { const el = e.target.closest(SEL); if (el) { el === tipFor && e.pointerType !== "mouse" ? hideTip() : showTip(el); } else hideTip(); });
document.addEventListener("focusin", e => { const el = e.target.closest(SEL); if (el && e.target === el) showTip(el); });
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", e => { if (e.key === "Escape") hideTip(); });
addEventListener("scroll", hideTip, {passive: true});
function show(name, keep) {
  hideTip(); current = VIEWS[name] ? name : "overview";
  stage.innerHTML = `<div class="view">${VIEWS[current]()}</div>`; wire();
  document.querySelectorAll(".dock button").forEach(b => b.dataset.view === current ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  if (!keep) { try { history.replaceState(null, "", "#" + current); } catch (_) {} scrollTo({top: 0}); }
}
document.getElementById("midtext").textContent = `${S.tickets} tickets, ${D.breaches.length} breached clocks, ${D.forecast.length} at risk`;
document.getElementById("srcchip").textContent = D.sources.join(", ");
document.getElementById("theme").onclick = () => { const r = document.documentElement; const dark = r.dataset.theme ? r.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches; r.dataset.theme = dark ? "light" : "dark"; };
const qp = new URLSearchParams(location.search); if (qp.get("theme")) document.documentElement.dataset.theme = qp.get("theme");
if (qp.get("ticket")) tlId = qp.get("ticket");
document.querySelectorAll(".dock button").forEach(b => b.addEventListener("click", () => show(b.dataset.view)));
addEventListener("hashchange", () => show(location.hash.slice(1), true));
show(location.hash.slice(1), true);
</script>
</body></html>
"""
