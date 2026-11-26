"""Level B: wrong PINs lock a chat account as 7.4 says (ARCHITECTURE.md 9.6, rows T3 and T4).

Against a real database file and real Argon2id (with the cheap parameters that only tests
use, so that twenty failures take no time; tests/integration/test_signin_parent.py signs
in with the production parameters). Delays go through a fake sleep that moves a fake
clock, so nothing really waits. The "too many tries" page and its helplines are pages
(BACKLOG.md M1-12); here the result LOCKED, with the end of the lock, is what that page
is shown from. Every PIN is made up.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.lockout import GLOBAL_DELAY_MS, GlobalSlowDown
from kidschat.accounts.service import AccountService, SignInOutcome, SignInResult
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.archive.schema import CredentialKind
from kidschat.clock import MINUTE, SECOND, FakeClock, use_clock
from kidschat.logs import Sensitive
from kidschat.sides import Side

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
PIN = "4739"
WRONG_PIN = "8264"


class FakeSleep:
    """Records each wait and moves the fake clock on by it, instead of really waiting."""

    def __init__(self, fake_clock: FakeClock) -> None:
        self.clock = fake_clock
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)


class VirtualSleep:
    """Waits in fake time, beside each other as real sleeps do.

    A sleeper wakes when the test moves the fake clock past its wake time with
    ``advance()``. Each wait is recorded with the name of the task that made it.
    """

    def __init__(self, fake_clock: FakeClock) -> None:
        self.clock = fake_clock
        self.waits: list[tuple[str, float]] = []
        self._sleepers: list[tuple[int, asyncio.Future[None]]] = []

    async def __call__(self, seconds: float) -> None:
        task = asyncio.current_task()
        self.waits.append((task.get_name() if task else "", seconds))
        wake_at = self.clock.now_ms() + round(seconds * 1000)
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((wake_at, future))
        await future

    @property
    def sleeping(self) -> int:
        return len(self._sleepers)

    def advance(self, ms: int) -> None:
        """Move the clock on and wake every sleeper whose time has come."""
        self.clock.advance(ms)
        now = self.clock.now_ms()
        due = [sleeper for sleeper in self._sleepers if sleeper[0] <= now]
        self._sleepers = [sleeper for sleeper in self._sleepers if sleeper[0] > now]
        for _, future in due:
            future.set_result(None)


async def until(condition: Callable[[], bool], timeout_s: float = 20.0) -> None:
    """Let other tasks and worker threads run until the condition holds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    for _ in range(1_000_000):
        if condition():
            return
        if loop.time() > deadline:
            break
        await asyncio.sleep(0.002)
    raise AssertionError("the condition never held")


@dataclass
class Family:
    path: Path
    db: Database
    hasher: CredentialHasher
    service: AccountService
    clock: FakeClock
    sleep: FakeSleep
    child: int
    parent: int

    async def wrong(self, account_id: int | None = None) -> SignInResult:
        return await self.service.sign_in(
            self.child if account_id is None else account_id, Sensitive(WRONG_PIN), Side.FAMILY
        )

    async def right(self) -> SignInResult:
        return await self.service.sign_in(self.child, Sensitive(PIN), Side.FAMILY)

    def row(self) -> tuple[int, int | None]:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT failed_count, locked_until FROM account WHERE id = ?", (self.child,)
            ).fetchone()

    def notices(self) -> list[tuple[str, int, int]]:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT kind, account_id, created_at FROM security_notice ORDER BY id"
            ).fetchall()

    def failures(self) -> int:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT count(*) FROM signin_failure WHERE account_id = ?", (self.child,)
            ).fetchone()[0]

    async def fail_times(self, times: int) -> list[SignInResult]:
        """Make that many wrong attempts that are really checked, waiting out any lock."""
        results = []
        for _ in range(times):
            _, locked_until = self.row()
            if locked_until is not None and locked_until > self.clock.now_ms():
                self.clock.set(locked_until)
            results.append(await self.wrong())
        return results


@pytest.fixture
def fake_clock() -> Iterator[FakeClock]:
    with use_clock(FakeClock(T)) as fake:
        yield fake  # type: ignore[misc]


@pytest.fixture
async def family(tmp_path: Path, fake_clock: FakeClock) -> AsyncIterator[Family]:
    path = tmp_path / "kidschat.db"
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with Database(path) as db:
        migrate(db)
        sleep = FakeSleep(fake_clock)
        service = AccountService(db, hasher, sleep=sleep)
        parent = await service.create_parent_account(Sensitive("zq7-parent-test-phrase"))
        child = await service.create_chat_account(
            "Aoife", band=1, credential_kind=CredentialKind.PIN, credential=Sensitive(PIN)
        )
        yield Family(path, db, hasher, service, fake_clock, sleep, child, parent)
    hasher.close()


# --- The table of 7.4 -----------------------------------------------------------------------


async def test_4_failures_do_not_lock_and_the_5th_locks_for_1_minute(family: Family) -> None:
    results = await family.fail_times(4)
    assert [r.outcome for r in results] == [SignInOutcome.WRONG] * 4
    assert family.row() == (4, None)
    fifth = await family.wrong()
    assert fifth.outcome is SignInOutcome.LOCKED
    assert fifth.locked_until == T + 1 * MINUTE
    assert family.row() == (5, T + 1 * MINUTE)


async def test_9_failures_then_the_10th_locks_for_5_minutes(family: Family) -> None:
    results = await family.fail_times(9)
    assert results[-1].outcome is SignInOutcome.WRONG
    assert family.row()[1] is None or family.row()[1] <= family.clock.now_ms()
    tenth = await family.wrong()
    assert tenth.outcome is SignInOutcome.LOCKED
    assert tenth.locked_until == family.clock.now_ms() + 5 * MINUTE


async def test_14_failures_then_the_15th_locks_for_30_minutes(family: Family) -> None:
    results = await family.fail_times(14)
    assert results[-1].outcome is SignInOutcome.WRONG
    fifteenth = await family.wrong()
    assert fifteenth.outcome is SignInOutcome.LOCKED
    assert fifteenth.locked_until == family.clock.now_ms() + 30 * MINUTE


async def test_19_failures_then_the_20th_locks_for_30_minutes_again(family: Family) -> None:
    results = await family.fail_times(19)
    assert results[-1].outcome is SignInOutcome.WRONG
    twentieth = await family.wrong()
    assert twentieth.outcome is SignInOutcome.LOCKED
    assert twentieth.locked_until == family.clock.now_ms() + 30 * MINUTE


async def test_the_whole_table_from_1_to_26(family: Family) -> None:
    locks = {}
    for failure in range(1, 27):
        (result,) = await family.fail_times(1)  # waits out any lock first
        if result.outcome is SignInOutcome.LOCKED:
            assert result.locked_until is not None
            locks[failure] = result.locked_until - family.clock.now_ms()
        else:
            assert result.outcome is SignInOutcome.WRONG
    assert locks == {
        5: 1 * MINUTE,
        10: 5 * MINUTE,
        15: 30 * MINUTE,
        20: 30 * MINUTE,
        25: 30 * MINUTE,
    }
    assert family.failures() == 26  # one signin_failure row for each


async def test_a_security_notice_appears_once_at_10_failures(family: Family) -> None:
    await family.fail_times(9)
    assert family.notices() == []
    await family.fail_times(1)
    assert family.notices() == [("repeated_failed_signins", family.child, family.clock.now_ms())]
    await family.fail_times(15)  # on to 25
    assert len(family.notices()) == 1


async def test_a_new_run_of_10_failures_after_a_success_raises_a_new_notice(
    family: Family,
) -> None:
    await family.fail_times(10)
    family.clock.advance(5 * MINUTE)
    assert (await family.right()).outcome is SignInOutcome.OK
    await family.fail_times(10)
    assert len(family.notices()) == 2


# --- While locked --------------------------------------------------------------------------


async def test_a_locked_account_refuses_even_the_right_pin_and_does_not_count(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    await family.fail_times(5)
    checks = []
    real_verify = family.hasher.verify

    async def counting_verify(stored_hash: str, secret: Sensitive[str]) -> bool:
        checks.append(1)
        return await real_verify(stored_hash, secret)

    monkeypatch.setattr(family.hasher, "verify", counting_verify)
    for _ in range(20):
        assert (await family.wrong()).outcome is SignInOutcome.LOCKED
    locked = await family.right()
    assert locked.outcome is SignInOutcome.LOCKED
    assert locked.locked_until == T + 1 * MINUTE
    assert checks == []  # not checked at all
    assert family.row() == (5, T + 1 * MINUTE)  # not counted
    assert family.failures() == 5


async def test_a_lock_expires_on_its_own(family: Family) -> None:
    await family.fail_times(5)
    family.clock.set(T + 1 * MINUTE - 1)
    account = await family.service.get_account(family.child)
    assert account is not None
    assert account.is_locked()
    assert not account.is_locked(T + 1 * MINUTE)
    assert (await family.right()).outcome is SignInOutcome.LOCKED
    family.clock.set(T + 1 * MINUTE)
    assert (await family.right()).outcome is SignInOutcome.OK
    assert family.row() == (0, None)


async def test_after_a_lock_expires_the_count_goes_on_to_the_next_threshold(
    family: Family,
) -> None:
    await family.fail_times(5)
    family.clock.set(T + 1 * MINUTE)
    sixth = await family.wrong()
    assert sixth.outcome is SignInOutcome.WRONG  # the count is 6: no lock until 10
    assert family.row() == (6, None)


async def test_the_parent_lifts_a_lock_at_once(family: Family) -> None:
    await family.fail_times(10)
    assert (await family.right()).outcome is SignInOutcome.LOCKED
    await family.service.lift_lock(family.child)
    assert family.row() == (0, None)
    assert (await family.right()).outcome is SignInOutcome.OK
    with family.db.read() as conn:
        entry = conn.execute(
            "SELECT action, target, detail FROM parent_action_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert entry == ("account_change", f"chat account {family.child}, Aoife", "sign-in lock lifted")


async def test_after_a_lifted_lock_the_count_starts_again(family: Family) -> None:
    await family.fail_times(10)
    await family.service.lift_lock(family.child)
    results = await family.fail_times(5)
    assert [r.outcome for r in results][-1] is SignInOutcome.LOCKED
    assert results[-1].locked_until == family.clock.now_ms() + 1 * MINUTE  # 5 again, not 15


async def test_a_success_resets_the_count(family: Family) -> None:
    await family.fail_times(4)
    assert (await family.right()).outcome is SignInOutcome.OK
    assert family.row() == (0, None)
    results = await family.fail_times(4)
    assert all(r.outcome is SignInOutcome.WRONG for r in results)  # no lock at 4 again


async def test_a_restart_keeps_the_lock(family: Family) -> None:
    """5.3: the count and the lock are stored, so that a restart does not clear a lock."""
    await family.fail_times(10)
    family.db.close()
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    try:
        with Database(family.path) as reopened:
            service = AccountService(reopened, hasher, sleep=family.sleep)
            result = await service.sign_in(family.child, Sensitive(PIN), Side.FAMILY)
            assert result.outcome is SignInOutcome.LOCKED
            assert result.locked_until == family.clock.now_ms() + 5 * MINUTE
            family.clock.advance(5 * MINUTE)
            assert (await service.sign_in(family.child, Sensitive(PIN), Side.FAMILY)).accepted
    finally:
        hasher.close()


async def test_many_attempts_at_once_cannot_get_past_the_lock(family: Family) -> None:
    """Attempts on one account are checked one at a time, so only 5 are ever checked."""
    results = await asyncio.gather(*(family.wrong() for _ in range(25)))
    outcomes = [r.outcome for r in results]
    assert outcomes.count(SignInOutcome.WRONG) == 4
    assert outcomes.count(SignInOutcome.LOCKED) == 21
    assert family.row() == (5, T + 1 * MINUTE)
    assert family.failures() == 5


async def test_a_locked_account_does_not_lock_the_others(family: Family) -> None:
    other = await family.service.create_chat_account(
        "Cian", band=2, credential_kind=CredentialKind.PIN, credential=Sensitive("5839")
    )
    await family.fail_times(5)
    assert (await family.service.sign_in(other, Sensitive("5839"), Side.FAMILY)).accepted


# --- The global slow-down --------------------------------------------------------------------


async def make_children(family: Family, how_many: int) -> list[int]:
    return [
        await family.service.create_chat_account(
            f"Child {n}",
            band=1,
            credential_kind=CredentialKind.PIN,
            credential=Sensitive("5839"),
        )
        for n in range(how_many)
    ]


async def test_beyond_30_failures_a_minute_each_attempt_is_delayed_not_refused(
    family: Family,
) -> None:
    children = await make_children(family, 8)
    # 4 wrong attempts on each of 8 accounts would be 32; stop at 30, none of them locked.
    attempts = [child for child in children for _ in range(4)][:30]
    for child in attempts:
        result = await family.wrong(child)
        assert result.outcome is SignInOutcome.WRONG
    assert family.sleep.waits == []
    start = family.clock.now_ms()
    # The 31st attempt, on another account with the right PIN: delayed, then accepted.
    result = await family.right()
    assert result.outcome is SignInOutcome.OK
    assert family.sleep.waits == [GLOBAL_DELAY_MS / 1000]
    assert family.clock.now_ms() == start + 2 * SECOND


async def test_the_slow_down_stops_after_the_minute(family: Family) -> None:
    children = await make_children(family, 8)
    for child in [child for child in children for _ in range(4)][:30]:
        await family.wrong(child)
    family.clock.advance(1 * MINUTE)
    assert (await family.right()).outcome is SignInOutcome.OK
    assert family.sleep.waits == []


async def test_unknown_accounts_count_towards_the_slow_down(family: Family) -> None:
    for missing in range(1000, 1030):
        result = await family.wrong(missing)
        assert result.outcome is SignInOutcome.UNKNOWN_ACCOUNT
    await family.right()
    assert family.sleep.waits == [GLOBAL_DELAY_MS / 1000]


async def test_locked_attempts_do_not_count_towards_the_slow_down(family: Family) -> None:
    slow_down = GlobalSlowDown()
    service = AccountService(family.db, family.hasher, sleep=family.sleep, slow_down=slow_down)
    for _ in range(5):
        await service.sign_in(family.child, Sensitive(WRONG_PIN), Side.FAMILY)
    for _ in range(40):
        result = await service.sign_in(family.child, Sensitive(WRONG_PIN), Side.FAMILY)
        assert result.outcome is SignInOutcome.LOCKED
    assert slow_down.recent_failures() == 5
    assert family.sleep.waits == []


async def test_a_flood_makes_a_real_sign_in_wait_no_more_than_one_delay(family: Family) -> None:
    """An attacker keeping 50 attempts in flight holds a child and the parent 2 s, no more."""
    virtual = VirtualSleep(family.clock)
    service = AccountService(family.db, family.hasher, sleep=virtual)
    for missing in range(1000, 1030):  # 30 failures: the slow-down is on
        await service.sign_in(missing, Sensitive(WRONG_PIN), Side.FAMILY)
    flood = [
        asyncio.create_task(
            service.sign_in(2000 + n, Sensitive(WRONG_PIN), Side.FAMILY), name=f"flood-{n}"
        )
        for n in range(50)
    ]
    await until(lambda: virtual.sleeping == 50)
    child = asyncio.create_task(
        service.sign_in(family.child, Sensitive(PIN), Side.FAMILY), name="child"
    )
    parent = asyncio.create_task(
        service.sign_in(family.parent, Sensitive("zq7-parent-test-phrase"), Side.PARENT),
        name="parent",
    )
    await until(lambda: virtual.sleeping == 52)
    start = family.clock.now_ms()
    virtual.advance(GLOBAL_DELAY_MS)  # one delay: everybody waiting wakes together
    assert (await child).outcome is SignInOutcome.OK
    assert (await parent).outcome is SignInOutcome.OK
    assert family.clock.now_ms() - start == GLOBAL_DELAY_MS
    assert [seconds for name, seconds in virtual.waits if name == "child"] == [2.0]
    assert [seconds for name, seconds in virtual.waits if name == "parent"] == [2.0]
    outcomes = {result.outcome for result in await asyncio.gather(*flood)}
    assert outcomes == {SignInOutcome.UNKNOWN_ACCOUNT}


async def test_a_burst_sent_at_once_is_slowed_down_too(family: Family) -> None:
    """200 attempts at once, before any has failed: the first 30 go, the other 170 wait."""
    virtual = VirtualSleep(family.clock)
    service = AccountService(family.db, family.hasher, sleep=virtual)
    burst = [
        asyncio.create_task(service.sign_in(5000 + n, Sensitive(WRONG_PIN), Side.FAMILY))
        for n in range(200)
    ]
    await until(lambda: sum(task.done() for task in burst) == 30 and virtual.sleeping == 170)
    virtual.advance(GLOBAL_DELAY_MS)
    await asyncio.gather(*burst)
    assert len(virtual.waits) == 170
    assert service._slow_down.recent_failures() == 200


async def test_setting_the_clock_back_does_not_lengthen_a_lock(family: Family) -> None:
    """m1: set back 2 hours after a 1-minute lock began, 1 minute is left, not 121."""
    await family.fail_times(5)
    family.clock.set(T - 2 * 60 * MINUTE)
    account = await family.service.get_account(family.child)
    assert account is not None
    assert account.lock_end() == family.clock.now_ms() + 1 * MINUTE
    locked = await family.right()
    assert locked.outcome is SignInOutcome.LOCKED
    assert locked.locked_until == family.clock.now_ms() + 1 * MINUTE
    assert family.row() == (5, family.clock.now_ms() + 1 * MINUTE)  # the end is stored
    family.clock.advance(1 * MINUTE)
    assert (await family.right()).outcome is SignInOutcome.OK
