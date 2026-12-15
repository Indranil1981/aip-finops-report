"""Turns a period setting (REPORT_PERIOD, or the request) into a month (YYYY-MM)."""

from __future__ import annotations

import re
from datetime import date, timedelta

MONTH = re.compile(r"^20\d{2}-(0[1-9]|1[0-2])$")
NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


class PeriodError(ValueError):
    pass


def resolve(spec: str | None, today: date) -> str:
    """'previous-month' (default), 'month-to-date' or an explicit 'YYYY-MM'."""
    s = (spec or "previous-month").strip().lower()
    if s == "previous-month":
        last_month_end = today.replace(day=1) - timedelta(days=1)
        return f"{last_month_end:%Y-%m}"
    if s in ("month-to-date", "current-month"):
        return f"{today:%Y-%m}"
    if MONTH.match(s):
        return s
    raise PeriodError(
        f"period must be 'previous-month', 'month-to-date' or YYYY-MM, not {spec!r}"
    )


def label(period: str) -> str:
    year, month = period.split("-")
    return f"{NAMES[int(month) - 1]} {year}"


def is_partial(period: str, today: date) -> bool:
    """True for the current month: its figures are not final."""
    return period >= f"{today:%Y-%m}"
