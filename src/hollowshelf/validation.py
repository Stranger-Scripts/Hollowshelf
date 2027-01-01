"""Checks for what the user types (CAT-009). No UI imports here."""

from __future__ import annotations

import re
from datetime import date

_ISBN13 = re.compile(r"97[89][0-9]{10}")
_ISBN10 = re.compile(r"[0-9]{9}[0-9X]")
_DATE = re.compile(r"([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?")


def is_isbn(text: str) -> bool:
    """Whether the check digit of an ISBN-13 or ISBN-10 is right.

    Hyphens and spaces don't matter.
    """
    isbn = re.sub(r"[\s-]", "", text).upper()
    if _ISBN13.fullmatch(isbn):
        return sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(isbn)) % 10 == 0
    if _ISBN10.fullmatch(isbn):
        digits = [10 if c == "X" else int(c) for c in isbn]
        return sum(d * (10 - i) for i, d in enumerate(digits)) % 11 == 0
    return False


def is_date(text: str) -> bool:
    """Whether this is a real date as YYYY, YYYY-MM or YYYY-MM-DD."""
    match = _DATE.fullmatch(text)
    if not match:
        return False
    year, month, day = match.groups(default="1")
    try:
        date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True
