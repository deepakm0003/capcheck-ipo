"""Dates as offer documents print them, read deterministically into ISO form.

"October 14, 2026", "Wednesday, October 14, 2026", "15-Oct-2026", "15 October 2026" and
"15.10.2026" (Indian documents print the day first) all become "2026-10-14" / "2026-10-15".
Anything else raises, so a date is never guessed.
"""

from __future__ import annotations

import re
from datetime import date

_MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
                "october", "november", "december"]
_MONTHS = {m[:3]: i for i, m in enumerate(_MONTH_NAMES, start=1)}
_WEEKDAY = re.compile(r"^(?:mon|tues?|wednes|thurs?|fri|satur|sun)day,?\s+", re.I)
_FORMS = [
    re.compile(r"^(?P<month>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:,\s*|\s+)(?P<year>\d{4})$"),  # October 14, 2026
    re.compile(r"^(?P<day>\d{1,2})(?:st|nd|rd|th)?[\s-]+(?P<month>[A-Za-z]{3,9})\.?,?[\s-]+(?P<year>\d{4})$"),
]
_FIGURES = re.compile(r"^(\d{1,2})([./-])(\d{1,2})\2(\d{4})$")  # 19.05.2026, 19-05-2026


class DateParseError(ValueError):
    """Raised when a token is not an unambiguous calendar date."""


def parse_date(token: str) -> str:
    """Parse one printed date into ISO form (YYYY-MM-DD)."""
    if token is None:
        raise DateParseError("empty token")
    text = _WEEKDAY.sub("", token.strip().strip(",.;:"))
    if f := _FIGURES.match(text):
        try:
            return date(int(f.group(4)), int(f.group(3)), int(f.group(1))).isoformat()
        except ValueError as exc:
            raise DateParseError(f"not a calendar date: {token!r}") from exc
    for form in _FORMS:
        m = form.match(text)
        if not m:
            continue
        month = _MONTHS.get(m.group("month").lower()[:3])
        name = m.group("month").lower()
        if month is None or not _MONTH_NAMES[month - 1].startswith(name):
            raise DateParseError(f"unknown month in {token!r}")
        try:
            return date(int(m.group("year")), month, int(m.group("day"))).isoformat()
        except ValueError as exc:
            raise DateParseError(f"not a calendar date: {token!r}") from exc
    raise DateParseError(f"unrecognised date {token!r}")


def long_date(iso: str) -> str:
    """2026-10-14 -> 14 October 2026, for wording in the note."""
    d = date.fromisoformat(iso)
    return f"{d.day} {_MONTH_NAMES[d.month - 1].title()} {d.year}"
