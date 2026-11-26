"""Time: whole milliseconds in UTC, shown in the household's time zone.

ARCHITECTURE.md 5.1 ("Times"): times are stored as whole milliseconds since the Unix
epoch in UTC and displayed in Europe/Dublin. ARCHITECTURE.md 5.6: jobs run when a
given time has passed since their last run, never at a fixed time of day, so
everything that asks "what time is it?" goes through a clock that a test can replace.

Use ``now_ms()`` for the current time. In a test, wrap the code in
``with use_clock(FakeClock(...))`` and move the fake clock by hand.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

SECOND = 1000
MINUTE = 60 * SECOND
HOUR = 60 * MINUTE
DAY = 24 * HOUR

HOUSEHOLD_TIME_ZONE = "Europe/Dublin"

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# Written out so that the display does not depend on the locale of the machine.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class Clock(Protocol):
    """Anything that can say what time it is."""

    def now_ms(self) -> int:
        """Return the current time as whole milliseconds since the Unix epoch, in UTC."""
        ...


class SystemClock:
    """The real time, from the operating system."""

    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class FakeClock:
    """A clock for tests: it shows the time it was given until a test moves it.

    It takes whole milliseconds only (an ``int``), as the real clock gives them, and raises
    TypeError for anything else, so that ``now_ms()`` can never return a fraction.
    """

    def __init__(self, start_ms: int = 0) -> None:
        self._now_ms = _whole_ms(start_ms)

    def now_ms(self) -> int:
        return self._now_ms

    def set(self, ms: int) -> None:
        """Jump to the given time. Going backwards is allowed, as a real clock can be set back."""
        self._now_ms = _whole_ms(ms)

    def advance(self, ms: int) -> None:
        """Move forward by ``ms`` milliseconds."""
        if _whole_ms(ms) < 0:
            raise ValueError("advance() only moves forward; use set() to go back")
        self._now_ms += ms


def _whole_ms(ms: object) -> int:
    """Return ``ms`` if it is a whole number; raise TypeError if it is anything else.

    True and False are turned away by name: Python counts them as whole numbers.
    """
    if isinstance(ms, bool) or not isinstance(ms, int):
        kind = type(ms).__name__
        raise TypeError(f"a time must be a whole number of milliseconds (an int), not {kind}")
    return ms


_current: Clock = SystemClock()


def current_clock() -> Clock:
    """Return the clock in use: the system clock, unless a test has replaced it."""
    return _current


def now_ms() -> int:
    """Return the current time from the clock in use."""
    return _current.now_ms()


@contextmanager
def use_clock(clock: Clock) -> Iterator[Clock]:
    """Replace the clock for the length of a ``with`` block, then put the old one back.

    For tests. The replacement applies to the whole process, so it is not for use by
    two tests running at the same moment.
    """
    global _current
    previous = _current
    _current = clock
    try:
        yield clock
    finally:
        _current = previous


def _to_utc_datetime(ms: int) -> datetime:
    # Whole-number arithmetic; going through a float number of seconds could round.
    return _EPOCH + timedelta(milliseconds=ms)


def to_iso_utc(ms: int) -> str:
    """Format a time as ISO 8601 in UTC with milliseconds, e.g. "2026-11-22T19:45:00.123Z"."""
    return _to_utc_datetime(ms).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_display(ms: int, tz: str = HOUSEHOLD_TIME_ZONE) -> str:
    """Format a time for a person to read, in the household's time zone (5.1).

    The result looks like "22 Nov 2026, 19:45" (24-hour clock). Summer and winter
    time are applied by the time-zone database.
    """
    local = _to_utc_datetime(ms).astimezone(ZoneInfo(tz))
    month = _MONTHS[local.month - 1]
    return f"{local.day} {month} {local.year}, {local.hour:02d}:{local.minute:02d}"


def elapsed_since(ms: int) -> int:
    """Return how many milliseconds have passed since the given time.

    The result is negative if the given time is ahead of the clock, which happens
    when the computer's clock has been set back.
    """
    return now_ms() - ms


def is_due(last_run_ms: int | None, interval_ms: int) -> bool:
    """Say whether a job that runs every ``interval_ms`` should run now (5.6).

    A job is due when it has never run (``last_run_ms`` is None), or when the interval
    has passed since its last run. It is also due when the last run is recorded as
    later than now: the clock has been set back, and waiting for it to catch up
    could hold the job off for a long time.
    """
    if last_run_ms is None:
        return True
    elapsed = elapsed_since(last_run_ms)
    return elapsed >= interval_ms or elapsed < 0
