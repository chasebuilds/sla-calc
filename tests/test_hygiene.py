"""Repository hygiene: no em dashes, no local absolute paths, only example.com addresses."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = {".py", ".toml", ".md", ".yml", ".yaml", ".txt", ".cfg", ".html", ".csv", ".json"}
SKIP = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist", "out"}


def _files():
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix in TEXT and not any(part in SKIP or part.endswith(".egg-info") for part in p.parts):
            yield p


def test_no_em_dash():
    dash = chr(0x2014)
    bad = [p.relative_to(ROOT).as_posix() for p in _files() if dash in p.read_text(encoding="utf-8", errors="ignore")]
    assert not bad


def test_no_local_user_paths():
    pat = re.compile(r"[A-Za-z]:\\Users\\|/home/[a-z]|/Users/[A-Za-z]")
    bad = [p.relative_to(ROOT).as_posix() for p in _files()
           if p.name != "test_hygiene.py" and pat.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert not bad


def test_only_example_domains_in_emails():
    pat = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
    bad = []
    for p in _files():
        for m in pat.finditer(p.read_text(encoding="utf-8", errors="ignore")):
            if m.group(1).lower() not in ("example.com", "anthropic.com"):
                bad.append(f"{p.name}: {m.group(0)}")
    assert not bad
