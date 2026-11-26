"""Level A: account operations (ARCHITECTURE.md 7.4, 5.3, 4.4 "Accounts and sessions", 7.5, 6.2).

Each test uses a real database file in a temporary folder, with the real migrations,
and real Argon2id with the cheap parameters that only tests use (hashing.py). The
lockout table, the delays and the slow-down are tested end to end in
tests/integration/test_signin_lockout.py. Every PIN, password and name is made up.
"""

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from kidschat.accounts.credentials import RuleId
from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import (
    NAME_MAX_LENGTH,
    AccountNotFound,
    AccountService,
    ConfirmPurpose,
    CredentialRejected,
    InvalidBand,
    InvalidName,
    NameProblem,
    NotAChatAccount,
    ParentAccountExists,
    SignInOutcome,
    clean_name,
)
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.archive.schema import AccountKind, AccountStatus, Band, CredentialKind
from kidschat.clock import FakeClock, use_clock
from kidschat.logs import Sensitive, capture
from kidschat.sides import Side

pytestmark = pytest.mark.unit

T = 1_800_000_000_000

PARENT_PASSWORD = "correct-horse-zq7-parent"  # made up, 24 characters
NEW_PARENT_PASSWORD = "another-zq7-parent-phrase"
PIN = "4739"
OTHER_PIN = "5839"
WRONG_PIN = "8264"
PASSWORD = "zq7-kite-lemon"
S = Sensitive


class FakeSleep:
    """Records each wait and moves the fake clock on by it, instead of really waiting."""

    def __init__(self, fake_clock: FakeClock) -> None:
        self.clock = fake_clock
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)


@dataclass
class World:
    db: Database
    service: AccountService
    clock: FakeClock
    sleep: FakeSleep


@pytest.fixture
def fake_clock() -> Iterator[FakeClock]:
    with use_clock(FakeClock(T)) as fake:
        yield fake  # type: ignore[misc]


@pytest.fixture
async def world(tmp_path: Path, fake_clock: FakeClock) -> AsyncIterator[World]:
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with Database(tmp_path / "kidschat.db") as db:
        migrate(db)
        sleep = FakeSleep(fake_clock)
        yield World(db, AccountService(db, hasher, sleep=sleep), fake_clock, sleep)
    hasher.close()


async def make_parent(world: World) -> int:
    return await world.service.create_parent_account(S(PARENT_PASSWORD))


async def make_child(
    world: World,
    name: str = "Aoife",
    *,
    pin: str = PIN,
    band: int = 1,
) -> int:
    return await world.service.create_chat_account(
        name, band=band, credential_kind=CredentialKind.PIN, credential=S(pin)
    )


def action_log(world: World) -> list[tuple[str, str | None, str | None]]:
    with world.db.read() as conn:
        return conn.execute(
            "SELECT action, target, detail FROM parent_action_log ORDER BY id"
        ).fetchall()


def account_row(world: World, account_id: int) -> dict[str, object]:
    with world.db.read() as conn:
        cursor = conn.execute("SELECT * FROM account WHERE id = ?", (account_id,))
        names = [column[0] for column in cursor.description]
        return dict(zip(names, cursor.fetchone(), strict=True))


def count(world: World, table: str) -> int:
    with world.db.read() as conn:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def add_session(world: World, account_id: int, id_hash: str, *, ended: bool = False) -> None:
    side = "parent" if account_row(world, account_id)["kind"] == "parent" else "family"
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO session (id_hash, account_id, side, device_label, created_at, "
            "last_activity_at, expires_at, ended_at) VALUES (?, ?, ?, 'Tablet', ?, ?, ?, ?)",
            (id_hash, account_id, side, T, T, T + 10**9, T if ended else None),
        )


def session_ends(world: World) -> dict[str, int | None]:
    with world.db.read() as conn:
        return dict(conn.execute("SELECT id_hash, ended_at FROM session").fetchall())


@contextmanager
def erasing_flags(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[bool]]:
    """Record the erasing flag of every write block the service opens."""
    flags: list[bool] = []
    real_write = world.db.write

    def recording_write(*, erasing: bool = False) -> AbstractContextManager[sqlite3.Connection]:
        flags.append(erasing)
        return real_write(erasing=erasing)

    monkeypatch.setattr(world.db, "write", recording_write)
    yield flags


# --- Creating the parent account -----------------------------------------------------


async def test_the_parent_account_is_created_password_only(world: World) -> None:
    parent_id = await make_parent(world)
    account = await world.service.get_account(parent_id)
    assert account is not None
    assert account.kind is AccountKind.PARENT
    assert account.credential_kind is CredentialKind.PASSWORD
    assert account.band is None
    assert account.display_name == "Parent"
    assert account.side is Side.PARENT
    assert account.created_at == account.updated_at == T
    row = account_row(world, parent_id)
    assert str(row["credential_hash"]).startswith("$argon2id$")
    assert PARENT_PASSWORD not in str(row["credential_hash"])
    assert await world.service.parent_account_id() == parent_id


async def test_there_is_only_one_parent_account(world: World) -> None:
    await make_parent(world)
    with pytest.raises(ParentAccountExists):
        await world.service.create_parent_account(S(NEW_PARENT_PASSWORD), display_name="Dad")
    assert count(world, "account") == 1
    assert len(action_log(world)) == 1


async def test_the_parent_password_needs_12_characters(world: World) -> None:
    with pytest.raises(CredentialRejected) as caught:
        await world.service.create_parent_account(S("zq7-eleven!"))
    assert [rule.id for rule in caught.value.failed] == [RuleId.PARENT_PASSWORD_LENGTH]
    assert "zq7-eleven!" not in str(caught.value)
    assert count(world, "account") == 0
    assert await world.service.parent_account_id() is None


async def test_the_parent_password_may_be_on_the_common_list(world: World) -> None:
    assert await world.service.create_parent_account(S("qwerty123456"))


async def test_creating_the_parent_account_is_logged_without_the_password(world: World) -> None:
    parent_id = await make_parent(world)
    assert action_log(world) == [
        ("account_change", f"parent account {parent_id}, Parent", "created, password")
    ]


# --- Creating chat accounts ---------------------------------------------------------------


async def test_a_chat_account_is_created_with_a_pin(world: World) -> None:
    child = await world.service.create_chat_account(
        "  Aoife ",
        band=Band.BAND_1,
        credential_kind=CredentialKind.PIN,
        credential=S(PIN),
        colour="teal",
        picture="fox",
    )
    account = await world.service.get_account(child)
    assert account is not None
    assert account.kind is AccountKind.CHAT
    assert account.display_name == "Aoife"  # trimmed
    assert account.band is Band.BAND_1
    assert account.credential_kind is CredentialKind.PIN
    assert (account.colour, account.picture) == ("teal", "fox")
    assert account.status is AccountStatus.ACTIVE
    assert not account.must_change
    assert account.failed_count == 0
    assert account.locked_until is None
    assert account.side is Side.FAMILY
    assert action_log(world) == [
        ("account_change", f"chat account {child}, Aoife", "created, band 1, PIN")
    ]


async def test_a_chat_account_is_created_with_a_password(world: World) -> None:
    child = await world.service.create_chat_account(
        "Cian", band=3, credential_kind=CredentialKind.PASSWORD, credential=S(PASSWORD)
    )
    result = await world.service.sign_in(child, S(PASSWORD), Side.FAMILY)
    assert result.outcome is SignInOutcome.OK
    assert action_log(world)[-1][2] == "created, band 3, password"


async def test_a_pin_that_breaks_the_rules_is_refused_with_every_rule_it_breaks(
    world: World,
) -> None:
    with pytest.raises(CredentialRejected) as caught:
        await make_child(world, pin="1234")
    assert {rule.id for rule in caught.value.failed} == {
        RuleId.PIN_NOT_A_PATTERN,
        RuleId.PIN_NOT_COMMON,
    }
    assert count(world, "account") == 0
    assert action_log(world) == []


async def test_a_common_password_is_refused_for_a_chat_account(world: World) -> None:
    with pytest.raises(CredentialRejected) as caught:
        await world.service.create_chat_account(
            "Cian", band=3, credential_kind=CredentialKind.PASSWORD, credential=S("Sunshine")
        )
    assert [rule.id for rule in caught.value.failed] == [RuleId.PASSWORD_NOT_COMMON]


@pytest.mark.parametrize("band", [0, 4, -1, True, "2", 2.0, None])
async def test_a_band_must_be_1_2_or_3(world: World, band: object) -> None:
    with pytest.raises(InvalidBand):
        await make_child(world, band=band)  # type: ignore[arg-type]
    assert count(world, "account") == 0


def test_a_name_is_trimmed_and_normalised() -> None:
    assert clean_name("  Siobha\u0301n\t") == "Siobh\u00e1n"


def test_a_name_may_be_1_to_30_characters() -> None:
    assert clean_name("A") == "A"
    assert clean_name("x" * NAME_MAX_LENGTH) == "x" * 30
    with pytest.raises(InvalidName) as caught:
        clean_name("x" * 31)
    assert caught.value.problem is NameProblem.TOO_LONG


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_an_empty_name_is_refused(name: str) -> None:
    with pytest.raises(InvalidName) as caught:
        clean_name(name)
    assert caught.value.problem is NameProblem.EMPTY


@pytest.mark.parametrize("name", ["Ao\nife", "Ao\x00ife", "Ao\u2028ife", "Ao\x1bife"])
def test_a_name_with_a_control_character_or_line_break_is_refused(name: str) -> None:
    with pytest.raises(InvalidName) as caught:
        clean_name(name)
    assert caught.value.problem is NameProblem.NOT_PRINTABLE


def test_a_name_must_be_text() -> None:
    with pytest.raises(TypeError):
        clean_name(None)  # type: ignore[arg-type]


async def test_names_are_unique_ignoring_case(world: World) -> None:
    await make_parent(world)
    await make_child(world, "Aoife")
    for taken in ("aoife", "AOIFE", " Aoife ", "parent"):
        with pytest.raises(InvalidName) as caught:
            await make_child(world, taken, pin=OTHER_PIN)
        assert caught.value.problem is NameProblem.TAKEN
    assert count(world, "account") == 2


async def test_a_pin_or_password_must_arrive_wrapped_as_sensitive(world: World) -> None:
    with pytest.raises(TypeError, match="Sensitive"):
        await world.service.create_chat_account(
            "Aoife",
            band=1,
            credential_kind=CredentialKind.PIN,
            credential=PIN,  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError):
        await world.service.create_parent_account(PARENT_PASSWORD)  # type: ignore[arg-type]
    child = await make_child(world)
    with pytest.raises(TypeError):
        await world.service.sign_in(child, PIN, Side.FAMILY)  # type: ignore[arg-type]


async def test_accounts_are_listed_parent_first(world: World) -> None:
    first = await make_child(world, "Aoife")
    parent = await make_parent(world)
    second = await make_child(world, "Cian", pin=OTHER_PIN)
    listed = await world.service.list_accounts()
    assert [account.id for account in listed] == [parent, first, second]
    assert "credential_hash" not in repr(listed)
    assert "$argon2" not in repr(listed)


async def test_an_unknown_account_reads_as_none(world: World) -> None:
    for impossible in (1, 0, -5, 2**70, True):
        assert await world.service.get_account(impossible) is None


async def test_kinds_sides_and_purposes_may_arrive_as_plain_names(world: World) -> None:
    """A form sends "pin", "password", "family" or "export" as plain text."""
    parent = await make_parent(world)
    child = await world.service.create_chat_account(
        "Aoife",
        band=1,
        credential_kind="pin",
        credential=S(PIN),  # type: ignore[arg-type]
    )
    account = await world.service.get_account(child)
    assert account is not None and account.credential_kind is CredentialKind.PIN
    assert account_row(world, child)["credential_kind"] == "pin"
    # An 8-digit PIN is a PIN with the plain name too, not a password.
    with pytest.raises(CredentialRejected) as caught:
        await world.service.create_chat_account(
            "Cian",
            band=1,
            credential_kind="pin",
            credential=S("zq7#mvbx"),  # type: ignore[arg-type]
        )
    assert [rule.id for rule in caught.value.failed] == [RuleId.PIN_FORM]
    assert (await world.service.sign_in(child, S(PIN), "family")).accepted  # type: ignore[arg-type]
    await world.service.reset_credential(child, S(PASSWORD), kind="password")  # type: ignore[arg-type]
    account = await world.service.get_account(child)
    assert account is not None and account.credential_kind is CredentialKind.PASSWORD
    result = await world.service.change_credential(
        child,
        S(PASSWORD),
        S("6150"),
        new_kind="pin",  # type: ignore[arg-type]
    )
    assert result.outcome is SignInOutcome.OK
    assert account_row(world, child)["credential_kind"] == "pin"
    confirmed = await world.service.confirm_parent_password(S(PARENT_PASSWORD), "export")  # type: ignore[arg-type]
    assert confirmed.accepted
    assert parent


@pytest.mark.parametrize("unknown", ["PIN", "card"])
async def test_an_unknown_kind_is_refused_before_anything_is_written(
    world: World, unknown: str
) -> None:
    await make_parent(world)
    child = await make_child(world)
    rows = count(world, "account")
    entries = action_log(world)
    with pytest.raises(ValueError):
        await world.service.create_chat_account(
            "Cian",
            band=1,
            credential_kind=unknown,
            credential=S(OTHER_PIN),  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        await world.service.reset_credential(child, S(OTHER_PIN), kind=unknown)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await world.service.change_credential(child, S(PIN), S(OTHER_PIN), new_kind=unknown)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await world.service.sign_in(child, S(PIN), "FAMILY")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await world.service.confirm_parent_password(S(PARENT_PASSWORD), "delete everything")  # type: ignore[arg-type]
    assert count(world, "account") == rows
    assert action_log(world) == entries
    assert account_row(world, child)["failed_count"] == 0


# --- Disable and enable -----------------------------------------------------------------


async def test_a_disabled_account_cannot_sign_in_and_its_sessions_end(world: World) -> None:
    await make_parent(world)
    child = await make_child(world)
    other = await make_child(world, "Cian", pin=OTHER_PIN)
    add_session(world, child, "a" * 64)
    add_session(world, child, "b" * 64)
    add_session(world, child, "c" * 64, ended=True)
    add_session(world, other, "d" * 64)
    world.clock.advance(5000)

    await world.service.disable(child)

    account = await world.service.get_account(child)
    assert account is not None and account.status is AccountStatus.DISABLED
    assert account.updated_at == T + 5000
    assert session_ends(world) == {
        "a" * 64: T + 5000,
        "b" * 64: T + 5000,
        "c" * 64: T,
        "d" * 64: None,
    }
    assert count(world, "session") == 4  # ended, not deleted (5.3)
    target = f"chat account {child}, Aoife"
    assert action_log(world)[-2:] == [
        ("account_change", target, "disabled"),
        ("sessions_ended", target, "2 sessions ended"),
    ]
    result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.DISABLED
    assert not result.accepted


async def test_a_disabled_account_with_no_sessions_logs_no_sessions_ended(world: World) -> None:
    child = await make_child(world)
    await world.service.disable(child)
    assert [entry[0] for entry in action_log(world)] == ["account_change", "account_change"]


async def test_disabling_twice_changes_nothing_the_second_time(world: World) -> None:
    child = await make_child(world)
    await world.service.disable(child)
    entries = action_log(world)
    await world.service.disable(child)
    assert action_log(world) == entries


async def test_an_enabled_account_can_sign_in_again(world: World) -> None:
    child = await make_child(world)
    await world.service.disable(child)
    await world.service.enable(child)
    assert action_log(world)[-1] == ("account_change", f"chat account {child}, Aoife", "enabled")
    result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.OK


async def test_the_parent_account_cannot_be_disabled(world: World) -> None:
    parent = await make_parent(world)
    with pytest.raises(NotAChatAccount):
        await world.service.disable(parent)
    with pytest.raises(AccountNotFound):
        await world.service.disable(999)


async def test_a_disabled_attempt_is_not_counted_as_a_failure_of_the_account(
    world: World,
) -> None:
    child = await make_child(world)
    await world.service.disable(child)
    await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    assert account_row(world, child)["failed_count"] == 0
    assert count(world, "signin_failure") == 0


# --- Band -------------------------------------------------------------------------------


async def test_the_parent_moves_a_child_up_a_band(world: World) -> None:
    child = await make_child(world, band=1)
    world.clock.advance(1000)
    await world.service.set_band(child, 2)
    account = await world.service.get_account(child)
    assert account is not None and account.band is Band.BAND_2
    assert account.updated_at == T + 1000
    assert action_log(world)[-1] == (
        "account_change",
        f"chat account {child}, Aoife",
        "band 1 to 2",
    )


async def test_setting_the_same_band_changes_nothing(world: World) -> None:
    child = await make_child(world, band=2)
    entries = action_log(world)
    await world.service.set_band(child, Band.BAND_2)
    assert action_log(world) == entries


async def test_the_parent_account_has_no_band(world: World) -> None:
    parent = await make_parent(world)
    with pytest.raises(NotAChatAccount):
        await world.service.set_band(parent, 3)
    child = await make_child(world)
    with pytest.raises(InvalidBand):
        await world.service.set_band(child, 4)


# --- Ending sessions ----------------------------------------------------------------------


async def test_the_parent_ends_all_of_an_accounts_sessions(world: World) -> None:
    child = await make_child(world)
    add_session(world, child, "a" * 64)
    add_session(world, child, "b" * 64)
    assert await world.service.end_sessions(child) == 2
    assert set(session_ends(world).values()) == {T}
    assert action_log(world)[-1] == (
        "sessions_ended",
        f"chat account {child}, Aoife",
        "2 sessions ended",
    )
    assert await world.service.end_sessions(child) == 0
    assert action_log(world)[-1][2] == "0 sessions ended"
    with pytest.raises(AccountNotFound):
        await world.service.end_sessions(12345)


async def test_the_parent_can_end_the_parent_accounts_own_sessions(world: World) -> None:
    parent = await make_parent(world)
    add_session(world, parent, "p" * 64)
    assert await world.service.end_sessions(parent) == 1
    assert action_log(world)[-1][2] == "1 session ended"


# --- Reset by the parent --------------------------------------------------------------------


async def test_a_reset_sets_a_temporary_pin_that_must_be_changed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    add_session(world, child, "a" * 64)
    for _ in range(5):
        await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    assert account_row(world, child)["locked_until"] is not None

    with erasing_flags(world, monkeypatch) as flags:
        await world.service.reset_credential(child, S(OTHER_PIN))
    assert flags == [True]  # the old hash is replaced: an erasing write

    row = account_row(world, child)
    assert row["must_change"] == 1
    assert row["failed_count"] == 0
    assert row["locked_until"] is None
    assert session_ends(world) == {"a" * 64: T}
    target = f"chat account {child}, Aoife"
    assert action_log(world)[-2:] == [
        ("reset", target, "PIN reset; to be changed at the next sign-in"),
        ("sessions_ended", target, "1 session ended"),
    ]
    old = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert old.outcome is SignInOutcome.WRONG
    new = await world.service.sign_in(child, S(OTHER_PIN), Side.FAMILY)
    assert new.outcome is SignInOutcome.MUST_CHANGE
    assert new.accepted


async def test_a_temporary_pin_must_meet_the_same_rules(world: World) -> None:
    child = await make_child(world)
    before = account_row(world, child)
    with pytest.raises(CredentialRejected) as caught:
        await world.service.reset_credential(child, S("0000"))
    assert RuleId.PIN_NOT_ALL_SAME in {rule.id for rule in caught.value.failed}
    assert account_row(world, child) == before


async def test_a_reset_can_switch_a_pin_to_a_password(world: World) -> None:
    child = await make_child(world)
    await world.service.reset_credential(child, S(PASSWORD), kind=CredentialKind.PASSWORD)
    account = await world.service.get_account(child)
    assert account is not None and account.credential_kind is CredentialKind.PASSWORD
    assert action_log(world)[-1][2] == "password reset; to be changed at the next sign-in"
    result = await world.service.sign_in(child, S(PASSWORD), Side.FAMILY)
    assert result.outcome is SignInOutcome.MUST_CHANGE


async def test_the_parent_password_is_not_reset_here(world: World) -> None:
    parent = await make_parent(world)
    with pytest.raises(NotAChatAccount):
        await world.service.reset_credential(parent, S(NEW_PARENT_PASSWORD))
    with pytest.raises(AccountNotFound):
        await world.service.reset_credential(777, S(OTHER_PIN))


# --- Change by the child ----------------------------------------------------------------------


async def test_must_change_is_cleared_by_a_change(world: World, monkeypatch) -> None:
    child = await make_child(world)
    await world.service.reset_credential(child, S(OTHER_PIN))
    entries = len(action_log(world))
    with erasing_flags(world, monkeypatch) as flags:
        result = await world.service.change_credential(child, S(OTHER_PIN), S("6150"))
    assert result.outcome is SignInOutcome.OK
    assert flags[-1] is True  # the hash is replaced: an erasing write
    assert account_row(world, child)["must_change"] == 0
    assert (await world.service.sign_in(child, S("6150"), Side.FAMILY)).outcome is SignInOutcome.OK
    assert (await world.service.sign_in(child, S(OTHER_PIN), Side.FAMILY)).outcome is (
        SignInOutcome.WRONG
    )
    assert len(action_log(world)) == entries  # the child's own change is not a parent action


async def test_a_change_needs_the_current_pin(world: World) -> None:
    child = await make_child(world)
    result = await world.service.change_credential(child, S(WRONG_PIN), S("6150"))
    assert result.outcome is SignInOutcome.WRONG
    assert not result.accepted
    assert (await world.service.sign_in(child, S(PIN), Side.FAMILY)).outcome is SignInOutcome.OK


async def test_a_wrong_current_pin_counts_towards_the_lockout(world: World) -> None:
    child = await make_child(world)
    for _ in range(4):
        await world.service.change_credential(child, S(WRONG_PIN), S("6150"))
    assert account_row(world, child)["failed_count"] == 4
    assert count(world, "signin_failure") == 4
    fifth = await world.service.change_credential(child, S(WRONG_PIN), S("6150"))
    assert fifth.outcome is SignInOutcome.LOCKED
    # Locked: even the right current PIN does not change it now.
    locked = await world.service.change_credential(child, S(PIN), S("6150"))
    assert locked.outcome is SignInOutcome.LOCKED
    world.clock.advance(60_000)
    assert (await world.service.sign_in(child, S(PIN), Side.FAMILY)).outcome is SignInOutcome.OK


async def test_the_new_pin_must_meet_the_rules_and_is_checked_before_the_current_one(
    world: World,
) -> None:
    child = await make_child(world)
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_credential(child, S(WRONG_PIN), S("2222"))
    assert {rule.id for rule in caught.value.failed} == {
        RuleId.PIN_NOT_ALL_SAME,
        RuleId.PIN_NOT_COMMON,
    }
    assert account_row(world, child)["failed_count"] == 0  # the current one was not checked


async def test_the_new_pin_must_differ_from_the_current_one(world: World) -> None:
    child = await make_child(world)
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_credential(child, S(PIN), S(PIN))
    assert [rule.id for rule in caught.value.failed] == [RuleId.DIFFERENT_FROM_CURRENT]


async def test_the_current_one_cannot_be_kept_by_calling_it_the_other_kind(world: World) -> None:
    """After a parent reset the temporary one must go (7.4), whatever it is then called."""
    child = await make_child(world)
    await world.service.reset_credential(child, S("48205917"))
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_credential(
            child, S("48205917"), S("48205917"), new_kind=CredentialKind.PASSWORD
        )
    assert [rule.id for rule in caught.value.failed] == [RuleId.DIFFERENT_FROM_CURRENT]
    assert account_row(world, child)["must_change"] == 1


async def test_a_child_can_switch_from_a_pin_to_a_password(world: World) -> None:
    child = await make_child(world)
    world.clock.advance(1000)
    result = await world.service.change_credential(
        child, S(PIN), S(PASSWORD), new_kind=CredentialKind.PASSWORD
    )
    assert result.outcome is SignInOutcome.OK
    account = await world.service.get_account(child)
    assert account is not None and account.credential_kind is CredentialKind.PASSWORD
    assert account.updated_at == T + 1000  # a change to the account (choice 8)
    assert (await world.service.sign_in(child, S(PASSWORD), Side.FAMILY)).accepted


async def test_a_change_is_for_chat_accounts_and_the_parent_has_its_own(world: World) -> None:
    parent = await make_parent(world)
    with pytest.raises(NotAChatAccount):
        await world.service.change_credential(parent, S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD))


async def test_a_disabled_account_cannot_change_its_pin(world: World) -> None:
    child = await make_child(world)
    await world.service.disable(child)
    result = await world.service.change_credential(child, S(PIN), S("6150"))
    assert result.outcome is SignInOutcome.DISABLED


async def test_a_change_loses_to_a_reset_made_while_it_was_being_checked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    service = world.service
    real_hash = service._hasher.hash

    async def hash_then_reset(secret: Sensitive[str]) -> str:
        # The parent resets the PIN while the child's new one is being hashed.
        monkeypatch.setattr(service._hasher, "hash", real_hash)
        await service.reset_credential(child, S(OTHER_PIN))
        return await real_hash(secret)

    monkeypatch.setattr(service._hasher, "hash", hash_then_reset)
    result = await service.change_credential(child, S(PIN), S("6150"))
    assert not result.accepted
    assert (await service.sign_in(child, S(OTHER_PIN), Side.FAMILY)).outcome is (
        SignInOutcome.MUST_CHANGE
    )


async def test_lifting_a_lock_that_is_not_there_changes_nothing(world: World) -> None:
    child = await make_child(world)
    entries = action_log(world)
    await world.service.lift_lock(child)
    assert action_log(world) == entries


# --- Changes made while an attempt is being checked ------------------------------------------


@contextmanager
def during_check(
    world: World, monkeypatch: pytest.MonkeyPatch, action: Callable[[], Awaitable[object]]
) -> Iterator[None]:
    """Run `action` (a coroutine function) once, while the next PIN is being checked."""
    hasher = world.service._hasher
    real_verify = hasher.verify

    async def verify_then_act(stored_hash: str, secret: Sensitive[str]) -> bool:
        monkeypatch.setattr(hasher, "verify", real_verify)
        matches = await real_verify(stored_hash, secret)
        await action()
        return matches

    monkeypatch.setattr(hasher, "verify", verify_then_act)
    yield


async def test_an_account_disabled_while_its_pin_is_checked_is_not_signed_in(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    with during_check(world, monkeypatch, lambda: world.service.disable(child)):
        result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.DISABLED


async def test_a_pin_reset_while_it_is_checked_no_longer_signs_in(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    with during_check(
        world, monkeypatch, lambda: world.service.reset_credential(child, S(OTHER_PIN))
    ):
        result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.WRONG
    assert account_row(world, child)["failed_count"] == 0  # not counted


async def delete_account(world: World, account_id: int) -> None:
    with world.db.write(erasing=True) as conn:
        conn.execute("DELETE FROM account WHERE id = ?", (account_id,))


@pytest.mark.parametrize("pin", [PIN, WRONG_PIN])
async def test_an_account_deleted_while_its_pin_is_checked_is_unknown(
    world: World, monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    child = await make_child(world)
    with during_check(world, monkeypatch, lambda: delete_account(world, child)):
        result = await world.service.sign_in(child, S(pin), Side.FAMILY)
    assert result.outcome is SignInOutcome.UNKNOWN_ACCOUNT
    assert count(world, "signin_failure") == 0


async def test_an_account_deleted_while_an_attempt_waits_its_turn_is_unknown(
    world: World,
) -> None:
    child = await make_child(world)
    # Another attempt on the same account is being checked: this one waits its turn.
    turn = world.service._lock_for(child)
    await turn.acquire()
    attempt = asyncio.create_task(world.service.sign_in(child, S(PIN), Side.FAMILY))
    await asyncio.sleep(0.05)  # it has found the account and is waiting
    await delete_account(world, child)
    turn.release()
    result = await attempt
    assert result.outcome is SignInOutcome.UNKNOWN_ACCOUNT


@pytest.mark.parametrize("change", ["disable", "delete"])
async def test_a_change_is_not_stored_for_an_account_disabled_or_deleted_meanwhile(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    child = await make_child(world)
    service = world.service
    real_hash = service._hasher.hash

    async def hash_then_change(secret: Sensitive[str]) -> str:
        if change == "disable":
            await service.disable(child)
        else:
            await delete_account(world, child)
        return await real_hash(secret)

    monkeypatch.setattr(service._hasher, "hash", hash_then_change)
    result = await service.change_credential(child, S(PIN), S("6150"))
    expected = SignInOutcome.DISABLED if change == "disable" else SignInOutcome.UNKNOWN_ACCOUNT
    assert result.outcome is expected
    assert not result.accepted


# --- The parent password ------------------------------------------------------------------


async def test_the_parent_changes_the_parent_password(world: World) -> None:
    parent = await make_parent(world)
    result = await world.service.change_parent_password(S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD))
    assert result.outcome is SignInOutcome.OK
    assert action_log(world)[-1] == (
        "account_change",
        f"parent account {parent}, Parent",
        "password changed",
    )
    assert (await world.service.sign_in(parent, S(NEW_PARENT_PASSWORD), Side.PARENT)).accepted
    old = await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.PARENT)
    assert old.outcome is SignInOutcome.WRONG


async def test_the_parent_password_change_needs_the_current_one_and_12_characters(
    world: World,
) -> None:
    parent = await make_parent(world)
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_parent_password(S(PARENT_PASSWORD), S("short-zq7"))
    assert [rule.id for rule in caught.value.failed] == [RuleId.PARENT_PASSWORD_LENGTH]
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_parent_password(S(PARENT_PASSWORD), S(PARENT_PASSWORD))
    assert [rule.id for rule in caught.value.failed] == [RuleId.DIFFERENT_FROM_CURRENT]
    wrong = await world.service.change_parent_password(
        S("not-the-zq7-password"), S(NEW_PARENT_PASSWORD)
    )
    assert wrong.outcome is SignInOutcome.WRONG
    assert action_log(world)[-1] == (
        "failed_sign_in",
        f"parent account {parent}, Parent",
        "wrong current password when changing it",
    )
    assert account_row(world, parent)["failed_count"] == 1


async def test_changing_the_parent_password_needs_a_parent_account(world: World) -> None:
    with pytest.raises(AccountNotFound):
        await world.service.change_parent_password(S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD))


# --- Sign-in: sides and unknown accounts ------------------------------------------------------


async def test_a_chat_account_signs_in_on_the_family_side_only(world: World) -> None:
    child = await make_child(world)
    assert (await world.service.sign_in(child, S(PIN), Side.FAMILY)).outcome is SignInOutcome.OK
    wrong_side = await world.service.sign_in(child, S(PIN), Side.PARENT)
    assert wrong_side.outcome is SignInOutcome.WRONG_SIDE
    assert not wrong_side.accepted


async def test_the_parent_account_signs_in_on_the_parent_side_only(world: World) -> None:
    parent = await make_parent(world)
    assert (await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.PARENT)).accepted
    wrong_side = await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.FAMILY)
    assert wrong_side.outcome is SignInOutcome.WRONG_SIDE


async def test_a_wrong_side_attempt_is_not_counted_against_the_account(world: World) -> None:
    child = await make_child(world)
    for _ in range(6):
        await world.service.sign_in(child, S(WRONG_PIN), Side.PARENT)
    assert account_row(world, child)["failed_count"] == 0
    assert count(world, "signin_failure") == 0


@contextmanager
def counting_hashes(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Record every hash and every check the service asks of its hasher."""
    calls: list[str] = []
    hasher = world.service._hasher
    real_hash, real_verify = hasher.hash, hasher.verify

    async def counting_hash(secret: Sensitive[str]) -> str:
        calls.append("hash")
        return await real_hash(secret)

    async def counting_verify(stored_hash: str, secret: Sensitive[str]) -> bool:
        calls.append("verify")
        return await real_verify(stored_hash, secret)

    monkeypatch.setattr(hasher, "hash", counting_hash)
    monkeypatch.setattr(hasher, "verify", counting_verify)
    yield calls


@pytest.mark.parametrize("account_id", [999, 0, -1, 2**70, True])
async def test_an_unknown_account_is_refused_at_once_without_a_hash(
    world: World, monkeypatch: pytest.MonkeyPatch, account_id: int
) -> None:
    with counting_hashes(world, monkeypatch) as calls:
        result = await world.service.sign_in(account_id, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.UNKNOWN_ACCOUNT
    assert calls == []
    assert world.service._slow_down.recent_failures() == 1  # counted all the same


async def test_disabled_and_wrong_side_attempts_are_refused_at_once_without_a_hash(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    parent = await make_parent(world)
    with counting_hashes(world, monkeypatch) as calls:
        wrong_side = await world.service.sign_in(child, S(PIN), Side.PARENT)
        parent_on_family = await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.FAMILY)
        await world.service.disable(child)
        disabled = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert wrong_side.outcome is SignInOutcome.WRONG_SIDE
    assert parent_on_family.outcome is SignInOutcome.WRONG_SIDE
    assert disabled.outcome is SignInOutcome.DISABLED
    assert calls == []
    assert world.service._slow_down.recent_failures() == 3


async def test_a_locked_attempt_is_refused_without_a_hash_and_not_counted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    for _ in range(5):
        await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    with counting_hashes(world, monkeypatch) as calls:
        result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.LOCKED
    assert calls == []
    assert world.service._slow_down.recent_failures() == 5


async def test_a_damaged_hash_is_a_wrong_attempt_and_is_logged_without_content(
    world: World,
) -> None:
    child = await make_child(world)
    with world.db.write(erasing=True) as conn:
        conn.execute("UPDATE account SET credential_hash = 'damaged-zq7' WHERE id = ?", (child,))
    with capture() as records:
        result = await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert result.outcome is SignInOutcome.WRONG
    assert [r["event"] for r in records if r["level"] == "error"] == ["credential_hash_unreadable"]
    assert "zq7" not in json.dumps(records)


# --- Parent sign-ins in the parent-action log ------------------------------------------------


async def test_the_parents_sign_ins_and_failures_are_in_the_parent_action_log(world: World) -> None:
    parent = await make_parent(world)
    await world.service.sign_in(parent, S("not-the-zq7-password"), Side.PARENT)
    await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.PARENT)
    target = f"parent account {parent}, Parent"
    assert action_log(world)[-2:] == [("failed_sign_in", target, None), ("sign_in", target, None)]
    with world.db.read() as conn:
        assert conn.execute("SELECT account_id, side FROM signin_failure").fetchall() == [
            (parent, "parent")
        ]


async def test_chat_sign_ins_are_not_in_the_parent_action_log(world: World) -> None:
    child = await make_child(world)
    entries = action_log(world)
    await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    await world.service.sign_in(child, S(PIN), Side.FAMILY)
    assert action_log(world) == entries
    with world.db.read() as conn:
        assert conn.execute("SELECT account_id, side, at FROM signin_failure").fetchall() == [
            (child, "family", T)
        ]


# --- Sessions ended by a change ------------------------------------------------------------


async def test_a_childs_change_ends_the_other_sessions_and_keeps_the_current_one(
    world: World,
) -> None:
    child = await make_child(world)
    other = await make_child(world, "Cian", pin=OTHER_PIN)
    add_session(world, child, "a" * 64)  # the tablet the child is changing it on
    add_session(world, child, "b" * 64)  # a phone left signed in
    add_session(world, other, "c" * 64)
    entries = action_log(world)
    world.clock.advance(1000)
    result = await world.service.change_credential(
        child, S(PIN), S("6150"), keep_session_id_hash="a" * 64
    )
    assert result.outcome is SignInOutcome.OK
    assert session_ends(world) == {"a" * 64: None, "b" * 64: T + 1000, "c" * 64: None}
    assert action_log(world) == entries  # not a parent action


async def test_a_change_without_a_session_to_keep_ends_them_all(world: World) -> None:
    child = await make_child(world)
    add_session(world, child, "a" * 64)
    await world.service.change_credential(child, S(PIN), S("6150"))
    assert session_ends(world) == {"a" * 64: T}


async def test_a_refused_change_ends_no_session(world: World) -> None:
    child = await make_child(world)
    add_session(world, child, "a" * 64)
    await world.service.change_credential(child, S(WRONG_PIN), S("6150"))
    assert session_ends(world) == {"a" * 64: None}


async def test_the_parents_change_ends_the_parents_other_sessions(world: World) -> None:
    parent = await make_parent(world)
    add_session(world, parent, "p" * 64)
    add_session(world, parent, "q" * 64)
    world.clock.advance(1000)
    await world.service.change_parent_password(
        S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD), keep_session_id_hash="p" * 64
    )
    assert session_ends(world) == {"p" * 64: None, "q" * 64: T + 1000}
    target = f"parent account {parent}, Parent"
    assert action_log(world)[-2:] == [
        ("account_change", target, "password changed"),
        ("sessions_ended", target, "1 session ended"),
    ]


async def test_a_parent_password_change_writes_no_sign_in_entry(world: World) -> None:
    await make_parent(world)
    await world.service.change_parent_password(S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD))
    assert [entry[0] for entry in action_log(world)] == ["account_change", "account_change"]


async def test_different_from_current_compares_the_normalised_forms(world: World) -> None:
    await make_parent(world)
    composed = "Siobh\u00e1n-zq7-parent"
    decomposed = "Siobha\u0301n-zq7-parent"
    await world.service.change_parent_password(S(PARENT_PASSWORD), S(composed))
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_parent_password(S(composed), S(decomposed))
    assert [rule.id for rule in caught.value.failed] == [RuleId.DIFFERENT_FROM_CURRENT]
    child = await world.service.create_chat_account(
        "Cian", band=2, credential_kind=CredentialKind.PASSWORD, credential=S("Sm\u00e9ara-zq7")
    )
    with pytest.raises(CredentialRejected) as caught:
        await world.service.change_credential(child, S("Sm\u00e9ara-zq7"), S("Sme\u0301ara-zq7"))
    assert [rule.id for rule in caught.value.failed] == [RuleId.DIFFERENT_FROM_CURRENT]


# --- The parent password again, before a deletion or an export ---------------------------


async def test_confirming_with_the_right_password_writes_no_entry(world: World) -> None:
    await make_parent(world)
    entries = action_log(world)
    result = await world.service.confirm_parent_password(S(PARENT_PASSWORD), ConfirmPurpose.EXPORT)
    assert result.outcome is SignInOutcome.OK
    assert action_log(world) == entries


@pytest.mark.parametrize(
    ("purpose", "detail"),
    [
        (ConfirmPurpose.DELETE, "wrong password when confirming a deletion"),
        (ConfirmPurpose.EXPORT, "wrong password when confirming an export"),
    ],
)
async def test_confirming_with_a_wrong_password_is_a_failed_sign_in(
    world: World, purpose: ConfirmPurpose, detail: str
) -> None:
    parent = await make_parent(world)
    result = await world.service.confirm_parent_password(S("wrong-zq7-password"), purpose)
    assert result.outcome is SignInOutcome.WRONG
    assert action_log(world)[-1] == ("failed_sign_in", f"parent account {parent}, Parent", detail)
    assert account_row(world, parent)["failed_count"] == 1
    assert count(world, "signin_failure") == 1


async def test_confirming_has_the_parent_delay_after_5_failures(world: World) -> None:
    await make_parent(world)
    for _ in range(5):
        await world.service.confirm_parent_password(S("wrong-zq7-password"), ConfirmPurpose.DELETE)
    assert world.sleep.waits == []
    result = await world.service.confirm_parent_password(S(PARENT_PASSWORD), ConfirmPurpose.DELETE)
    assert result.accepted
    assert world.sleep.waits == [30.0]


async def test_confirming_needs_a_parent_account(world: World) -> None:
    with pytest.raises(AccountNotFound):
        await world.service.confirm_parent_password(S(PARENT_PASSWORD), ConfirmPurpose.EXPORT)


# --- The parent-password reset at the host PC ------------------------------------------------


async def test_the_host_pc_reset_sets_a_new_parent_password(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = await make_parent(world)
    add_session(world, parent, "p" * 64)
    for _ in range(7):
        await world.service.sign_in(parent, S("wrong-zq7-password"), Side.PARENT)
    world.clock.advance(1000)
    now = world.clock.now_ms()
    with erasing_flags(world, monkeypatch) as flags:
        await world.service.reset_parent_password(S(NEW_PARENT_PASSWORD))
    assert flags == [True]
    row = account_row(world, parent)
    assert (row["failed_count"], row["locked_until"], row["must_change"]) == (0, None, 0)
    assert row["updated_at"] == now
    assert session_ends(world) == {"p" * 64: now}
    target = f"parent account {parent}, Parent"
    assert action_log(world)[-2:] == [
        ("reset", target, "password reset at the host PC"),
        ("sessions_ended", target, "1 session ended"),
    ]
    waits = len(world.sleep.waits)
    assert (await world.service.sign_in(parent, S(NEW_PARENT_PASSWORD), Side.PARENT)).accepted
    assert len(world.sleep.waits) == waits  # the delay ended with the reset
    old = await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.PARENT)
    assert old.outcome is SignInOutcome.WRONG


async def test_the_host_pc_reset_needs_12_characters_and_a_parent_account(world: World) -> None:
    with pytest.raises(CredentialRejected):
        await world.service.reset_parent_password(S("short-zq7"))
    with pytest.raises(AccountNotFound):
        await world.service.reset_parent_password(S(NEW_PARENT_PASSWORD))
    with pytest.raises(TypeError):
        await world.service.reset_parent_password(NEW_PARENT_PASSWORD)  # type: ignore[arg-type]


# --- A lock lifted while an attempt is being checked ---------------------------------------------


async def test_a_lock_lifted_during_a_check_is_not_undone_by_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = await make_child(world)
    for _ in range(4):
        await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    with during_check(world, monkeypatch, lambda: world.service.lift_lock(child)):
        result = await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
    # Counted from the lifted count (0), not from the 4 read before the check.
    assert result.outcome is SignInOutcome.WRONG
    assert account_row(world, child)["failed_count"] == 1
    assert account_row(world, child)["locked_until"] is None


# --- Nothing secret anywhere ----------------------------------------------------------------


async def test_no_pin_password_or_hash_reaches_the_log_or_the_parent_action_log(
    world: World,
) -> None:
    secrets = [PARENT_PASSWORD, NEW_PARENT_PASSWORD, PIN, OTHER_PIN, WRONG_PIN, PASSWORD, "6150"]
    with capture() as records:
        parent = await make_parent(world)
        child = await make_child(world)
        await world.service.sign_in(parent, S("wrong-zq7-password"), Side.PARENT)
        await world.service.sign_in(parent, S(PARENT_PASSWORD), Side.PARENT)
        await world.service.change_parent_password(S(PARENT_PASSWORD), S(NEW_PARENT_PASSWORD))
        for _ in range(10):
            await world.service.sign_in(child, S(WRONG_PIN), Side.FAMILY)
            world.clock.advance(10 * 60_000)  # past any lock
        await world.service.lift_lock(child)
        await world.service.reset_credential(child, S(OTHER_PIN))
        await world.service.change_credential(child, S(OTHER_PIN), S("6150"))
        await world.service.reset_credential(child, S(PASSWORD), kind=CredentialKind.PASSWORD)
    logged = json.dumps(records)
    with world.db.read() as conn:
        action_text = json.dumps(
            conn.execute("SELECT action, target, detail FROM parent_action_log").fetchall()
        )
    for text in (logged, action_text):
        for secret in secrets:
            assert secret not in text
        assert "argon2" not in text
    assert {record["event"] for record in records} >= {
        "account_created",
        "signin_checked",
        "security_notice_raised",
        "credential_reset",
        "credential_changed",
    }
