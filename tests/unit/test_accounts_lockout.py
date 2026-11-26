"""Level A: the lockout table, the parent delay and the global slow-down (ARCHITECTURE.md 7.4)."""

import asyncio
from collections.abc import Callable

import pytest

from kidschat import clock
from kidschat.accounts import lockout
from kidschat.accounts.lockout import (
    GLOBAL_DELAY_MS,
    GLOBAL_LIMIT,
    GlobalSlowDown,
    lock_end,
    lock_ms_after,
    longest_lock_ms,
    notice_due,
    parent_delay_due,
)
from kidschat.clock import FakeClock, use_clock

pytestmark = pytest.mark.unit

T = 1_800_000_000_000
MINUTE = clock.MINUTE


class FakeSleep:
    """Records each wait and moves the fake clock on by it, instead of really waiting."""

    def __init__(self, fake_clock: FakeClock) -> None:
        self.clock = fake_clock
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)


async def until(condition: Callable[[], bool]) -> None:
    """Let other tasks run until the condition holds (a test fails if it never does)."""
    for _ in range(10_000):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("the condition never held")


@pytest.mark.parametrize(
    ("failures", "lock"),
    [
        (1, None),
        (4, None),
        (5, 1 * MINUTE),
        (6, None),
        (9, None),
        (10, 5 * MINUTE),
        (11, None),
        (14, None),
        (15, 30 * MINUTE),
        (16, None),
        (19, None),
        (20, 30 * MINUTE),
        (21, None),
        (24, None),
        (25, 30 * MINUTE),
        (100, 30 * MINUTE),
        (101, None),
    ],
)
def test_the_lockout_table(failures: int, lock: int | None) -> None:
    assert lock_ms_after(failures) == lock


def test_the_notice_is_due_at_10_failures_only() -> None:
    assert [n for n in range(1, 60) if notice_due(n)] == [10]


def test_the_parent_delay_starts_after_5_failures() -> None:
    assert not parent_delay_due(0)
    assert not parent_delay_due(4)
    assert parent_delay_due(5)
    assert parent_delay_due(50)
    assert lockout.PARENT_DELAY_MS == 30 * clock.SECOND


def test_a_lock_is_in_force_until_its_end_and_not_after() -> None:
    assert lock_end(None, 5, T) is None
    assert lock_end(T + 1, 5, T) == T + 1
    assert lock_end(T, 5, T) is None
    assert lock_end(T - 1, 5, T) is None


def test_a_lock_never_ends_later_than_its_length_from_now() -> None:
    """The clock was set back two hours after a 1-minute lock began: 1 minute is left, not 121."""
    stored_end = T + 1 * MINUTE
    now = T - 2 * 60 * MINUTE
    assert lock_end(stored_end, 5, now) == now + 1 * MINUTE
    assert lock_end(T + 5 * MINUTE, 10, now) == now + 5 * MINUTE
    assert lock_end(T + 30 * MINUTE, 15, now) == now + 30 * MINUTE
    # A count that set no lock of its own: at most the longest lock.
    assert lock_end(T + 10 * 60 * MINUTE, 7, now) == now + 30 * MINUTE
    assert longest_lock_ms(7) == 30 * MINUTE


def test_the_global_numbers() -> None:
    assert GLOBAL_LIMIT == 30
    assert lockout.GLOBAL_WINDOW_MS == MINUTE
    assert GLOBAL_DELAY_MS == 2 * clock.SECOND
    assert lockout.PARENT_MAX_WAITING == 3


async def fail_now(slow: GlobalSlowDown, sleep: FakeSleep, how_many: int) -> None:
    """Make failed attempts one after another."""
    for _ in range(how_many):
        async with slow.attempt(sleep) as tally:
            tally.failed = True


async def test_no_delay_up_to_30_failures_in_a_minute_then_each_attempt_is_delayed() -> None:
    with use_clock(FakeClock(T)) as fake:
        sleep = FakeSleep(fake)
        slow = GlobalSlowDown()
        await fail_now(slow, sleep, 29)
        async with slow.attempt(sleep) as tally:  # the 30th: not delayed
            tally.failed = True
        assert tally.waited_ms == 0
        assert sleep.waits == []
        assert slow.is_slowing_down()
        async with slow.attempt(sleep) as tally:  # the 31st
            pass
        assert tally.waited_ms == GLOBAL_DELAY_MS
        assert sleep.waits == [2.0]


async def test_only_failed_attempts_are_counted() -> None:
    with use_clock(FakeClock(T)) as fake:
        sleep = FakeSleep(fake)
        slow = GlobalSlowDown()
        for _ in range(40):
            async with slow.attempt(sleep):
                pass  # succeeded, or not counted
        assert slow.recent_failures() == 0
        assert slow.in_flight == 0
        assert sleep.waits == []


async def test_a_failure_is_counted_even_if_the_attempt_ends_with_an_error() -> None:
    with use_clock(FakeClock(T)) as fake:
        slow = GlobalSlowDown()
        with pytest.raises(RuntimeError):
            async with slow.attempt(FakeSleep(fake)) as tally:
                tally.failed = True
                raise RuntimeError("the database was busy")
        assert slow.recent_failures() == 1
        assert slow.in_flight == 0


async def test_the_slow_down_stops_once_the_failures_are_a_minute_old() -> None:
    with use_clock(FakeClock(T)) as fake:
        sleep = FakeSleep(fake)
        slow = GlobalSlowDown()
        await fail_now(slow, sleep, 30)
        fake.advance(MINUTE - 1)
        assert slow.is_slowing_down()
        fake.advance(1)
        assert not slow.is_slowing_down()
        async with slow.attempt(sleep) as tally:
            pass
        assert tally.waited_ms == 0
        assert sleep.waits == []


async def test_the_window_slides_failures_leave_it_one_by_one() -> None:
    with use_clock(FakeClock(T)) as fake:
        slow = GlobalSlowDown()
        for _ in range(30):
            slow.record_failure()
            fake.advance(1000)  # one a second
        assert slow.recent_failures() == 30
        fake.advance(30_000)  # the first one is now a minute old
        assert slow.recent_failures() == 29
        assert not slow.is_slowing_down()


async def test_delayed_attempts_wait_beside_each_other_not_in_a_queue() -> None:
    """Each delayed attempt waits its own 2 seconds, so nobody waits longer than one delay."""
    with use_clock(FakeClock(T)):
        slow = GlobalSlowDown()
        for _ in range(30):
            slow.record_failure()
        sleeping = 0
        most = 0
        release = asyncio.Event()
        waits: list[float] = []

        async def gate(seconds: float) -> None:
            nonlocal sleeping, most
            waits.append(seconds)
            sleeping += 1
            most = max(most, sleeping)
            await release.wait()
            sleeping -= 1

        async def one_attempt() -> int:
            async with slow.attempt(gate) as tally:
                return tally.waited_ms

        attempts = [asyncio.create_task(one_attempt()) for _ in range(5)]
        await until(lambda: sleeping == 5)
        assert most == 5  # all five are waiting at the same moment
        release.set()
        assert await asyncio.gather(*attempts) == [GLOBAL_DELAY_MS] * 5
        assert waits == [2.0] * 5


async def test_a_burst_is_slowed_down_while_it_is_in_flight() -> None:
    """200 attempts at once, before any has failed: the first 30 go, the other 170 wait."""
    with use_clock(FakeClock(T)):
        slow = GlobalSlowDown()
        release = asyncio.Event()
        started_checking = 0

        async def hold(seconds: float) -> None:
            await asyncio.sleep(0)

        async def one_attempt() -> int:
            nonlocal started_checking
            async with slow.attempt(hold) as tally:
                started_checking += 1
                await release.wait()  # the check takes a while
                tally.failed = True
                return tally.waited_ms

        attempts = [asyncio.create_task(one_attempt()) for _ in range(200)]
        await until(lambda: started_checking == 200)
        assert slow.in_flight == 200
        release.set()
        waited = await asyncio.gather(*attempts)
        assert waited.count(0) == 30
        assert waited.count(GLOBAL_DELAY_MS) == 170
        assert slow.in_flight == 0
        assert slow.recent_failures() == 200


async def test_failures_recorded_before_the_clock_was_set_back_are_dropped() -> None:
    with use_clock(FakeClock(T)) as fake:
        slow = GlobalSlowDown()
        for _ in range(30):
            slow.record_failure()
        fake.set(T - 10 * MINUTE)
        assert slow.recent_failures() == 0
