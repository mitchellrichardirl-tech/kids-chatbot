"""Level A: the session rules (ARCHITECTURE.md 7.5, 5.3) — part 1 of BACKLOG.md M1-06.

Against a real database file, with a fake clock. The accounts are put in with plain SQL:
how an account is made and a PIN checked is tested with the accounts (M1-04).
"""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.accounts import sessions as sessions_module
from kidschat.accounts.sessions import (
    CHAT_IDLE_MS,
    CHAT_MAX_MS,
    PARENT_IDLE_MS,
    PARENT_MAX_MS,
    SessionRefused,
    Sessions,
    SessionState,
)
from kidschat.archive.db import Database
from kidschat.clock import DAY, HOUR, MINUTE, FakeClock, use_clock
from kidschat.logs import Sensitive, capture
from kidschat.sides import Side
from kidschat.startup import DATABASE_FILE, open_archive

pytestmark = pytest.mark.unit

T = 1_800_000_000_000
PARENT, AOIFE, CILLIAN, DISABLED = 1, 2, 3, 4
TABLET = "Galaxy Tab · Chrome"


@pytest.fixture
def now() -> Iterator[FakeClock]:
    fake = FakeClock(T)
    with use_clock(fake):
        yield fake


@pytest.fixture
def db(tmp_path: Path, now: FakeClock) -> Iterator[Database]:
    with open_archive(tmp_path) as database:
        with database.write() as conn:
            for account_id, kind, name, band, status in (
                (PARENT, "parent", "Parent", None, "active"),
                (AOIFE, "chat", "Aoife", 1, "active"),
                (CILLIAN, "chat", "Cillian", 2, "active"),
                (DISABLED, "chat", "Niamh", 3, "disabled"),
            ):
                conn.execute(
                    "INSERT INTO account (id, kind, display_name, band, credential_kind, "
                    "credential_hash, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'password', 'not-a-real-hash', ?, ?, ?)",
                    (account_id, kind, name, band, status, T, T),
                )
        yield database


@pytest.fixture
def sessions(db: Database) -> Sessions:
    return Sessions(db)


def rows(db: Database) -> list[sqlite3.Row]:
    """Every session row, oldest first, read with a plain connection."""
    conn = sqlite3.connect(db.path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM session ORDER BY created_at, rowid").fetchall()
    finally:
        conn.close()


# --- Starting ----------------------------------------------------------------------------


def test_a_session_starts_active_with_a_256_bit_identifier(
    sessions: Sessions, db: Database
) -> None:
    identifier, session = sessions.start(AOIFE, Side.FAMILY, f"  {TABLET} ")
    assert len(identifier.reveal()) == 43  # 32 random bytes in URL-safe base64
    assert (session.account_id, session.side, session.device_label) == (AOIFE, Side.FAMILY, TABLET)
    assert session.state is SessionState.ACTIVE
    assert (session.created_at, session.last_activity_at) == (T, T)
    [row] = rows(db)
    assert dict(row) == {
        "id_hash": session.id_hash,
        "account_id": AOIFE,
        "side": "family",
        "device_label": TABLET,
        "created_at": T,
        "last_activity_at": T,
        "expires_at": T + 30 * DAY,
        "ended_at": None,
    }


def test_the_database_holds_the_hash_and_never_the_identifier(
    sessions: Sessions, db: Database
) -> None:
    identifier, session = sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert session.id_hash == hashlib.sha256(identifier.reveal().encode()).hexdigest()
    on_disk = b"".join(path.read_bytes() for path in db.path.parent.iterdir())
    assert session.id_hash.encode() in on_disk
    assert identifier.reveal().encode() not in on_disk


def test_every_session_gets_its_own_identifier(sessions: Sessions) -> None:
    identifiers = {sessions.start(AOIFE, Side.FAMILY, TABLET)[0].reveal() for _ in range(50)}
    assert len(identifiers) == 50


def test_a_parent_session_lasts_eight_hours_at_most(sessions: Sessions) -> None:
    _, session = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    assert session.expires_at == T + 8 * HOUR
    assert (CHAT_MAX_MS, PARENT_MAX_MS) == (30 * DAY, 8 * HOUR)
    assert (CHAT_IDLE_MS, PARENT_IDLE_MS) == (30 * MINUTE, 30 * MINUTE)


@pytest.mark.parametrize(
    ("account_id", "side"),
    [
        (AOIFE, Side.PARENT),  # a chat account on the parent side
        (PARENT, Side.FAMILY),  # the parent account on the family side
        (DISABLED, Side.FAMILY),
        (99, Side.FAMILY),  # no such account
    ],
)
def test_no_session_for_the_wrong_side_or_a_disabled_or_unknown_account(
    account_id: int, side: Side, sessions: Sessions, db: Database
) -> None:
    with pytest.raises(SessionRefused):
        sessions.start(account_id, side, TABLET)
    assert rows(db) == []


@pytest.mark.parametrize("label", ["", "   ", "x" * 61])
def test_a_device_label_is_1_to_60_characters(label: str, sessions: Sessions) -> None:
    with pytest.raises(ValueError):
        sessions.start(AOIFE, Side.FAMILY, label)
    assert sessions.start(AOIFE, Side.FAMILY, "x" * 60)[1].device_label == "x" * 60


# --- Finding -----------------------------------------------------------------------------


def test_a_session_is_found_by_its_identifier_on_its_own_side_only(sessions: Sessions) -> None:
    identifier, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert sessions.find(identifier, Side.FAMILY, activity=True) == started
    assert sessions.find(identifier, "family", activity=True) == started
    assert sessions.find(identifier, Side.PARENT, activity=True) is None

    parent_identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    assert sessions.find(parent_identifier, Side.PARENT, activity=True) is not None
    assert sessions.find(parent_identifier, Side.FAMILY, activity=True) is None
    # Being asked for on the wrong side did not end either of them.
    assert sessions.find(identifier, Side.FAMILY, activity=True) is not None
    assert sessions.find(parent_identifier, Side.PARENT, activity=True) is not None


@pytest.mark.parametrize(
    "made_up",
    ["", "short", "A" * 43, "A" * 42 + "!", "A" * 44, "é" * 43, "A" * 42 + "\n", 12345, None],
)
def test_an_identifier_that_was_never_issued_finds_nothing(
    made_up: object, sessions: Sessions
) -> None:
    sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert sessions.find(Sensitive(made_up), Side.FAMILY, activity=True) is None
    assert sessions.renew(Sensitive(made_up), Side.FAMILY, AOIFE) is None
    assert sessions.end(Sensitive(made_up), Side.FAMILY) is False


def test_the_hash_cannot_be_used_as_the_identifier(sessions: Sessions) -> None:
    _, session = sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert sessions.find(Sensitive(session.id_hash), Side.FAMILY, activity=True) is None
    assert sessions.find(Sensitive(session.id_hash[:43]), Side.FAMILY, activity=True) is None


def test_an_identifier_must_come_wrapped(sessions: Sessions) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    plain = identifier.reveal()
    with pytest.raises(TypeError):
        sessions.find(plain, Side.FAMILY, activity=False)
    with pytest.raises(TypeError):
        sessions.renew(plain, Side.FAMILY, AOIFE)
    with pytest.raises(TypeError):
        sessions.end(plain, Side.FAMILY)


def test_the_caller_must_say_whether_a_request_is_activity(sessions: Sessions) -> None:
    """No default: a polling route that forgot to say would keep sessions alive."""
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    with pytest.raises(TypeError):
        sessions.find(identifier, Side.FAMILY)


@pytest.mark.parametrize("not_an_id", [True, "2", 2.0, None])
def test_an_account_identifier_must_be_a_whole_number(
    not_an_id: object, sessions: Sessions, db: Database
) -> None:
    with pytest.raises(TypeError):
        sessions.start(not_an_id, Side.FAMILY, TABLET)
    assert rows(db) == []


def test_a_session_outlives_a_restart(sessions: Sessions, db: Database, now: FakeClock) -> None:
    identifier, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(5 * MINUTE)
    with Database(db.path.parent / DATABASE_FILE) as opened_again:
        found = Sessions(opened_again).find(identifier, Side.FAMILY, activity=False)
    assert found == started


# --- Activity and the idle limits --------------------------------------------------------


def test_activity_starts_the_idle_time_again_and_polling_does_not(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(10 * MINUTE)
    assert sessions.find(identifier, Side.FAMILY, activity=False).last_activity_at == T
    assert rows(db)[0]["last_activity_at"] == T
    assert sessions.find(identifier, Side.FAMILY, activity=True).last_activity_at == T + 10 * MINUTE
    assert rows(db)[0]["last_activity_at"] == T + 10 * MINUTE


def test_a_chat_session_asks_for_the_pin_after_30_idle_minutes(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(30 * MINUTE - 1)
    assert sessions.find(identifier, Side.FAMILY, activity=False).state is SessionState.ACTIVE
    now.advance(1)
    idle = sessions.find(identifier, Side.FAMILY, activity=True)
    assert idle.state is SessionState.NEEDS_CREDENTIAL
    # It is not ended, and asking again does not bring it back: only renew() does.
    assert rows(db)[0]["ended_at"] is None
    assert rows(db)[0]["last_activity_at"] == T
    now.advance(HOUR)
    assert (
        sessions.find(identifier, Side.FAMILY, activity=True).state is SessionState.NEEDS_CREDENTIAL
    )


def test_polling_does_not_keep_a_chat_session_from_going_idle(
    sessions: Sessions, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    for _ in range(29):
        now.advance(MINUTE)
        assert sessions.find(identifier, Side.FAMILY, activity=False).state is SessionState.ACTIVE
    now.advance(MINUTE)
    polled = sessions.find(identifier, Side.FAMILY, activity=False)
    assert polled.state is SessionState.NEEDS_CREDENTIAL


def test_activity_keeps_a_chat_session_active(sessions: Sessions, now: FakeClock) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    for _ in range(12):  # six hours of a message every 29 minutes
        now.advance(29 * MINUTE)
        assert sessions.find(identifier, Side.FAMILY, activity=True).state is SessionState.ACTIVE


def test_a_parent_session_ends_after_30_idle_minutes(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    """ARCHITECTURE.md 9.6, row T6."""
    identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    now.advance(30 * MINUTE - 1)
    assert sessions.find(identifier, Side.PARENT, activity=False) is not None
    now.advance(1)
    assert sessions.find(identifier, Side.PARENT, activity=True) is None
    assert rows(db)[0]["ended_at"] == T + 30 * MINUTE
    # Over for good: the password again does not bring it back.
    assert sessions.renew(identifier, Side.PARENT, PARENT) is None
    assert sessions.find(identifier, Side.PARENT, activity=True) is None


def test_polling_does_not_keep_a_parent_session_alive(sessions: Sessions, now: FakeClock) -> None:
    identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    for _ in range(29):
        now.advance(MINUTE)
        assert sessions.find(identifier, Side.PARENT, activity=False) is not None
    now.advance(MINUTE)
    assert sessions.find(identifier, Side.PARENT, activity=False) is None


# --- The longest a session lasts -----------------------------------------------------------


def test_a_chat_session_ends_after_30_days_however_busy(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    """ARCHITECTURE.md 9.6, row T14."""
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    for _ in range(29):  # used every day, with the PIN again each time
        now.advance(DAY)
        identifier, renewed = sessions.renew(identifier, Side.FAMILY, AOIFE)
        assert renewed.expires_at == T + 30 * DAY
    now.set(T + 30 * DAY - 50 * MINUTE)  # and busy in the last hour
    identifier, _ = sessions.renew(identifier, Side.FAMILY, AOIFE)
    for _ in range(2):
        now.advance(20 * MINUTE)
        assert sessions.find(identifier, Side.FAMILY, activity=True).state is SessionState.ACTIVE
    now.set(T + 30 * DAY - 1)
    assert sessions.find(identifier, Side.FAMILY, activity=True).state is SessionState.ACTIVE
    now.advance(1)
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert rows(db)[0]["ended_at"] == T + 30 * DAY
    assert sessions.renew(identifier, Side.FAMILY, AOIFE) is None


def test_a_parent_session_ends_after_8_hours_however_busy(
    sessions: Sessions, now: FakeClock
) -> None:
    identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    while now.now_ms() + 20 * MINUTE < T + 8 * HOUR:
        now.advance(20 * MINUTE)
        assert sessions.find(identifier, Side.PARENT, activity=True) is not None
    now.set(T + 8 * HOUR)
    assert sessions.find(identifier, Side.PARENT, activity=True) is None


# --- The PIN or password again -------------------------------------------------------------


def test_renewing_gives_a_new_identifier_and_the_old_one_stops_working(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    old, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(45 * MINUTE)
    assert sessions.find(old, Side.FAMILY, activity=True).state is SessionState.NEEDS_CREDENTIAL

    new, renewed = sessions.renew(old, Side.FAMILY, AOIFE)
    assert new.reveal() != old.reveal()
    assert renewed.state is SessionState.ACTIVE
    assert renewed.last_activity_at == T + 45 * MINUTE
    assert renewed.id_hash != started.id_hash
    assert sessions.find(old, Side.FAMILY, activity=True) is None
    assert sessions.find(new, Side.FAMILY, activity=False) == renewed
    # Still the one row, and its 30 days still run from the first sign-in.
    [row] = rows(db)
    assert (row["created_at"], row["expires_at"], row["ended_at"]) == (T, T + 30 * DAY, None)
    assert (renewed.created_at, renewed.expires_at) == (T, T + 30 * DAY)


def test_an_active_session_can_be_renewed_too(sessions: Sessions, now: FakeClock) -> None:
    """The parent password again before deleting or exporting (7.5): a new identifier."""
    old, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    now.advance(10 * MINUTE)
    new, renewed = sessions.renew(old, Side.PARENT, PARENT)
    assert sessions.find(old, Side.PARENT, activity=True) is None
    assert sessions.find(new, Side.PARENT, activity=True) is not None
    assert renewed.expires_at == T + 8 * HOUR


def test_renewing_on_the_wrong_side_does_nothing(sessions: Sessions) -> None:
    identifier, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert sessions.renew(identifier, Side.PARENT, AOIFE) is None
    assert sessions.find(identifier, Side.FAMILY, activity=False) == started


def test_renewing_needs_the_account_whose_pin_was_checked(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    """A sibling's idle session on a shared tablet is not reopened with one's own PIN."""
    identifier, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(HOUR)
    assert sessions.renew(identifier, Side.FAMILY, CILLIAN) is None
    assert rows(db)[0]["id_hash"] == started.id_hash
    assert sessions.find(identifier, Side.FAMILY, activity=True).active is False
    assert sessions.renew(identifier, Side.FAMILY, AOIFE) is not None


def test_renewing_leaves_no_trace_of_the_old_hash(sessions: Sessions, db: Database) -> None:
    old, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
    _, renewed = sessions.renew(old, Side.FAMILY, AOIFE)
    on_disk = b"".join(path.read_bytes() for path in db.path.parent.iterdir())
    assert renewed.id_hash.encode() in on_disk
    assert started.id_hash.encode() not in on_disk


# --- The limits, when renew() is the first to notice ---------------------------------------


def test_the_password_again_does_not_save_a_parent_session_that_was_idle_too_long(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    almost, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    now.advance(30 * MINUTE - 1)
    almost, renewed = sessions.renew(almost, Side.PARENT, PARENT)
    assert renewed.active
    now.advance(30 * MINUTE)
    assert sessions.renew(almost, Side.PARENT, PARENT) is None
    assert rows(db)[0]["ended_at"] == T + HOUR - 1


def test_renewing_does_not_take_a_chat_session_past_30_days(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.set(T + 30 * DAY - 1)
    identifier, renewed = sessions.renew(identifier, Side.FAMILY, AOIFE)
    assert renewed.active
    now.advance(1)
    assert sessions.renew(identifier, Side.FAMILY, AOIFE) is None
    assert rows(db)[0]["ended_at"] == T + 30 * DAY


def test_renewing_does_not_take_a_parent_session_past_8_hours(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    while now.now_ms() + 20 * MINUTE < T + 8 * HOUR:
        now.advance(20 * MINUTE)
        identifier, _ = sessions.renew(identifier, Side.PARENT, PARENT)
    now.set(T + 8 * HOUR - 1)
    identifier, renewed = sessions.renew(identifier, Side.PARENT, PARENT)
    assert renewed.active
    now.advance(1)
    assert sessions.renew(identifier, Side.PARENT, PARENT) is None
    assert rows(db)[0]["ended_at"] == T + 8 * HOUR


def test_a_chat_session_left_idle_still_ends_after_30_days(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.set(T + 30 * DAY - 1)
    assert sessions.find(identifier, Side.FAMILY, activity=False).active is False
    now.advance(1)
    assert sessions.find(identifier, Side.FAMILY, activity=False) is None
    assert rows(db)[0]["ended_at"] == T + 30 * DAY


# --- The clock set back (choice 5) -----------------------------------------------------------


def test_setting_the_clock_back_does_not_stretch_the_idle_time(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    chat, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    parent, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    now.advance(20 * MINUTE)
    assert sessions.find(chat, Side.FAMILY, activity=True).active
    assert sessions.find(parent, Side.PARENT, activity=True) is not None
    # A minute of slack: requests that overlap may see each other's newer times.
    now.set(T + 19 * MINUTE)
    assert sessions.find(chat, Side.FAMILY, activity=False).active
    assert sessions.find(parent, Side.PARENT, activity=False) is not None
    now.set(T + 19 * MINUTE - 1)
    assert sessions.find(chat, Side.FAMILY, activity=True).active is False
    assert sessions.find(parent, Side.PARENT, activity=True) is None
    assert [row["last_activity_at"] for row in rows(db)] == [T + 20 * MINUTE] * 2
    # The PIN again puts the chat session right; the parent signs in again.
    chat, renewed = sessions.renew(chat, Side.FAMILY, AOIFE)
    assert renewed.active
    assert sessions.renew(parent, Side.PARENT, PARENT) is None


# --- Two requests at the same moment ---------------------------------------------------------


@pytest.fixture
def after_the_look_up(monkeypatch: pytest.MonkeyPatch) -> list:
    """Lets a test run something between find()'s read and its write, once."""
    waiting: list = []
    real = Sessions._read

    def read_then_run(self: Sessions, *args: object) -> object:
        found = real(self, *args)
        while waiting:
            waiting.pop()()
        return found

    monkeypatch.setattr(Sessions, "_read", read_then_run)
    return waiting


def test_a_session_signed_out_during_a_request_is_not_brought_back(
    sessions: Sessions, db: Database, now: FakeClock, after_the_look_up: list
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(MINUTE)
    after_the_look_up.append(lambda: sessions.end(identifier, Side.FAMILY))
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    [row] = rows(db)
    assert (row["ended_at"], row["last_activity_at"]) == (T + MINUTE, T)


def test_a_session_ended_by_the_parent_during_a_request_is_not_brought_back(
    sessions: Sessions, db: Database, now: FakeClock, after_the_look_up: list
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)

    def parent_ends_it() -> None:
        with db.write() as conn:
            conn.execute("UPDATE session SET ended_at = ?", (T,))

    after_the_look_up.append(parent_ends_it)
    now.advance(MINUTE)
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert rows(db)[0]["last_activity_at"] == T


def test_a_request_with_the_old_identifier_during_a_renewal_finds_nothing(
    sessions: Sessions, db: Database, now: FakeClock, after_the_look_up: list
) -> None:
    old, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    renewed: list = []
    after_the_look_up.append(lambda: renewed.append(sessions.renew(old, Side.FAMILY, AOIFE)))
    now.advance(MINUTE)
    assert sessions.find(old, Side.FAMILY, activity=True) is None
    new, _ = renewed[0]
    assert sessions.find(new, Side.FAMILY, activity=False) is not None


def test_an_over_session_noticed_twice_is_ended_once(
    sessions: Sessions, db: Database, now: FakeClock, after_the_look_up: list
) -> None:
    identifier, _ = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
    now.advance(HOUR)
    first_noticed_at = now.now_ms()

    def another_request_notices_first() -> None:
        assert sessions.find(identifier, Side.PARENT, activity=False) is None
        now.advance(5)

    after_the_look_up.append(another_request_notices_first)
    with capture() as records:
        assert sessions.find(identifier, Side.PARENT, activity=True) is None
    assert rows(db)[0]["ended_at"] == first_noticed_at
    assert [r["event"] for r in records] == ["session_ended"]


# --- Ending ------------------------------------------------------------------------------


def test_signing_out_ends_the_session_on_the_server(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    other, _ = sessions.start(AOIFE, Side.FAMILY, "Windows · Chrome")
    now.advance(MINUTE)
    assert sessions.end(identifier, Side.FAMILY) is True
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert sessions.renew(identifier, Side.FAMILY, AOIFE) is None
    assert sessions.end(identifier, Side.FAMILY) is False
    assert [row["ended_at"] for row in rows(db)] == [T + MINUTE, None]
    assert sessions.find(other, Side.FAMILY, activity=True) is not None


def test_a_session_cannot_be_ended_from_the_other_side(sessions: Sessions) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    assert sessions.end(identifier, Side.PARENT) is False
    assert sessions.find(identifier, Side.FAMILY, activity=True) is not None


def test_an_idle_chat_session_can_still_be_signed_out(sessions: Sessions, now: FakeClock) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(2 * HOUR)
    assert sessions.end(identifier, Side.FAMILY) is True
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None


def test_a_session_ended_by_the_parent_is_over(sessions: Sessions, db: Database) -> None:
    """The parent ending an account's sessions sets ended_at (kidschat.accounts.service)."""
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    cillian, _ = sessions.start(CILLIAN, Side.FAMILY, TABLET)
    with db.write() as conn:
        conn.execute("UPDATE session SET ended_at = ? WHERE account_id = ?", (T, AOIFE))
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert sessions.renew(identifier, Side.FAMILY, AOIFE) is None
    assert sessions.find(cillian, Side.FAMILY, activity=True) is not None


def test_a_session_is_over_once_its_account_is_disabled(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    second, _ = sessions.start(AOIFE, Side.FAMILY, "Windows · Chrome")
    with db.write() as conn:
        conn.execute("UPDATE account SET status = 'disabled' WHERE id = ?", (AOIFE,))
    now.advance(MINUTE)
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert sessions.renew(second, Side.FAMILY, AOIFE) is None
    assert [row["ended_at"] for row in rows(db)] == [T + MINUTE, T + MINUTE]
    # Enabling the account again does not bring its old sessions back.
    with db.write() as conn:
        conn.execute("UPDATE account SET status = 'active' WHERE id = ?", (AOIFE,))
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None


def test_deleting_an_account_removes_its_sessions(sessions: Sessions, db: Database) -> None:
    identifier, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM account WHERE id = ?", (AOIFE,))
    assert sessions.find(identifier, Side.FAMILY, activity=True) is None
    assert rows(db) == []


# --- The parent's list, and sessions that are over but were never asked for again ------------


def test_the_list_for_the_parent_shows_an_accounts_live_sessions(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    tablet, _ = sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(10 * MINUTE)
    pc, _ = sessions.start(AOIFE, Side.FAMILY, "Windows PC · Chrome")
    sessions.start(CILLIAN, Side.FAMILY, "Android phone · Chrome")
    signed_out, _ = sessions.start(AOIFE, Side.FAMILY, "Signed out")
    sessions.end(signed_out, Side.FAMILY)
    now.advance(25 * MINUTE)
    sessions.find(pc, Side.FAMILY, activity=True)

    listed = sessions.list_for_account(AOIFE)
    # The one used last comes first; the tablet has been idle for 35 minutes.
    assert [(s.device_label, s.active, s.last_activity_at) for s in listed] == [
        ("Windows PC · Chrome", True, T + 35 * MINUTE),
        (TABLET, False, T),
    ]
    assert sessions.list_for_account(PARENT) == []
    assert sessions.list_for_account(99) == []


def test_the_list_leaves_out_sessions_that_are_over_and_marks_them_ended(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    sessions.start(PARENT, Side.PARENT, "Windows PC · Edge")
    sessions.start(AOIFE, Side.FAMILY, TABLET)
    now.advance(HOUR)  # the parent session has been idle for too long; nobody has asked for it
    newer, _ = sessions.start(PARENT, Side.PARENT, "Windows PC · Chrome")
    assert [row["ended_at"] for row in rows(db)] == [None, None, None]

    assert [s.device_label for s in sessions.list_for_account(PARENT)] == ["Windows PC · Chrome"]
    assert [row["ended_at"] for row in rows(db)] == [T + HOUR, None, None]
    now.set(T + 30 * DAY)
    assert sessions.list_for_account(AOIFE) == []
    assert rows(db)[1]["ended_at"] == T + 30 * DAY


def test_end_overdue_marks_every_session_that_is_over_and_no_other(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    sessions.start(PARENT, Side.PARENT, "idle parent")
    sessions.start(AOIFE, Side.FAMILY, "idle chat")
    sessions.start(CILLIAN, Side.FAMILY, "disabled later")
    now.advance(31 * MINUTE)
    sessions.start(PARENT, Side.PARENT, "live parent")
    live_chat, _ = sessions.start(AOIFE, Side.FAMILY, "live chat")
    with db.write() as conn:
        conn.execute("UPDATE account SET status = 'disabled' WHERE id = ?", (CILLIAN,))

    with capture() as records:
        assert sessions.end_overdue() == 2
        assert sessions.end_overdue() == 0
    assert [(r["event"], r["fields"]) for r in records] == [("sessions_swept", {"count": 2})]
    ended = {row["device_label"]: row["ended_at"] for row in rows(db)}
    assert ended == {
        "idle parent": T + 31 * MINUTE,
        "idle chat": None,  # waiting for its PIN, not over
        "disabled later": T + 31 * MINUTE,
        "live parent": None,
        "live chat": None,
    }
    assert sessions.end_overdue() == 0
    assert sessions.find(live_chat, Side.FAMILY, activity=False).active


@pytest.mark.parametrize("side", list(Side))
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_the_sweep_and_a_look_up_agree_on_when_a_session_is_over(
    side: Side, status: str, db: Database, now: FakeClock
) -> None:
    """The rules are written twice (for one session, and as one statement for many)."""
    account = PARENT if side is Side.PARENT else AOIFE
    longest = PARENT_MAX_MS if side is Side.PARENT else CHAT_MAX_MS
    moments = [0, 1, MINUTE, 30 * MINUTE - 1, 30 * MINUTE, HOUR, longest - 1, longest, longest + 1]
    clock_moves = [-2 * MINUTE, -MINUTE - 1, -MINUTE, -1, 0]
    for last_activity in (0, 10 * MINUTE, longest - 20 * MINUTE):
        for moment in moments + [last_activity + move for move in clock_moves]:
            with db.write(erasing=True) as conn:
                conn.execute("DELETE FROM session")
                conn.execute("UPDATE account SET status = ? WHERE id = ?", (status, account))
                conn.execute(
                    "INSERT INTO session (id_hash, account_id, side, device_label, created_at, "
                    "last_activity_at, expires_at) VALUES ('h', ?, ?, 'd', ?, ?, ?)",
                    (account, side.value, T, T + last_activity, T + longest),
                )
                at = T + moment
                _, over = sessions_module._look_up(conn, "h", side, at)
                swept = sessions_module.mark_overdue_ended(conn, at)
            assert swept == (over is not None), (side, status, last_activity, moment)


def test_the_sweep_can_leave_a_disabled_accounts_sessions_to_the_caller(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    """The account service ends and counts those itself when it disables an account."""
    sessions.start(AOIFE, Side.FAMILY, "live")
    sessions.start(AOIFE, Side.FAMILY, "too old by then")
    with db.write() as conn:
        conn.execute(
            "UPDATE session SET expires_at = ? WHERE device_label = 'live'", (T + 60 * DAY,)
        )
        conn.execute("UPDATE account SET status = 'disabled' WHERE id = ?", (AOIFE,))
    now.advance(31 * DAY)
    with db.write() as conn:
        assert sessions_module.mark_overdue_ended(conn, now.now_ms(), AOIFE, by_time_only=True) == 1
    assert {row["device_label"]: row["ended_at"] is None for row in rows(db)} == {
        "live": True,
        "too old by then": False,
    }


def test_the_sweep_can_be_kept_to_one_account(
    sessions: Sessions, db: Database, now: FakeClock
) -> None:
    sessions.start(AOIFE, Side.FAMILY, TABLET)
    sessions.start(CILLIAN, Side.FAMILY, TABLET)
    now.advance(31 * DAY)
    with db.write() as conn:
        assert sessions_module.mark_overdue_ended(conn, now.now_ms(), AOIFE) == 1
    assert [row["ended_at"] is None for row in rows(db)] == [False, True]


# --- The technical log ---------------------------------------------------------------------


def test_the_log_says_what_happened_without_identifiers_or_hashes(
    sessions: Sessions, now: FakeClock
) -> None:
    with capture() as records:
        first, started = sessions.start(AOIFE, Side.FAMILY, TABLET)
        now.advance(HOUR)
        second, renewed = sessions.renew(first, Side.FAMILY, AOIFE)
        sessions.end(second, Side.FAMILY)
        parent, parent_session = sessions.start(PARENT, Side.PARENT, "Windows · Edge")
        now.advance(HOUR)
        sessions.find(parent, Side.PARENT, activity=True)
    assert [(r["event"], r["fields"]) for r in records] == [
        ("session_started", {"account": AOIFE, "side": "family"}),
        ("session_renewed", {"account": AOIFE, "side": "family"}),
        ("session_ended", {"account": AOIFE, "side": "family", "reason": "signed_out"}),
        ("session_started", {"account": PARENT, "side": "parent"}),
        ("session_ended", {"account": PARENT, "side": "parent", "reason": "idle"}),
    ]
    written = json.dumps(records)
    for secret in (first, second, parent):
        assert secret.reveal() not in written
        assert str(secret) == "[sensitive]"
    for session in (started, renewed, parent_session):
        assert session.id_hash not in written
