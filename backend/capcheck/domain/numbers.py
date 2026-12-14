"""Deterministic parsing of numbers as they appear in Indian offer documents.

Handles Indian digit grouping (1,21,74,046), Western grouping (12,174,046), brackets for
negatives ((63.22)), unicode minus signs, currency markers and unit captions
(₹ in million / lakh / crore). Every value becomes a Decimal; floats are never used.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum


class NumberParseError(ValueError):
    """Raised when a token is not an unambiguous number."""


class Unit(StrEnum):
    RUPEE = "INR"
    THOUSAND = "INR thousand"
    LAKH = "INR lakh"
    MILLION = "INR million"
    CRORE = "INR crore"
    BILLION = "INR billion"
    COUNT = "count"
    PERCENT = "percent"
    MULTIPLE = "x"
    DATE = "date"  # value stored in ISO form, YYYY-MM-DD
    TEXT = "text"  # a name as printed (anchor investors)


# How many rupees one unit represents.
_RUPEES_PER_UNIT: dict[Unit, Decimal] = {
    Unit.RUPEE: Decimal(1),
    Unit.THOUSAND: Decimal(10) ** 3,
    Unit.LAKH: Decimal(10) ** 5,
    Unit.MILLION: Decimal(10) ** 6,
    Unit.CRORE: Decimal(10) ** 7,
    Unit.BILLION: Decimal(10) ** 9,
}

MONEY_UNITS = frozenset(_RUPEES_PER_UNIT)

_INDIAN = re.compile(r"^\d{1,2}(,\d{2})*,\d{3}$")
_WESTERN = re.compile(r"^\d{1,3}(,\d{3})+$")
_PLAIN = re.compile(r"^\d+$")
_CURRENCY = re.compile(r"(₹|rs\.?|inr)\s*", re.IGNORECASE)
_MINUS = "−–—"  # minus sign, en dash, em dash
_FOOTNOTE = re.compile(r"[\*†‡#^]+$|\(\d\)$")

_UNIT_PATTERNS: list[tuple[re.Pattern[str], Unit]] = [
    (re.compile(r"\b(crores?|cr\.?)\b", re.I), Unit.CRORE),
    (re.compile(r"\b(lakhs?|lacs?)\b", re.I), Unit.LAKH),
    (re.compile(r"\b(millions?|mn)\b", re.I), Unit.MILLION),
    (re.compile(r"\b(billions?|bn)\b", re.I), Unit.BILLION),
    (re.compile(r"\bthousands?\b|'000\b", re.I), Unit.THOUSAND),
]


def parse_number(token: str) -> Decimal:
    """Parse one numeric token into a Decimal.

    Accepts "1,21,74,046", "12,174,046", "(63.22)", "-63.22", "₹ 700", "52.72%".
    Rejects anything ambiguous, such as "1,2,3" or a bare "-", instead of guessing.
    """
    if token is None:
        raise NumberParseError("empty token")
    text = token.strip()
    text = _CURRENCY.sub("", text)
    text = _FOOTNOTE.sub("", text).strip()
    text = text.replace("%", "").replace("x", "").strip() if text.endswith(("%", "x")) else text

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1].strip()
    if text and text[0] in "-" + _MINUS:
        negative, text = True, text[1:].strip()
    if not text:
        raise NumberParseError(f"no digits in {token!r}")

    integer, _, fraction = text.partition(".")
    if fraction and not fraction.isdigit():
        raise NumberParseError(f"bad fraction in {token!r}")
    if not (_PLAIN.match(integer) or _INDIAN.match(integer) or _WESTERN.match(integer)):
        raise NumberParseError(f"unrecognised digit grouping in {token!r}")

    try:
        value = Decimal(integer.replace(",", "") + ("." + fraction if fraction else ""))
    except InvalidOperation as exc:  # pragma: no cover - guarded by the regexes above
        raise NumberParseError(str(exc)) from exc
    return -value if negative else value


def detect_unit(caption: str) -> Unit | None:
    """Find the money unit stated in a table caption such as "(₹ in million)".

    Returns None when no unit is stated; callers must then treat the value as unverified
    rather than assume a unit.
    """
    found = {unit for pattern, unit in _UNIT_PATTERNS if pattern.search(caption)}
    if len(found) == 1:
        return found.pop()
    return None  # none found, or conflicting units in one caption


def convert(value: Decimal, from_unit: Unit, to_unit: Unit) -> Decimal:
    """Convert between money units exactly (no rounding)."""
    if from_unit == to_unit:
        return value
    if from_unit not in MONEY_UNITS or to_unit not in MONEY_UNITS:
        raise ValueError(f"cannot convert {from_unit} to {to_unit}")
    return value * _RUPEES_PER_UNIT[from_unit] / _RUPEES_PER_UNIT[to_unit]


def to_crore(value: Decimal, unit: Unit) -> Decimal:
    return convert(value, unit, Unit.CRORE)


def same_amount(a: Decimal, a_unit: Unit, b: Decimal, b_unit: Unit, places: int = 2) -> bool:
    """True when two stated amounts agree once both are expressed in crore and rounded
    to the precision of the less precise source (default 2 decimals)."""
    q = Decimal(1).scaleb(-places)
    return to_crore(a, a_unit).quantize(q) == to_crore(b, b_unit).quantize(q)
