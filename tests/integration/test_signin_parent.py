"""Level B: wrong parent passwords are delayed, never locked (ARCHITECTURE.md 9.6, row T5).

Also: a sign-in with the production Argon2id parameters from start to finish, and the
re-hashing of a stored hash that has older parameters (7.4 "Storage"). Against a real
database file and real Argon2id. Delays go through a fake sleep that moves a fake
clock. Every password is made up.
"""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2 import extract_parameters

from kidschat.accounts.hashing import (
    CHEAP_PARAMETERS_FOR_TESTS_ONLY,
    CredentialHasher,
)
from kidschat.accounts.lockout import PARENT_DELAY_MS, GlobalSlowDown
from kidschat.accounts.service import AccountService, SignInOutcome, SignInResult
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.archive.schema import CredentialKind
from kidschat.clock import SECOND, FakeClock, use_clock
from kidschat.logs import Sensitive
from kidschat.sides import Side

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
PASSWORD = "zq7-parent-test-phrase"
WRONG = "zq7-not-the-password"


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
class Home:
    db: Database
    hasher: CredentialHasher
    service: AccountService
    clock: FakeClock
    sleep: FakeSleep
    parent: int

    async def attempt(self, password: str) -> SignInResult:
        return await self.service.sign_in(self.parent, Sensitive(password), Side.PARENT)

    def row(self) -> tuple[int, int | None]:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT failed_count, locked_until FROM account WHERE id = ?", (self.parent,)
            ).fetchone()

    def log_actions(self) -> list[str]:
        with self.db.read() as conn:
            return [
                row[0] for row in conn.execute("SELECT action FROM parent_action_log ORDER BY id")
            ]


@pytest.fixture
def fake_clock() -> Iterator[FakeClock]:
    with use_clock(FakeClock(T)) as fake:
        yield fake  # type: ignore[misc]


@pytest.fixture
async def home(tmp_path: Path, fake_clock: FakeClock) -> AsyncIterator[Home]:
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with Database(tmp_path / "kidschat.db") as db:
        migrate(db)
        sleep = FakeSleep(fake_clock)
        service = AccountService(db, hasher, sleep=sleep)
        parent = await service.create_parent_account(Sensitive(PASSWORD))
        yield Home(db, hasher, service, fake_clock, sleep, parent)
    hasher.close()


async def test_5_failures_are_not_delayed_and_each_one_after_is_delayed_30_seconds(
    home: Home,
) -> None:
    for _ in range(5):
        assert (await home.attempt(WRONG)).outcome is SignInOutcome.WRONG
    assert home.sleep.waits == []
    before = home.clock.now_ms()
    sixth = await home.attempt(WRONG)
    assert sixth.outcome is SignInOutcome.WRONG
    assert home.sleep.waits == [30.0]
    assert home.clock.now_ms() == before + 30 * SECOND
    await home.attempt(WRONG)
    assert home.sleep.waits == [30.0, 30.0]
    assert PARENT_DELAY_MS == 30 * SECOND


async def test_the_parent_account_is_never_locked(home: Home) -> None:
    for _ in range(40):
        result = await home.attempt(WRONG)
        assert result.outcome is SignInOutcome.WRONG
        assert result.locked_until is None
    assert home.row() == (40, None)
    # The right password still works, after the delay.
    result = await home.attempt(PASSWORD)
    assert result.outcome is SignInOutcome.OK
    assert home.sleep.waits[-1] == 30.0
    assert home.row() == (0, None)


async def test_a_success_ends_the_delay(home: Home) -> None:
    for _ in range(6):
        await home.attempt(WRONG)
    await home.attempt(PASSWORD)
    waits = len(home.sleep.waits)
    await home.attempt(WRONG)
    assert len(home.sleep.waits) == waits


async def test_delayed_attempts_sent_at_once_wait_beside_each_other(home: Home) -> None:
    for _ in range(5):
        await home.attempt(WRONG)
    virtual = VirtualSleep(home.clock)
    service = AccountService(home.db, home.hasher, sleep=virtual)
    attempts = [
        asyncio.create_task(service.sign_in(home.parent, Sensitive(WRONG), Side.PARENT))
        for _ in range(3)
    ]
    await until(lambda: virtual.sleeping == 3)
    before = home.clock.now_ms()
    virtual.advance(30 * SECOND)  # the three waits end together
    results = await asyncio.gather(*attempts)
    assert [r.outcome for r in results] == [SignInOutcome.WRONG] * 3
    assert home.clock.now_ms() == before + 30 * SECOND
    assert home.row() == (8, None)


async def test_a_flood_of_wrong_parent_passwords_cannot_hold_the_parent_up(home: Home) -> None:
    """100 wrong attempts at once: 3 wait, 97 are turned away; the parent gets in 30 s later."""
    for _ in range(5):
        await home.attempt(WRONG)
    virtual = VirtualSleep(home.clock)
    # A high global limit, so that this test is about the parent delay alone.
    service = AccountService(
        home.db, home.hasher, sleep=virtual, slow_down=GlobalSlowDown(limit=10_000)
    )
    flood = [
        asyncio.create_task(service.sign_in(home.parent, Sensitive(WRONG), Side.PARENT))
        for _ in range(100)
    ]
    await until(lambda: sum(task.done() for task in flood) == 97 and virtual.sleeping == 3)
    assert {task.result().outcome for task in flood if task.done()} == {SignInOutcome.BUSY}
    # While three are waiting, the parent is asked to try again shortly.
    busy = await service.sign_in(home.parent, Sensitive(PASSWORD), Side.PARENT)
    assert busy.outcome is SignInOutcome.BUSY
    virtual.advance(30 * SECOND)
    outcomes = [result.outcome for result in await asyncio.gather(*flood)]
    assert outcomes.count(SignInOutcome.WRONG) == 3
    assert outcomes.count(SignInOutcome.BUSY) == 97
    # The parent tries again: one delay of its own, then in.
    start = home.clock.now_ms()
    parent = asyncio.create_task(service.sign_in(home.parent, Sensitive(PASSWORD), Side.PARENT))
    await until(lambda: virtual.sleeping == 1)
    virtual.advance(30 * SECOND)
    assert (await parent).outcome is SignInOutcome.OK
    assert home.clock.now_ms() - start == 30 * SECOND
    # Turned-away attempts were neither checked nor counted nor logged as failures.
    assert home.log_actions().count("failed_sign_in") == 5 + 3
    with home.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM signin_failure").fetchone()[0] == 8


async def test_the_parent_account_never_gets_a_security_notice(home: Home) -> None:
    for _ in range(12):
        await home.attempt(WRONG)
    with home.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM security_notice").fetchone()[0] == 0
    assert home.row() == (12, None)


async def test_every_parent_failure_is_recorded_and_logged_for_the_parent(home: Home) -> None:
    for _ in range(7):
        await home.attempt(WRONG)
    await home.attempt(PASSWORD)
    with home.db.read() as conn:
        failures = conn.execute("SELECT account_id, side FROM signin_failure").fetchall()
        notices = conn.execute("SELECT count(*) FROM security_notice").fetchone()[0]
    assert failures == [(home.parent, "parent")] * 7
    assert notices == 0  # the notice of 7.4 is for chat accounts
    assert home.log_actions() == ["account_change"] + ["failed_sign_in"] * 7 + ["sign_in"]


async def test_a_sign_in_with_the_production_parameters(tmp_path: Path) -> None:
    """The default hasher, from creating the account to signing in. No fake clock."""
    hasher = CredentialHasher()
    try:
        with Database(tmp_path / "kidschat.db") as db:
            migrate(db)
            service = AccountService(db, hasher)
            child = await service.create_chat_account(
                "Aoife", band=1, credential_kind=CredentialKind.PIN, credential=Sensitive("4739")
            )
            with db.read() as conn:
                stored = conn.execute(
                    "SELECT credential_hash FROM account WHERE id = ?", (child,)
                ).fetchone()[0]
            assert stored.startswith("$argon2id$v=19$m=65536,t=3,p=1$")
            assert (await service.sign_in(child, Sensitive("4739"), Side.FAMILY)).accepted
            wrong = await service.sign_in(child, Sensitive("8264"), Side.FAMILY)
            assert wrong.outcome is SignInOutcome.WRONG
    finally:
        hasher.close()


async def test_an_older_hash_is_replaced_at_the_next_successful_sign_in(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The parent account was created with the cheap parameters: "older" ones.
    production = CredentialHasher()
    try:
        service = AccountService(home.db, production, sleep=home.sleep)
        wrong = await service.sign_in(home.parent, Sensitive(WRONG), Side.PARENT)
        assert wrong.outcome is SignInOutcome.WRONG
        with home.db.read() as conn:
            (before,) = conn.execute("SELECT credential_hash FROM account").fetchone()
        assert extract_parameters(before).memory_cost == CHEAP_PARAMETERS_FOR_TESTS_ONLY.memory_kib

        flags: list[bool] = []
        real_write = home.db.write

        def recording_write(*, erasing: bool = False) -> AbstractContextManager[sqlite3.Connection]:
            flags.append(erasing)
            return real_write(erasing=erasing)

        monkeypatch.setattr(home.db, "write", recording_write)
        assert (await service.sign_in(home.parent, Sensitive(PASSWORD), Side.PARENT)).accepted
        assert flags == [True]  # the old hash is replaced: an erasing write
        with home.db.read() as conn:
            (after,) = conn.execute("SELECT credential_hash FROM account").fetchone()
        assert after != before
        assert after.startswith("$argon2id$v=19$m=65536,t=3,p=1$")
        assert (await service.sign_in(home.parent, Sensitive(PASSWORD), Side.PARENT)).accepted
    finally:
        production.close()
