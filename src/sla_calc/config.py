"""Locate and read the calendar and policy TOML (bundled defaults or user files)."""

from __future__ import annotations

import tomllib
from importlib import resources
from pathlib import Path, PurePosixPath, PureWindowsPath

DEFAULT_FILES = ("calendars.toml", "policy.toml", "mapping.toml")


def default_text(name: str) -> str:
    return resources.files("sla_calc").joinpath("data", name).read_text(encoding="utf-8")


def read_toml(path: str | Path | None, default_name: str) -> dict:
    text = default_text(default_name) if path is None else Path(path).read_text(encoding="utf-8")
    return tomllib.loads(text)


def looks_absolute(text: str) -> bool:
    """True if the string is an absolute path on either Windows or POSIX."""
    s = str(text)
    return PureWindowsPath(s).is_absolute() or PurePosixPath(s).is_absolute() or bool(PureWindowsPath(s).drive)


def display_name(path: str | Path | None) -> str:
    """What a report may say about an input file: its name only, never where it lives."""
    if path is None:
        return "(bundled default)"
    s = str(path)
    return PureWindowsPath(s).name if "\\" in s else PurePosixPath(s).name
