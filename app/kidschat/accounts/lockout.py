"""Lockout, delays and the global slow-down for sign-ins: the rules, without the database.

ARCHITECTURE.md 7.4 ("Chat-account lockout", "Parent-account throttling"):

| Consecutive failures | Lock                                                         |
|----------------------|--------------------------------------------------------------|
| 5                    | 1 minute                                                     |
| 10                   | 5 minutes, and a security notice on the parent's status page |
| 15 and every 5 after | 30 minutes                                                   |

* Locks expire on their own; the parent can lift them at once; a successful sign-in
  resets the count. The count and the end of the lock are stored in the account row,
  so that a restart does not clear a lock (5.3).
* The parent account is never locked: after 5 consecutive failures, each further
  attempt is delayed by 30 seconds before it is checked.
* A global limit applies across all accounts, because different devices may appear to
  come from one address (4.3, C2): beyond 30 failed sign-ins per minute, each further
  attempt is delayed, not refused. The counter is held in memory only (5.3).

The service (service.py) applies these rules; this module says what they are, and keeps
the in-memory counter of the global limit.

Choices made here where 7.4 is silent:

* Between the thresholds (6 to 9 failures, 11 to 14, 16 to 19 ...) a failure sets no
  new lock. A lock starts at the moment of the failure that reaches the threshold.
* A lock never lasts longer than its length from now: if the clock has been set back,
  a lock that would end further ahead than that is treated as ending at now plus its
  length (``lock_end``), so that setting the clock back cannot lengthen a lock.
* 7.4 gives no length for the global delay. It is ``GLOBAL_DELAY_MS`` = 2 seconds. Each
  delayed attempt waits its own 2 seconds, beside the others: there is no queue, so a
  flood of attempts never makes a real person wait longer than one delay.
* "Per minute" is the 60 seconds before the attempt (a sliding window). Attempts still
  being checked count towards the limit as well as the failures of that minute, so that
  a burst of attempts sent at once is slowed down too, not only the ones after it.
* Parent delays overlap: each attempt waits its own 30 seconds before its turn to be
  checked. At most ``PARENT_MAX_WAITING`` = 3 parent attempts wait at once; a further
  one is turned away at once as "busy", not checked and not counted, so that many
  attempts sent together cannot all be checked after a single delay.
"""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum

from kidschat import clock

FIRST_LOCK_AT = 5
FIRST_LOCK_MS = 1 * clock.MINUTE
SECOND_LOCK_AT = 10
SECOND_LOCK_MS = 5 * clock.MINUTE
LONG_LOCK_FROM = 15
LONG_LOCK_EVERY = 5
LONG_LOCK_MS = 30 * clock.MINUTE

# The failure count at which the parent is told (7.4).
NOTICE_AT = SECOND_LOCK_AT

PARENT_DELAY_FROM = 5  # consecutive failures after which every parent attempt waits
PARENT_DELAY_MS = 30 * clock.SECOND
PARENT_MAX_WAITING = 3  # parent attempts waiting out the delay at once; see the top

GLOBAL_LIMIT = 30  # failed sign-ins in GLOBAL_WINDOW_MS, across all accounts
GLOBAL_WINDOW_MS = 1 * clock.MINUTE
GLOBAL_DELAY_MS = 2 * clock.SECOND  # not given by 7.4; see the top of this module

# How the service waits: asyncio.sleep in the app, a fake in tests. It takes seconds.
Sleep = Callable[[float], Awaitable[object]]


class NoticeKind(StrEnum):
    """security_notice.kind. The database does not restrict it; this is the app's list."""

    REPEATED_FAILED_SIGNINS = "repeated_failed_signins"


def lock_ms_after(failures: int) -> int | None:
    """Return how long a chat account is locked after its n-th consecutive failure.

    None when that failure sets no lock (see the table at the top).
    """
    if failures >= LONG_LOCK_FROM:
        return LONG_LOCK_MS if (failures - LONG_LOCK_FROM) % LONG_LOCK_EVERY == 0 else None
    if failures == SECOND_LOCK_AT:
        return SECOND_LOCK_MS
    if failures == FIRST_LOCK_AT:
        return FIRST_LOCK_MS
    return None


def notice_due(failures: int) -> bool:
    """Say whether the n-th consecutive failure of a chat account raises a security notice."""
    return failures == NOTICE_AT


def parent_delay_due(failures: int) -> bool:
    """Say whether a parent attempt waits, given the consecutive failures before it."""
    return failures >= PARENT_DELAY_FROM


def longest_lock_ms(failures: int) -> int:
    """The length of the lock that the n-th failure set, or the longest lock if none did."""
    return lock_ms_after(failures) or LONG_LOCK_MS


def lock_end(locked_until: int | None, failures: int, now_ms: int) -> int | None:
    """Return when a stored lock ends, no later than now plus its length (see the top).

    None when there is no lock or it has ended.
    """
    if locked_until is None:
        return None
    end = min(locked_until, now_ms + longest_lock_ms(failures))
    return end if now_ms < end else None


@dataclass
class AttemptTally:
    """One attempt, as the global slow-down sees it. Set ``failed`` if it failed."""

    waited_ms: int = 0
    failed: bool = False


class GlobalSlowDown:
    """The global limit on failed sign-ins (7.4), held in memory (5.3).

    Every attempt goes through ``async with slow_down.attempt(sleep) as tally:``, and sets
    ``tally.failed = True`` if it failed. One instance is shared by every sign-in.
    """

    def __init__(
        self,
        limit: int = GLOBAL_LIMIT,
        window_ms: int = GLOBAL_WINDOW_MS,
        delay_ms: int = GLOBAL_DELAY_MS,
    ) -> None:
        self._limit = limit
        self._window_ms = window_ms
        self._delay_ms = delay_ms
        self._failures: deque[int] = deque()  # times of recent failures, oldest first
        self._in_flight = 0  # attempts started and not yet finished

    def record_failure(self) -> None:
        """Count one failed sign-in, now."""
        self._failures.append(clock.now_ms())

    def recent_failures(self) -> int:
        """Return the number of failed sign-ins in the window that ends now."""
        self._forget_old()
        return len(self._failures)

    @property
    def in_flight(self) -> int:
        """The number of attempts started and not yet finished."""
        return self._in_flight

    def is_slowing_down(self) -> bool:
        """Say whether an attempt starting now would be delayed."""
        return self.recent_failures() + self._in_flight >= self._limit

    @asynccontextmanager
    async def attempt(self, sleep: Sleep) -> AsyncIterator[AttemptTally]:
        """Wrap one attempt: wait first if the limit is exceeded, and count it at the end.

        The attempt counts towards the limit while it is in progress; at the end it counts
        as a failure if ``tally.failed`` was set, and otherwise no longer counts.
        """
        delayed = self.is_slowing_down()
        self._in_flight += 1
        tally = AttemptTally()
        try:
            if delayed:
                await sleep(self._delay_ms / 1000)
                tally.waited_ms = self._delay_ms
            yield tally
        finally:
            self._in_flight -= 1
            if tally.failed:
                self.record_failure()

    def _forget_old(self) -> None:
        """Drop the failures that are outside the window that ends now.

        A failure "in the future" means that the clock has been set back (clock.py): it
        is dropped too, rather than counted until the clock catches up.
        """
        now = clock.now_ms()
        cutoff = now - self._window_ms
        self._failures = deque(at for at in self._failures if cutoff < at <= now)
