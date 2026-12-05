# sla-calc

An offline SLA engine for small support and IT teams. It reads a ticket export and an event log, then works out first response, next response and resolution status in **business time**: each team's own hours, time zone, holidays and closures, with pauses, priority changes and reopens handled the way your policy says.

It runs on the Python standard library alone (`openpyxl` is an optional extra for `.xlsx` input). Nothing leaves your machine: no network calls, and the HTML dashboard loads no fonts, scripts or images from anywhere.

> **All data in this repository is synthetic.** Tickets, teams, people (obviously fake names), holidays and email addresses (`example.com`) are invented by the `generate` command. The engine and the brute-force simulator used to check it were written by the same author, so their agreement shows the two code paths match each other, not that either matches someone else's reading of an SLA contract.

![Overview](docs/overview.png)

| At-risk forecast | Per-ticket timeline (dark theme) |
|---|---|
| ![At risk](docs/at-risk.png) | ![Timeline](docs/timeline-dark.png) |

## Install

```bash
pip install -e .            # runtime: stdlib only
pip install -e ".[xlsx]"    # optional .xlsx input
pip install -e ".[dev]"     # pytest, ruff, tzdata (time zone data on Windows), openpyxl
```

Python 3.11 or newer. On Windows, `zoneinfo` needs the `tzdata` package (included in the `dev` and `tz` extras).

## Quick start

```bash
sla-calc generate --out sample --seed 1 --tickets 150          # synthetic data + configs + ground truth
sla-calc report --tickets sample/tickets.csv --events sample/events.csv \
                --calendars sample/calendars.toml --policy sample/policy.toml \
                --now 2026-12-14T15:00Z --out out --horizon 8
sla-calc explain --tickets sample/tickets.csv --events sample/events.csv \
                 --now 2026-12-14T15:00Z --ticket TRAP-HOLIDAY-OBSERVED --metric first_response
sla-calc eval --seeds 1 2 3                                     # engine vs brute force
sla-calc init --out myconfig                                    # editable calendars, policy, mapping TOML
sla-calc detect --tickets export.csv --events history.csv       # which shape and columns were recognised
```

`report` writes to `--out`:

| File | What it holds |
|---|---|
| `results.csv` | one row per ticket: status, elapsed, target, percent used and due time per metric |
| `breaches.csv` | every breached clock, with the moment its target ran out |
| `at_risk.csv` | running clocks that breach inside the next `--horizon` business hours if nobody acts |
| `workload.csv` | open and closed tickets per assignee, first replies sent, median business minutes to first reply |
| `attainment_{team,priority,tier,week}.csv` | met, breached, open and attainment percent per group |
| `report.json` | all of the above plus per-ticket results (`--trace` adds the interval trace) |
| `dashboard.html` | self-contained dashboard: overview, breaches, at risk, workload, per-ticket timeline, how it works |

`explain` prints each interval the clock counted or skipped:

```
ticket TRAP-HOLIDAY-OBSERVED  metric first_response  status BREACHED
  priority P3  tier gold  team service-desk  calendar standard
  target 120 business min  elapsed 150  used 125.0%
  window starts 2026-10-09T20:00Z (Fri 2026-10-09 16:00 EDT)  stops 2026-10-13T13:30Z (Tue 2026-10-13 09:30 EDT)
  due 2026-10-13T13:00Z (Tue 2026-10-13 09:00 EDT)
  intervals:
    + 2026-10-09T20:00Z (Fri 2026-10-09 16:00 EDT) -> 2026-10-09T21:00Z (Fri 2026-10-09 17:00 EDT)  counted    60 min  (running 60)
    . 2026-10-09T21:00Z (Fri 2026-10-09 17:00 EDT) -> 2026-10-13T12:00Z (Tue 2026-10-13 08:00 EDT)  skipped: outside business hours (includes holiday: Founders Day 2026-10-12)
    + 2026-10-13T12:00Z (Tue 2026-10-13 08:00 EDT) -> 2026-10-13T13:30Z (Tue 2026-10-13 09:30 EDT)  counted    90 min  (running 150)
```

## Inputs

### Export shapes

Three generic shapes are read. None of them is tied to a particular helpdesk product; they are the common ways ticket data gets exported.

| Shape | Files | Event columns |
|---|---|---|
| `flat` | tickets file + events file | `ticket_id, at, type, value, author, role, public, auto` |
| `nested` | one JSON document; each ticket has an `events` list | same fields as `flat`, without `ticket_id` |
| `audit` | tickets file + field-change audit log | `ticket, changed_at, field, old_value, new_value, actor, actor_type, visibility` |

Tickets need `id`, `created` and `priority`; `tier`, `assignee`, `team` and `subject` are optional. Files can be `.csv`, `.json`, `.jsonl` or `.xlsx`. The shape is detected automatically (`sla-calc detect` shows what was picked).

Event types after normalisation: `status` (value = new status), `reply` (public message), `note` (internal), `priority` (value = new priority) and `assign`. A `reply` marked not public becomes a `note`. Roles are `agent`, `customer` or `system`; `system` and `auto = true` mark automatic replies.

### Column mapping

Columns are matched by common names, ignoring case and punctuation (`Ticket ID`, `ticket_id` and `ticket-id` are the same). Anything else goes in a mapping TOML (`sla-calc init` writes a commented one):

```toml
[input]
timezone = "America/New_York"         # for timestamps without an offset
datetime_format = "%m/%d/%Y %H:%M"    # when timestamps are not ISO 8601

[tickets]
id = "Ticket #"
created = "Opened"
priority = "Urgency"

[events]
ticket_id = "Ticket #"
at = "When"
kind = "Action"

[priority_values]
Urgent = "P1"

[status_values]
"Waiting on customer" = "pending_customer"

[kind_values]
"Public comment" = "reply"
```

Rows that cannot be read (bad timestamp, unknown event type, duplicate id, event for an unknown ticket) are skipped with a warning on stderr and in `report.json`.

## Calendars

Calendars are data (`calendars.toml`):

```toml
[holiday_sets.company]
rules = [
  { name = "New Year", month = 1, day = 1, observed = "nearest_weekday" },
  { name = "Harvest Monday", month = 9, weekday = "mon", nth = 1 },
  { name = "Founders Day", month = 10, day = 11, observed = "next_monday" },
  { name = "Thanks Day", month = 11, weekday = "thu", nth = 4 },
  { name = "Systems Migration", date = 2026-04-03 },
]

[calendars.standard]
timezone = "America/New_York"
holidays = ["company"]
closures = [{ start = 2026-06-12T13:00:00, end = 2026-06-12T17:00:00 }]

[calendars.standard.hours]
mon = ["08:00-12:00", "13:00-17:00"]     # split shift
# ...

[calendars.night-ops.hours]
sat = "22:00-06:00"                      # end before start: crosses midnight

[calendars.always]
always_open = true                       # 24x7, used for P1
```

- **Holidays:** fixed date, fixed month and day, or nth (or last, `nth = -1`) weekday of a month. Observed rules for fixed dates: `none`, `nearest_weekday` (Saturday to Friday, Sunday to Monday), `next_monday`, `previous_friday`. An observed date can cross New Year (a Saturday 1 January is observed on 31 December). The observed date replaces the actual one.
- **A holiday closes the whole local date**, including the after-midnight tail of an overnight shift that started the evening before.
- **Closures** are one-off local-time ranges, or `{ date = ... }` for a whole day.
- **24x7 calendars** ignore holidays and closures.

## SLA policy

```toml
[policy]
pause_statuses = ["pending_customer", "on_hold"]
closed_statuses = ["solved", "closed"]
pause_applies_to = ["resolution"]     # which clocks stop while paused
retarget = "from_change"              # or "from_creation"
reopen = "continue"                   # or "restart"
at_risk = 0.75                        # share of the target that marks a clock at risk
response_roles = ["agent"]
count_auto_replies = false
default_calendar = "standard"
team_calendars = { network = "night-ops", emea = "emea" }
priority_calendars = { P1 = "always" }

[[targets]]
priority = "P2"
tier = "*"
first_response = 60
next_response = 120
resolution = "16h"                    # business minutes, or "90m" / "4h"

[[targets]]
priority = "P2"
tier = "gold"                         # most specific row wins, per metric
first_response = 30
```

Target lookup per metric: exact priority and tier, then priority with `*`, then `*` with tier, then `*` with `*`. A ticket with no matching target gets status `n/a` for that metric.

## How the clock works

**Business time.** A UTC minute counts when its local wall-clock time, in the calendar's zone, is inside a shift, its local date is not a holiday, and it is not inside a closure. The engine never loops over minutes. It splits the time range at the zone's UTC offset changes (found by an hourly probe of the zone and a bisection to the minute, cached per year). Inside one offset segment local time is UTC plus a constant, so the calendar's local open intervals shift back to UTC exactly. That is why daylight saving comes out right with no special cases: on the spring-forward night a 22:00-06:00 shift has 7 real hours, on the fall-back night 9, and a shift starting inside the repeated hour opens twice.

**Clocks.** Each metric has a window, from a start to a stop (or to `now` while running). Inside the window the engine removes time when the ticket is closed, and time in a pause status if `pause_applies_to` names that metric. It sums the calendar's open intervals over what is left.

| Metric | Starts | Stops |
|---|---|---|
| first response | ticket created | first public reply by a role in `response_roles` that is not an auto-reply |
| next response | each customer public reply after the first response, when no cycle is open | the next qualifying agent reply |
| resolution | ticket created (or the last reopen, with `reopen = "restart"`) | the last move into a closed status, if the ticket is closed at `now` |

Internal notes never count as a response. Customer messages sent while a next-response cycle is already open do not restart it. The next-response result shows the worst cycle (largest share of its target), or the open one while it runs.

**Priority changes.** The priority in force when the clock stops (or at `now`) sets the target and the calendar.
- `from_change`: the window starts again at the last priority change; time before it is shown as `before_window` in the trace.
- `from_creation`: the new target and calendar apply to the whole window from the start. A P3 bumped to P1 after five hours is breached at once if P1 allows four.

Changes after a clock has stopped do not touch it. A change to the same priority is ignored.

**Reopen.** `continue` skips the closed time and keeps counting; `restart` starts the resolution clock from zero at the reopen.

**Status.** `met` (stopped within target), `breached` (elapsed past target, stopped or not), `paused` (running clock in a pause status that applies to it), `at_risk` (running, at least `at_risk` of the target used), `running`. A ticket closed while a response clock is still open finalises that clock as met or breached on the time used, with a note. The ticket's overall status is the worst of its three.

**Due time.** The instant the target is used up: in the past for a breach, projected forward on the calendar for a running clock (assuming no further pauses), none while paused. Ties: the target is met when elapsed equals the target exactly; the breach starts with the next business minute.

**Same-minute events.** Timestamps are floored to the minute. Events in the same minute are applied in file order, so `pending_customer`, then a customer reply, then `open`, all at 10:00, leaves the ticket open.

## Reports and exports

- Attainment is met divided by met plus breached; open clocks are not counted until they stop. Weeks are ISO weeks of the ticket's creation time in UTC.
- The at-risk forecast lists running clocks whose remaining business minutes fit inside `--horizon` business hours of that clock's own calendar.
- CSV cells that a spreadsheet would read as a formula (starting with `=`, `+`, `-`, `@`, tab, carriage return, or their full-width forms) get a leading apostrophe. Numbers are written as numbers.
- Reports name input files by file name only, never by full path.
- `dashboard.html` is one file with inline CSS, JavaScript and SVG. It follows the system light or dark setting, has a theme toggle, and supports `?theme=dark` and `?ticket=<id>` in the URL. Up to 400 tickets get a timeline (worst status first).

## Evaluation

`sla-calc generate` writes synthetic tickets and events, plus `truth.json` computed by `simulator.py`, a minute-by-minute brute-force simulator. It is a separate code path: it reads the raw TOML itself, resolves holidays with its own date arithmetic, decides open or closed by converting every UTC minute to local time, and replays each ticket one minute at a time. It shares only the `Ticket` and `Event` data classes with the engine.

Seeded traps in every generated set: spring-forward and fall-back nights inside an overnight New York shift, a Berlin weekend window across its spring-forward hour, a holiday on Sunday observed on Monday, a pending-customer pause from Friday to Monday, a P3 bumped to P1 (which moves it to the 24x7 calendar), a solved-reopened-solved ticket, an auto-reply plus an internal note before the real first reply, a one-off afternoon closure, an overnight-shift ticket answered after midnight, and status changes plus a reply in the same minute.

`sla-calc eval --seeds 1 2 3 --tickets 150` (each seed under both mode pairs; a check is one ticket and one metric; status, business minutes, cycle count and, for breaches, the breach instant must all match):

| seed | retarget | reopen | tickets | checks | status | minutes | breach | breaches | engine s | sim s |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | from_change | continue | 161 | 483 | 483/483 | 483/483 | 483/483 | 104 | 0.068 | 5.501 |
| 1 | from_creation | restart | 161 | 483 | 483/483 | 483/483 | 483/483 | 102 | 0.05 | 5.551 |
| 2 | from_change | continue | 161 | 483 | 483/483 | 483/483 | 483/483 | 111 | 0.045 | 5.16 |
| 2 | from_creation | restart | 161 | 483 | 483/483 | 483/483 | 483/483 | 111 | 0.046 | 5.04 |
| 3 | from_change | continue | 161 | 483 | 483/483 | 483/483 | 483/483 | 113 | 0.057 | 5.884 |
| 3 | from_creation | restart | 161 | 483 | 483/483 | 483/483 | 483/483 | 113 | 0.051 | 5.78 |

Timings are from one Windows desktop run and will differ on other machines.

The comparison does catch real mistakes. Two deliberate bugs were injected by hand during development: ignoring DST offset changes made 4 of 213 checks disagree on business minutes for a 60-ticket seed, and counting auto-replies as responses made 2 statuses and 5 minute totals disagree.

The test suite adds randomized property tests (seeded `random`, no extra dependency): random calendars (split and overnight shifts, eight zones including half-hour, 45-minute and southern-hemisphere DST offsets, random holidays and closures) checked against the per-minute simulator calendar, additivity of business minutes, and `add_business_minutes` as the inverse of `business_minutes`; plus engine-vs-simulator runs with random retarget, reopen, pause and auto-reply settings. `SLA_PROP_TRIALS=500 pytest` runs more cases.

What this evaluation does not show: that the policy definitions match any particular contract. Both code paths implement the rules written in this README, written by the same person. Data is synthetic; real exports will have quirks the generator does not produce.

## Limits

- Minute resolution. Seconds are dropped when data is loaded.
- One calendar per clock window: the calendar of the priority in force at the stop. Under `from_creation`, a bump to P1 re-measures the whole window on the 24x7 calendar.
- Offset changes are assumed to be at least an hour apart (true for every zone in current use). Historical zone data before 1970 is not tested.
- Holidays close whole local dates; partial-day holidays need a closure instead. Observed rules apply to fixed-date holidays only.
- The forecast assumes no further pauses and no priority changes.
- Next response reports one cycle (worst or open), not every cycle; `report.json` has the count.
- No live connection to any helpdesk. Exports in other shapes need a mapping TOML or a small conversion first.
- The dashboard embeds all data; very large exports (tens of thousands of tickets) make a large HTML file.

## Development

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
sla-calc eval --seeds 1 2 3
```

Tests write only to pytest's `tmp_path`. CI runs ruff and pytest on Ubuntu and Windows with Python 3.11 and 3.14.

Layout: `src/sla_calc/` holds `calendar.py` (business calendars), `policy.py`, `engine.py` (interval engine and explain trace), `simulator.py` (brute force), `loaders.py` (shapes and mapping), `reports.py`, `export.py`, `dashboard.py`, `generate.py`, `evaluate.py` and `cli.py`. Bundled example configs are in `src/sla_calc/data/`; `examples/` holds a small generated dataset with its ground truth.

## Related projects

- [erlang-staff](https://github.com/chasebuilds/erlang-staff): contact-center staffing with Erlang C and Erlang A
- [cron-drift](https://github.com/chasebuilds/cron-drift): scheduled job health from definitions plus run logs

## License

MIT, see [LICENSE](LICENSE).
