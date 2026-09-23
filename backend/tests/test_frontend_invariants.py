"""Frontend rules that are easy to break and awkward to notice.

Checked from pytest because there's no JS test runner here, and because both of
these have already gone wrong once in a way that only showed up on a phone.
"""
import re
from pathlib import Path

from backend.config import PROJECT_ROOT

SRC = PROJECT_ROOT / "frontend" / "src"


def _strip_comments(body: str) -> str:
    """Drop // and /* */ comments, so a note *about* a pattern isn't mistaken for
    a use of it — the docs below deliberately name what they forbid."""
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    return re.sub(r"^\s*//.*$", "", body, flags=re.M)


def _sources():
    return {p: _strip_comments(p.read_text()) for p in SRC.rglob("*.jsx")}


def test_no_window_prompt():
    """`window.prompt` is unreliable in an installed PWA and clumsy on a phone.

    Naming a category used to go through it, which is part of why adding one
    appeared to do nothing. Use an inline field instead — see CategoryField.jsx.
    Balance and Splitwise still use prompt from App.jsx; those are desktop-first
    corrections, so they're allowed here but shouldn't spread.
    """
    offenders = [
        p.relative_to(PROJECT_ROOT).as_posix()
        for p, body in _sources().items()
        if "window.prompt" in body and p.name != "App.jsx"
    ]

    assert not offenders, f"{offenders} use window.prompt; prefer an inline field"


def test_category_pickers_are_not_hand_rolled():
    """One CategoryField, so the "value must exist as an <option>" rule can't be
    remembered in one copy and forgotten in another — which is exactly how a
    freshly typed category silently reset itself to none."""
    duplicates = [
        p.relative_to(PROJECT_ROOT).as_posix()
        for p, body in _sources().items()
        if '"__new__"' in body and p.name != "CategoryField.jsx"
    ]

    assert not duplicates, f"{duplicates} re-implement the category picker; use CategoryField"
