"""SLA policies as data (TOML)."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .calendar import Calendar

METRICS = ("first_response", "next_response", "resolution")
RETARGET_MODES = ("from_change", "from_creation")
REOPEN_MODES = ("continue", "restart")


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    priority: str
    tier: str
    minutes: dict[str, int | None]

    def specificity(self) -> int:
        return (self.priority != "*") * 2 + (self.tier != "*")


@dataclass
class Policy:
    name: str = "Default"
    pause_statuses: frozenset[str] = frozenset({"pending_customer", "on_hold"})
    closed_statuses: frozenset[str] = frozenset({"solved", "closed"})
    pause_applies_to: frozenset[str] = frozenset({"resolution"})
    retarget: str = "from_change"
    reopen: str = "continue"
    at_risk: float = 0.75
    response_roles: frozenset[str] = frozenset({"agent"})
    count_auto_replies: bool = False
    default_calendar: str = "standard"
    team_calendars: dict[str, str] = field(default_factory=dict)
    priority_calendars: dict[str, str] = field(default_factory=dict)
    targets: list[Target] = field(default_factory=list)

    def target_for(self, metric: str, priority: str, tier: str) -> int | None:
        best = None
        for t in self.targets:
            fits = t.priority in ("*", priority) and t.tier in ("*", tier) and t.minutes.get(metric) is not None
            if fits and (best is None or t.specificity() > best.specificity()):
                best = t
        return None if best is None else best.minutes[metric]

    def calendar_name(self, team: str, priority: str) -> str:
        return self.priority_calendars.get(priority) or self.team_calendars.get(team) or self.default_calendar

    def status_class(self, status: str) -> str:
        s = status.strip().lower()
        if s in self.closed_statuses:
            return "closed"
        if s in self.pause_statuses:
            return "paused"
        return "open"

    def check_calendars(self, calendars: dict[str, Calendar]) -> list[str]:
        names = {self.default_calendar, *self.team_calendars.values(), *self.priority_calendars.values()}
        return sorted(n for n in names if n not in calendars)

    def with_modes(self, retarget: str | None = None, reopen: str | None = None) -> Policy:
        from dataclasses import replace

        return replace(self, retarget=retarget or self.retarget, reopen=reopen or self.reopen)


_DUR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([mh]?)\s*$", re.I)


def parse_minutes(v) -> int | None:
    if v is None or v == "" or v is False:
        return None
    if isinstance(v, bool):
        raise PolicyError("target must be minutes or a string like '90m' or '4h'")
    if isinstance(v, int | float):
        return round(v)
    m = _DUR.match(str(v))
    if not m:
        raise PolicyError(f"cannot read target {v!r}; use minutes or '90m' or '4h'")
    n = float(m.group(1))
    return round(n * 60) if m.group(2).lower() == "h" else round(n)


def _lowset(v, default) -> frozenset[str]:
    if v is None:
        return default
    return frozenset(str(x).strip().lower() for x in v)


def load_policy(source: str | Path | dict) -> Policy:
    raw = source if isinstance(source, dict) else tomllib.loads(Path(source).read_text(encoding="utf-8"))
    p = raw.get("policy", {})
    base = Policy()
    retarget = str(p.get("retarget", base.retarget))
    reopen = str(p.get("reopen", base.reopen))
    if retarget not in RETARGET_MODES:
        raise PolicyError(f"retarget must be one of {RETARGET_MODES}")
    if reopen not in REOPEN_MODES:
        raise PolicyError(f"reopen must be one of {REOPEN_MODES}")
    applies = _lowset(p.get("pause_applies_to"), base.pause_applies_to)
    bad = applies - set(METRICS)
    if bad:
        raise PolicyError(f"pause_applies_to has unknown metrics: {sorted(bad)}")
    at_risk = float(p.get("at_risk", base.at_risk))
    if not 0 < at_risk <= 1:
        raise PolicyError("at_risk must be a fraction in (0, 1]")
    targets = []
    for t in raw.get("targets", []):
        mins = {m: parse_minutes(t.get(m)) for m in METRICS}
        for m, v in mins.items():
            if v is not None and v <= 0:
                raise PolicyError(f"target {m} must be positive")
        targets.append(Target(str(t.get("priority", "*")), str(t.get("tier", "*")).lower(), mins))
    if not targets:
        raise PolicyError("policy has no [[targets]]")
    pol = Policy(
        name=str(p.get("name", base.name)),
        pause_statuses=_lowset(p.get("pause_statuses"), base.pause_statuses),
        closed_statuses=_lowset(p.get("closed_statuses"), base.closed_statuses),
        pause_applies_to=applies,
        retarget=retarget,
        reopen=reopen,
        at_risk=at_risk,
        response_roles=_lowset(p.get("response_roles"), base.response_roles),
        count_auto_replies=bool(p.get("count_auto_replies", False)),
        default_calendar=str(p.get("default_calendar", base.default_calendar)),
        team_calendars={str(k): str(v) for k, v in p.get("team_calendars", {}).items()},
        priority_calendars={str(k): str(v) for k, v in p.get("priority_calendars", {}).items()},
        targets=targets,
    )
    if pol.pause_statuses & pol.closed_statuses:
        raise PolicyError("a status cannot be both paused and closed")
    return pol
