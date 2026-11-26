"""Level A: the parent-action log writer (ARCHITECTURE.md 5.3 parent_action_log, 7.12)."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive.action_log import ParentAction, describe_target, record
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.clock import FakeClock, use_clock
from kidschat.logs import Sensitive

pytestmark = pytest.mark.unit

T = 1_800_000_000_000


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "kidschat.db") as database:
        migrate(database)
        yield database


def rows(db: Database) -> list[tuple]:
    with db.read() as conn:
        return conn.execute(
            "SELECT id, at, action, target, detail FROM parent_action_log ORDER BY id"
        ).fetchall()


def test_the_actions_are_those_5_3_lists() -> None:
    # 5.3: sign-in, failed sign-in, unlock, lock, each conversation opened, each search-tool
    # session, review marks and notes added (not their text), account changes, resets,
    # sessions ended, setting changes, exports, deletions, guardrail-policy changes,
    # restores, key rotations, migrations.
    assert {action.value for action in ParentAction} == {
        "sign_in",
        "failed_sign_in",
        "unlock",
        "lock",
        "conversation_opened",
        "search_tool_session",
        "review_mark",
        "note_added",
        "account_change",
        "reset",
        "sessions_ended",
        "setting_change",
        "export",
        "deletion",
        "guardrail_policy_change",
        "restore",
        "key_rotation",
        "migration",
    }


def test_a_target_is_the_kind_the_identifier_and_the_name() -> None:
    assert describe_target("chat account", 3, "Aoife") == "chat account 3, Aoife"
    assert describe_target("conversation", "0123abcd" * 4) == "conversation " + "0123abcd" * 4


def test_an_entry_is_written_with_the_time_and_returns_its_identifier(db: Database) -> None:
    with use_clock(FakeClock(T)), db.write() as conn:
        first = record(conn, ParentAction.SIGN_IN, target="parent account 1, Parent")
        second = record(
            conn, ParentAction.ACCOUNT_CHANGE, target="chat account 2, Aoife", detail="band 1 to 2"
        )
    assert second == first + 1
    assert rows(db) == [
        (first, T, "sign_in", "parent account 1, Parent", None),
        (second, T, "account_change", "chat account 2, Aoife", "band 1 to 2"),
    ]


def test_an_entry_is_part_of_the_callers_transaction(db: Database) -> None:
    with pytest.raises(RuntimeError), db.write() as conn:
        record(conn, ParentAction.EXPORT, detail="everything")
        raise RuntimeError("the change it belongs to failed")
    assert rows(db) == []


@pytest.mark.parametrize("field", ["target", "detail"])
def test_a_sensitive_value_is_refused(db: Database, field: str) -> None:
    with pytest.raises(TypeError, match=field), db.write() as conn:
        record(conn, ParentAction.RESET, **{field: Sensitive("4739")})  # type: ignore[arg-type]
    assert rows(db) == []


def test_an_action_must_be_one_of_the_list(db: Database) -> None:
    with pytest.raises(TypeError), db.write() as conn:
        record(conn, "sign_in")  # type: ignore[arg-type]
    with pytest.raises(TypeError), db.write() as conn:
        record(conn, ParentAction.RESET, detail=1234)  # type: ignore[arg-type]


def test_entries_cannot_be_changed_afterwards(db: Database) -> None:
    with db.write() as conn:
        record(conn, ParentAction.SIGN_IN)
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("UPDATE parent_action_log SET detail = 'x'")
    with pytest.raises(sqlite3.IntegrityError), db.write(erasing=True) as conn:
        conn.execute("DELETE FROM parent_action_log")
