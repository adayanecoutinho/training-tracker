"""Relative eval windows, resolved from the dates the MCP tools report."""

from __future__ import annotations

from datetime import date, timedelta

LAST_COMPLETE = "last_complete_iso_week"
PREVIOUS = "previous_iso_week"
BEFORE_HISTORY = "before_history"
PERIODS = (LAST_COMPLETE, PREVIOUS, BEFORE_HISTORY)


def last_complete_iso_week(anchor: date) -> tuple[date, date]:
    """Monday–Sunday of the last ISO week that has fully ended on ``anchor``.

    When ``anchor`` is itself a Sunday, that week is complete. Otherwise the
    week that contains ``anchor`` is still open, and the previous one is used.
    """
    if anchor.weekday() == 6:
        end = anchor
    else:
        end = anchor - timedelta(days=anchor.weekday() + 1)
    return end - timedelta(days=6), end


def previous_iso_week(start: date, end: date) -> tuple[date, date]:
    return start - timedelta(days=7), end - timedelta(days=7)


def week_before_history(earliest: date) -> tuple[date, date]:
    """The ISO week immediately before the week that contains ``earliest``."""
    week_start = earliest - timedelta(days=earliest.weekday())
    end = week_start - timedelta(days=1)
    return end - timedelta(days=6), end


def windows(anchor: date, earliest: date) -> dict[str, tuple[date, date]]:
    last = last_complete_iso_week(anchor)
    return {
        LAST_COMPLETE: last,
        PREVIOUS: previous_iso_week(*last),
        BEFORE_HISTORY: week_before_history(earliest),
    }
