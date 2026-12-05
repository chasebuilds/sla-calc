"""Core data types shared by the loaders, the engine, the simulator and the reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

# Event kinds after normalisation.
STATUS = "status"
REPLY = "reply"
NOTE = "note"
PRIORITY = "priority"
ASSIGN = "assign"
EVENT_KINDS = (STATUS, REPLY, NOTE, PRIORITY, ASSIGN)

# Author roles.
AGENT = "agent"
CUSTOMER = "customer"
SYSTEM = "system"

MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Ticket:
    id: str
    created: datetime  # aware, UTC, minute aligned
    priority: str
    tier: str = "standard"
    assignee: str = ""
    team: str = "default"
    subject: str = ""


@dataclass(frozen=True)
class Event:
    ticket_id: str
    at: datetime  # aware, UTC, minute aligned
    kind: str
    value: str = ""
    author: str = ""
    role: str = ""
    public: bool = True
    auto: bool = False
    seq: int = 0  # original order, breaks ties between events at the same minute


@dataclass
class Dataset:
    tickets: list[Ticket]
    events: dict[str, list[Event]] = field(default_factory=dict)
    shape: str = "flat"
    warnings: list[str] = field(default_factory=list)

    def events_for(self, ticket_id: str) -> list[Event]:
        return self.events.get(ticket_id, [])

    def latest_time(self) -> datetime | None:
        times = [t.created for t in self.tickets]
        times += [e.at for evs in self.events.values() for e in evs]
        return max(times) if times else None


def to_minute(dt: datetime) -> datetime:
    """Convert to UTC and floor to the whole minute (the engine's resolution)."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime reached the engine; loaders must attach a zone")
    return dt.astimezone(UTC).replace(second=0, microsecond=0)


def iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")
