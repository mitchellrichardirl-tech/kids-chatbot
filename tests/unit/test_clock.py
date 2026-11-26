"""Level A: time (ARCHITECTURE.md 5.1 "Times"; 5.6, jobs run on elapsed time)."""

import time
from datetime import UTC, datetime

import pytest

from kidschat import clock
from kidschat.clock import (
    DAY,
    HOUR,
    MINUTE,
    SECOND,
    Clock,
    FakeClock,
    SystemClock,
    current_clock,
    elapsed_since,
    is_due,
    now_ms,
    to_display,
    to_iso_utc,
    use_clock,
)

pytestmark = pytest.mark.unit


def utc_ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    """Return the given UTC date and time as whole milliseconds since the epoch."""
    return int(datetime(year, month, day, hour, minute, second, tzinfo=UTC).timestamp()) * 1000


# 22 November 2026, 19:45:00 UTC, worked out independently of the code under test.
NOV_22_2026_1945_UTC = 1_795_376_700_000


def test_the_test_helper_agrees_with_a_known_value() -> None:
    assert utc_ms(2026, 11, 22, 19, 45) == NOV_22_2026_1945_UTC


# --- Units ---------------------------------------------------------------------------


def test_units_are_in_milliseconds() -> None:
    assert SECOND == 1000
    assert MINUTE == 60_000
    assert HOUR == 3_600_000
    assert DAY == 86_400_000


# --- Clocks --------------------------------------------------------------------------


def test_the_system_clock_gives_whole_milliseconds_close_to_real_time() -> None:
    before = time.time_ns() // 1_000_000
    value = SystemClock().now_ms()
    after = time.time_ns() // 1_000_000
    assert isinstance(value, int)
    assert before <= value <= after


def test_the_system_clock_is_in_use_by_default() -> None:
    assert isinstance(current_clock(), SystemClock)
    assert abs(now_ms() - time.time() * 1000) < 5 * SECOND


def test_a_fake_clock_stands_still_until_moved() -> None:
    fake = FakeClock(NOV_22_2026_1945_UTC)
    assert fake.now_ms() == NOV_22_2026_1945_UTC
    assert fake.now_ms() == NOV_22_2026_1945_UTC

    fake.advance(90 * SECOND)
    assert fake.now_ms() == NOV_22_2026_1945_UTC + 90_000

    fake.set(5)
    assert fake.now_ms() == 5


def test_a_fake_clock_starts_at_zero_unless_told_otherwise() -> None:
    assert FakeClock().now_ms() == 0


def test_a_fake_clock_does_not_advance_backwards() -> None:
    fake = FakeClock(1000)
    with pytest.raises(ValueError):
        fake.advance(-1)
    assert fake.now_ms() == 1000


NOT_WHOLE_MILLISECONDS = [1.5, 1000.0, True, False, None, "1000", float("nan")]


@pytest.mark.parametrize("ms", NOT_WHOLE_MILLISECONDS)
def test_a_fake_clock_is_set_in_whole_milliseconds_only(ms: object) -> None:
    fake = FakeClock(1000)
    with pytest.raises(TypeError, match="whole number of milliseconds"):
        fake.set(ms)  # type: ignore[arg-type]
    assert fake.now_ms() == 1000
    assert type(fake.now_ms()) is int


@pytest.mark.parametrize("ms", NOT_WHOLE_MILLISECONDS)
def test_a_fake_clock_advances_in_whole_milliseconds_only(ms: object) -> None:
    fake = FakeClock(1000)
    with pytest.raises(TypeError, match="whole number of milliseconds"):
        fake.advance(ms)  # type: ignore[arg-type]
    assert fake.now_ms() == 1000
    assert type(fake.now_ms()) is int


@pytest.mark.parametrize("ms", NOT_WHOLE_MILLISECONDS)
def test_a_fake_clock_starts_at_whole_milliseconds_only(ms: object) -> None:
    with pytest.raises(TypeError, match="whole number of milliseconds"):
        FakeClock(ms)  # type: ignore[arg-type]


def test_both_clocks_fit_the_clock_protocol() -> None:
    clocks: list[Clock] = [SystemClock(), FakeClock()]
    for each in clocks:
        assert isinstance(each.now_ms(), int)


def test_use_clock_replaces_the_clock_and_puts_it_back() -> None:
    original = current_clock()
    fake = FakeClock(1234)
    with use_clock(fake) as in_use:
        assert in_use is fake
        assert current_clock() is fake
        assert now_ms() == 1234
        fake.advance(HOUR)
        assert now_ms() == 1234 + HOUR
    assert current_clock() is original


def test_use_clock_puts_the_clock_back_after_an_error() -> None:
    original = current_clock()
    with pytest.raises(RuntimeError), use_clock(FakeClock(1)):
        raise RuntimeError
    assert current_clock() is original


def test_use_clock_can_be_nested() -> None:
    original = current_clock()
    outer, inner = FakeClock(1), FakeClock(2)
    with use_clock(outer):
        with use_clock(inner):
            assert now_ms() == 2
        assert now_ms() == 1
    assert current_clock() is original


# --- ISO 8601 in UTC -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("ms", "expected"),
    [
        (0, "1970-01-01T00:00:00.000Z"),
        (1, "1970-01-01T00:00:00.001Z"),
        (999, "1970-01-01T00:00:00.999Z"),
        (1000, "1970-01-01T00:00:01.000Z"),
        (NOV_22_2026_1945_UTC, "2026-11-22T19:45:00.000Z"),
        (NOV_22_2026_1945_UTC + 123, "2026-11-22T19:45:00.123Z"),
        (NOV_22_2026_1945_UTC - 1, "2026-11-22T19:44:59.999Z"),
        (-1, "1969-12-31T23:59:59.999Z"),
    ],
)
def test_to_iso_utc(ms: int, expected: str) -> None:
    assert to_iso_utc(ms) == expected


def test_to_iso_utc_is_exact_for_every_millisecond_of_a_second() -> None:
    for extra in range(1000):
        assert to_iso_utc(NOV_22_2026_1945_UTC + extra) == f"2026-11-22T19:45:00.{extra:03d}Z"


# --- Display in the household's time zone ---------------------------------------------


def test_display_in_winter_dublin_is_on_utc() -> None:
    assert to_display(NOV_22_2026_1945_UTC) == "22 Nov 2026, 19:45"
    assert to_display(utc_ms(2026, 1, 15, 8, 5)) == "15 Jan 2026, 08:05"


def test_display_in_summer_dublin_is_one_hour_ahead_of_utc() -> None:
    assert to_display(utc_ms(2026, 7, 15, 12, 0)) == "15 Jul 2026, 13:00"
    assert to_display(utc_ms(2026, 6, 1, 18, 45)) == "1 Jun 2026, 19:45"


def test_display_can_fall_on_the_next_day_in_summer() -> None:
    assert to_display(utc_ms(2026, 7, 31, 23, 30)) == "1 Aug 2026, 00:30"


def test_display_on_the_day_clocks_go_forward() -> None:
    # Sunday 29 March 2026: at 01:00 UTC the clocks in Ireland go from 01:00 to 02:00.
    assert to_display(utc_ms(2026, 3, 29, 0, 59)) == "29 Mar 2026, 00:59"
    assert to_display(utc_ms(2026, 3, 29, 1, 0)) == "29 Mar 2026, 02:00"
    assert to_display(utc_ms(2026, 3, 29, 12, 0)) == "29 Mar 2026, 13:00"


def test_display_on_the_day_clocks_go_back() -> None:
    # Sunday 25 October 2026: at 01:00 UTC the clocks in Ireland go from 02:00 back to 01:00.
    assert to_display(utc_ms(2026, 10, 25, 0, 30)) == "25 Oct 2026, 01:30"
    assert to_display(utc_ms(2026, 10, 25, 0, 59)) == "25 Oct 2026, 01:59"
    assert to_display(utc_ms(2026, 10, 25, 1, 0)) == "25 Oct 2026, 01:00"
    assert to_display(utc_ms(2026, 10, 25, 1, 30)) == "25 Oct 2026, 01:30"
    assert to_display(utc_ms(2026, 10, 25, 12, 0)) == "25 Oct 2026, 12:00"


def test_display_leaves_out_seconds_and_milliseconds() -> None:
    assert to_display(NOV_22_2026_1945_UTC + 59 * SECOND + 999) == "22 Nov 2026, 19:45"


def test_display_names_every_month_in_english() -> None:
    names = [to_display(utc_ms(2026, month, 10, 12, 0)).split()[1] for month in range(1, 13)]
    assert names == "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def test_display_in_another_time_zone() -> None:
    assert to_display(NOV_22_2026_1945_UTC, tz="UTC") == "22 Nov 2026, 19:45"
    assert to_display(NOV_22_2026_1945_UTC, tz="America/New_York") == "22 Nov 2026, 14:45"
    assert to_display(utc_ms(2026, 7, 15, 12, 0), tz="UTC") == "15 Jul 2026, 12:00"


def test_the_default_time_zone_is_the_households() -> None:
    assert clock.HOUSEHOLD_TIME_ZONE == "Europe/Dublin"


# --- Elapsed time ----------------------------------------------------------------------


def test_elapsed_since_uses_the_clock_in_use() -> None:
    with use_clock(FakeClock(10_000)) as fake:
        assert elapsed_since(10_000) == 0
        assert elapsed_since(4_000) == 6_000
        fake.advance(500)
        assert elapsed_since(4_000) == 6_500


def test_elapsed_since_is_negative_when_the_clock_has_been_set_back() -> None:
    with use_clock(FakeClock(10_000)):
        assert elapsed_since(12_000) == -2_000


def test_a_job_that_has_never_run_is_due() -> None:
    with use_clock(FakeClock(NOV_22_2026_1945_UTC)):
        assert is_due(None, DAY)


def test_a_job_is_due_once_the_interval_has_passed_and_not_before() -> None:
    last_run = NOV_22_2026_1945_UTC
    with use_clock(FakeClock(last_run)) as fake:
        assert not is_due(last_run, DAY)
        fake.advance(DAY - 1)
        assert not is_due(last_run, DAY)
        fake.advance(1)
        assert is_due(last_run, DAY)
        fake.advance(3 * DAY)
        assert is_due(last_run, DAY)


def test_a_job_becomes_due_by_elapsed_time_not_by_time_of_day() -> None:
    # 5.6: "when 24 hours have passed since its last run ... never at a fixed time of day".
    last_run = utc_ms(2026, 11, 22, 3, 17)
    with use_clock(FakeClock(utc_ms(2026, 11, 23, 0, 0))) as fake:
        assert not is_due(last_run, DAY)  # a new day has begun, but only 20 h 43 min have passed
        fake.set(utc_ms(2026, 11, 23, 3, 17))
        assert is_due(last_run, DAY)


def test_a_job_is_due_by_elapsed_time_across_a_clock_change() -> None:
    # The day the clocks go back is 25 hours long on the wall; a job still waits 24 hours.
    last_run = utc_ms(2026, 10, 24, 22, 0)
    with use_clock(FakeClock(last_run + 24 * HOUR - 1)) as fake:
        assert not is_due(last_run, DAY)
        fake.advance(1)
        assert is_due(last_run, DAY)


def test_a_job_whose_last_run_is_ahead_of_the_clock_is_due() -> None:
    with use_clock(FakeClock(NOV_22_2026_1945_UTC)):
        assert is_due(NOV_22_2026_1945_UTC + 1, DAY)
        assert is_due(NOV_22_2026_1945_UTC + 30 * DAY, DAY)
