"""Level A: the tables of the first migration (ARCHITECTURE.md 5.3, 5.5, 5.6).

Every value here is made up. Text is obviously fake, and "encrypted" fields hold a few
arbitrary bytes: nothing in this file encrypts anything (that is BACKLOG.md M1-03).
"""

import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from enum import Enum
from itertools import count
from pathlib import Path

import pytest

from kidschat.archive import schema
from kidschat.archive.db import Database
from kidschat.archive.migrations import SQL_FOLDER, current_version, list_migrations, migrate
from kidschat.archive.schema import CATEGORIES, RECORDED_FLAG_LEVELS, TABLES
from kidschat.ids import is_id, new_id
from kidschat.sides import Side

pytestmark = pytest.mark.unit

T = 1_800_000_000_000  # a made-up time, in milliseconds

# What 5.3 lists, as this layout stores it: table -> column -> (type, must it be filled in).
# An "id" that is INTEGER is filled in by SQLite, so it is not marked as required.
COLUMNS: dict[str, dict[str, tuple[str, bool]]] = {
    "account": {
        "id": ("INTEGER", False),
        "kind": ("TEXT", True),
        "display_name": ("TEXT", True),
        "colour": ("TEXT", False),
        "picture": ("TEXT", False),
        "band": ("INTEGER", False),
        "credential_kind": ("TEXT", True),
        "credential_hash": ("TEXT", True),
        "must_change": ("INTEGER", True),
        "status": ("TEXT", True),
        "failed_count": ("INTEGER", True),
        "locked_until": ("INTEGER", False),
        "created_at": ("INTEGER", True),
        "updated_at": ("INTEGER", True),
    },
    "session": {
        "id_hash": ("TEXT", True),
        "account_id": ("INTEGER", True),
        "side": ("TEXT", True),
        "device_label": ("TEXT", True),
        "created_at": ("INTEGER", True),
        "last_activity_at": ("INTEGER", True),
        "expires_at": ("INTEGER", True),
        "ended_at": ("INTEGER", False),
    },
    "signin_failure": {
        "account_id": ("INTEGER", True),
        "side": ("TEXT", True),
        "at": ("INTEGER", True),
    },
    "conversation": {
        "id": ("TEXT", True),
        "account_id": ("INTEGER", True),
        "band": ("INTEGER", True),
        "started_at": ("INTEGER", True),
        "last_message_at": ("INTEGER", True),
        "state": ("TEXT", True),
        "refusal_count": ("INTEGER", True),
        "care_category": ("TEXT", False),
        "care_started_at": ("INTEGER", False),
    },
    "message": {
        "id": ("TEXT", True),
        "conversation_id": ("TEXT", True),
        "seq": ("INTEGER", True),
        "kind": ("TEXT", True),
        "text": ("BLOB", False),  # empty only for an answer that is pending or failed
        "status": ("TEXT", False),
        "replaces_id": ("TEXT", False),
        "created_at": ("INTEGER", True),
        "model": ("TEXT", False),
        "policy_stamp": ("TEXT", False),
        "duration_ms": ("INTEGER", False),
        "output_tokens": ("INTEGER", False),
    },
    "guardrail_event": {
        "id": ("INTEGER", False),
        "conversation_id": ("TEXT", True),
        "message_id": ("TEXT", True),
        "direction": ("TEXT", True),
        "handling": ("TEXT", True),
        "flag_level": ("TEXT", True),
        "layer": ("TEXT", True),
        "policy_stamp": ("TEXT", True),
        "created_at": ("INTEGER", True),
        "reviewed_at": ("INTEGER", False),
        "review_outcome": ("TEXT", False),
        "note": ("BLOB", False),
    },
    "event_match": {
        "event_id": ("INTEGER", True),
        "category": ("TEXT", False),
        "source": ("TEXT", True),
        "rule_id": ("TEXT", True),
    },
    "rule_stat": {
        "rule_id": ("TEXT", True),
        "matches": ("INTEGER", True),
        "false_alarms": ("INTEGER", True),
    },
    "security_notice": {
        "id": ("INTEGER", False),
        "kind": ("TEXT", True),
        "account_id": ("INTEGER", True),
        "created_at": ("INTEGER", True),
        "acknowledged_at": ("INTEGER", False),
    },
    "parent_action_log": {
        "id": ("INTEGER", False),
        "at": ("INTEGER", True),
        "action": ("TEXT", True),
        "target": ("TEXT", False),
        "detail": ("TEXT", False),
    },
    "setting": {
        "key": ("TEXT", True),
        "value": ("TEXT", True),
        "updated_at": ("INTEGER", True),
    },
    "fault": {
        "id": ("INTEGER", False),
        "at": ("INTEGER", True),
        "component": ("TEXT", True),
        "kind": ("TEXT", True),
        "detail": ("TEXT", False),
    },
    "crypto_meta": {
        "id": ("INTEGER", False),
        "kdf_salt": ("BLOB", False),  # these three are empty when "unlock at start" is off
        "chat_key_generation": ("INTEGER", True),
        "check_value": ("BLOB", False),
        "locked_writes_public_key": ("BLOB", False),
    },
}

# The tables whose integer identifier must never be issued twice.
NUMBERED_TABLES = ("account", "guardrail_event", "security_notice", "parent_action_log", "fault")

# Each column with a fixed set of values, and the Python definition it must agree with.
VALUE_SETS: list[tuple[str, str, object]] = [
    ("account", "kind", schema.AccountKind),
    ("account", "band", schema.Band),
    ("account", "credential_kind", schema.CredentialKind),
    ("account", "status", schema.AccountStatus),
    ("session", "side", Side),
    ("signin_failure", "side", Side),
    ("conversation", "band", schema.Band),
    ("conversation", "state", schema.ConversationState),
    ("conversation", "care_category", CATEGORIES),
    ("message", "kind", schema.MessageKind),
    ("message", "status", schema.MessageStatus),
    ("guardrail_event", "direction", schema.Direction),
    ("guardrail_event", "handling", schema.Handling),
    ("guardrail_event", "flag_level", RECORDED_FLAG_LEVELS),
    ("guardrail_event", "layer", schema.Layer),
    ("guardrail_event", "review_outcome", schema.ReviewOutcome),
    ("event_match", "category", CATEGORIES),
    ("event_match", "source", schema.MatchSource),
]
VALUE_SET_IDS = [f"{table}.{column}" for table, column, _ in VALUE_SETS]


def stored_values(definition: object) -> list[object]:
    """The values a Python definition allows, as they are stored."""
    return [item.value if isinstance(item, Enum) else item for item in definition]  # type: ignore[attr-defined]


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    """A database with the app's own migrations applied, through the runner, from empty."""
    with Database(tmp_path / "test.db") as database:
        migrate(database)
        yield database


@pytest.fixture
def conn(db: Database) -> Iterator[sqlite3.Connection]:
    """The writer, inside one transaction for the length of a test."""
    with db.write() as connection:
        yield connection


def insert(conn: sqlite3.Connection, table: str, row: dict[str, object]) -> int:
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cursor = conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))
    return cursor.lastrowid or 0


def count_rows(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {table: count_rows(conn, table) for table in TABLES}


def column_values(conn: sqlite3.Connection, table: str, column: str) -> set[object]:
    return {row[0] for row in conn.execute(f"SELECT {column} FROM {table}")}


# --- Made-up rows ------------------------------------------------------------------------

_numbers = count(1)


def account_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "kind": "chat",
        "display_name": "Testchild",
        "colour": "fake-colour",
        "picture": "fake-picture",
        "band": 2,
        "credential_kind": "pin",
        "credential_hash": "fake-hash",
        "created_at": T,
        "updated_at": T,
    }
    return row | changes


def parent_row(**changes: object) -> dict[str, object]:
    return account_row(
        kind="parent", display_name="Testparent", band=None, credential_kind="password"
    ) | (changes)


def session_row(account_id: int, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id_hash": f"fake-hash-{next(_numbers)}",
        "account_id": account_id,
        "side": "family",
        "device_label": "Fake device",
        "created_at": T,
        "last_activity_at": T,
        "expires_at": T + 1000,
    }
    return row | changes


def failure_row(account_id: int, **changes: object) -> dict[str, object]:
    return {"account_id": account_id, "side": "family", "at": T} | changes


def conversation_row(account_id: int, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": new_id(),
        "account_id": account_id,
        "band": 2,
        "started_at": T,
        "last_message_at": T,
    }
    return row | changes


def message_row(conversation_id: object, seq: int, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": new_id(),
        "conversation_id": conversation_id,
        "seq": seq,
        "kind": "child_message",
        "text": b"\x00fake bytes",
        "created_at": T,
    }
    return row | changes


def event_row(conversation_id: object, message_id: object, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "conversation_id": conversation_id,
        "message_id": message_id,
        "direction": "input",
        "handling": "refuse",
        "flag_level": "review",
        "layer": "L1",
        "policy_stamp": "fake-stamp",
        "created_at": T,
    }
    return row | changes


def match_row(event_id: int, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "event_id": event_id,
        "category": "G10",
        "source": "fixed_rule",
        "rule_id": "fake-rule-1",
    }
    return row | changes


def notice_row(account_id: int, **changes: object) -> dict[str, object]:
    return {"kind": "fake-kind", "account_id": account_id, "created_at": T} | changes


def log_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "at": T,
        "action": "fake-action",
        "target": "fake target",
        "detail": "fake detail",
    }
    return row | changes


def fault_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "at": T,
        "component": "fake-component",
        "kind": "fake-kind",
        "detail": "fake detail",
    }
    return row | changes


def crypto_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "kdf_salt": b"\x01" * 16,
        "chat_key_generation": 1,
        "check_value": b"\x02" * 8,
        "locked_writes_public_key": b"\x03" * 32,
    }
    return row | changes


class Parents:
    """Inserts the rows that other rows must refer to, and makes a valid row for any table."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.account_id = insert(conn, "account", account_row())
        conversation = conversation_row(self.account_id)
        insert(conn, "conversation", conversation)
        self.conversation_id = conversation["id"]
        message = message_row(self.conversation_id, 0)
        insert(conn, "message", message)
        self.message_id = message["id"]
        self.event_id = insert(
            conn, "guardrail_event", event_row(self.conversation_id, self.message_id)
        )

    def row(self, table: str, **changes: object) -> dict[str, object]:
        """Return a row that ``table`` accepts, with ``changes`` put over it."""
        number = next(_numbers)
        rows: dict[str, dict[str, object]] = {
            "account": account_row(),
            "session": session_row(self.account_id),
            "signin_failure": failure_row(self.account_id),
            "conversation": conversation_row(self.account_id),
            "message": message_row(self.conversation_id, number),
            "guardrail_event": event_row(self.conversation_id, self.message_id),
            "event_match": match_row(self.event_id),
            "rule_stat": {"rule_id": f"fake-rule-{number}", "matches": 3, "false_alarms": 1},
            "security_notice": notice_row(self.account_id),
            "parent_action_log": log_row(),
            "setting": {"key": f"fake_key_{number}", "value": "fake value", "updated_at": T},
            "fault": fault_row(),
            "crypto_meta": crypto_row(),
        }
        return rows[table] | changes


@pytest.fixture
def parents(conn: sqlite3.Connection) -> Parents:
    return Parents(conn)


# --- The layout as a whole -----------------------------------------------------------------


def test_the_first_migration_applies_from_empty_through_the_runner(tmp_path: Path) -> None:
    with Database(tmp_path / "new.db") as database:
        outcome = migrate(database)
        assert outcome.from_version == 0
        assert outcome.applied[0] == "0001_initial"
        assert current_version(database) == outcome.to_version >= 1
        with database.read() as conn:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_the_tables_are_exactly_those_of_the_specification(conn: sqlite3.Connection) -> None:
    found = column_values(conn, "sqlite_master WHERE type = 'table'", "name")
    # sqlite_sequence is SQLite's own: it remembers the highest identifier issued per table.
    assert found == set(TABLES) | {"schema_version", "sqlite_sequence"}
    assert set(COLUMNS) == set(TABLES)
    assert len(TABLES) == 13


def test_every_table_is_strict(conn: sqlite3.Connection) -> None:
    strict = dict(
        conn.execute(
            "SELECT name, strict FROM pragma_table_list "
            "WHERE schema = 'main' AND type = 'table' AND name NOT GLOB 'sqlite_*'"
        ).fetchall()
    )
    assert strict == dict.fromkeys([*TABLES, "schema_version"], 1)


@pytest.mark.parametrize("table", TABLES)
def test_each_table_has_exactly_the_fields_expected(conn: sqlite3.Connection, table: str) -> None:
    found = {
        name: (declared, bool(required))
        for _, name, declared, required, _, _ in conn.execute(f"PRAGMA table_info({table})")
    }
    assert found == COLUMNS[table]
    assert list(found) == list(COLUMNS[table])  # and in the same order


def test_times_and_counts_are_whole_numbers_and_encrypted_fields_are_binary() -> None:
    for table, columns in COLUMNS.items():
        for column, (declared, _) in columns.items():
            if column == "at" or column.endswith(("_at", "_until", "_ms", "_count")):
                assert declared == "INTEGER", f"{table}.{column}"
    assert COLUMNS["message"]["text"][0] == "BLOB"
    assert COLUMNS["guardrail_event"]["note"][0] == "BLOB"
    others = [
        f"{table}.{column}"
        for table, columns in COLUMNS.items()
        for column, (declared, _) in columns.items()
        if declared == "BLOB" and table != "crypto_meta"
    ]
    assert others == ["message.text", "guardrail_event.note"]  # 5.5: nothing else is encrypted


@pytest.mark.parametrize("table", TABLES)
def test_a_valid_row_is_accepted(conn: sqlite3.Connection, parents: Parents, table: str) -> None:
    before = count_rows(conn, table)
    insert(conn, table, parents.row(table))
    assert count_rows(conn, table) == before + 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    ("table", "column"),
    [
        (table, column)
        for table, columns in COLUMNS.items()
        for column, (_, required) in columns.items()
        if required
    ],
)
def test_a_required_field_cannot_be_empty(
    conn: sqlite3.Connection, parents: Parents, table: str, column: str
) -> None:
    before = count_rows(conn, table)
    with pytest.raises(
        sqlite3.IntegrityError, match=f"NOT NULL constraint failed: {table}.{column}"
    ):
        insert(conn, table, parents.row(table, **{column: None}))
    assert count_rows(conn, table) == before


@pytest.mark.parametrize(
    ("table", "column"),
    [
        (table, column)
        for table, columns in COLUMNS.items()
        for column, (_, required) in columns.items()
        if not required and column != "id"
    ],
)
def test_a_field_that_may_be_empty_is_accepted_empty(
    conn: sqlite3.Connection, parents: Parents, table: str, column: str
) -> None:
    changes: dict[str, object] = {column: None}
    if (table, column) == ("account", "band"):
        changes = parent_row()  # only the parent account has no band
    if (table, column) == ("message", "text"):
        changes |= {"kind": "answer", "status": "pending"}  # an answer that is not there yet
    if table == "crypto_meta":  # "unlock at start" off: no salt, check value or public key
        changes = dict.fromkeys(["kdf_salt", "check_value", "locked_writes_public_key"])
    insert(conn, table, parents.row(table, **changes))


# --- Fixed sets of values: the database and schema.py agree ------------------------------


@pytest.mark.parametrize(("table", "column", "definition"), VALUE_SETS, ids=VALUE_SET_IDS)
def test_the_check_in_the_database_lists_the_same_values_as_the_python_definition(
    conn: sqlite3.Connection, table: str, column: str, definition: object
) -> None:
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    lists = re.findall(rf"CHECK \({column} IN \(([^)]*)\)\)", sql)
    assert len(lists) == 1, "exactly one CHECK lists this column's values"
    in_database = [
        int(item) if item.isdigit() else item.strip("'")
        for item in (piece.strip() for piece in lists[0].split(","))
    ]
    assert in_database == stored_values(definition)


def test_no_other_column_has_a_list_of_values_that_the_python_side_lacks(
    conn: sqlite3.Connection,
) -> None:
    found = set()
    for table in TABLES:
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        found |= {(table, column) for column in re.findall(r"CHECK \((\w+) IN \(", sql)}
    assert found - {("account", "must_change")} == {(t, c) for t, c, _ in VALUE_SETS}


def _allowing(table: str, column: str, value: object) -> dict[str, object]:
    """The changes to a valid row that let ``column`` take ``value`` under the other rules."""
    changes: dict[str, object] = {column: value}
    if (table, column, value) == ("account", "kind", "parent"):
        changes |= {"band": None, "credential_kind": "password"}
    if (table, column) == ("message", "kind"):
        changes |= {"status": "done" if value == "answer" else None}
    if (table, column) == ("message", "status"):
        changes |= {"kind": "answer"}
    if (table, column) == ("guardrail_event", "review_outcome"):
        changes |= {"reviewed_at": T}
    if (table, column) == ("conversation", "care_category"):
        changes |= {"care_started_at": T}
    return changes


@pytest.mark.parametrize(("table", "column", "definition"), VALUE_SETS, ids=VALUE_SET_IDS)
def test_every_defined_value_is_accepted_and_another_is_refused(
    conn: sqlite3.Connection, parents: Parents, table: str, column: str, definition: object
) -> None:
    values = stored_values(definition)
    for value in values:
        insert(conn, table, parents.row(table, **_allowing(table, column, value)))
    stored = column_values(conn, table, column)
    assert stored >= set(values)

    before = count_rows(conn, table)
    wrong_values: list[object] = [99] if isinstance(values[0], int) else ["not-a-value", ""]
    if isinstance(values[0], str):  # the values are case-sensitive
        wrong_values.append(values[0].swapcase())
    for wrong in wrong_values:
        with pytest.raises(sqlite3.IntegrityError, match=f"CHECK constraint failed: {column} IN"):
            insert(conn, table, parents.row(table, **_allowing(table, column, wrong)))
    assert count_rows(conn, table) == before


def test_the_python_definitions_hold_what_the_specification_lists() -> None:
    assert stored_values(schema.AccountKind) == ["chat", "parent"]
    assert stored_values(schema.Band) == [1, 2, 3]
    assert stored_values(schema.CredentialKind) == ["pin", "password"]
    assert stored_values(schema.AccountStatus) == ["active", "disabled"]
    assert stored_values(schema.Side) == ["family", "parent"]
    assert schema.Side is Side
    assert stored_values(schema.ConversationState) == ["open", "closed_by_limit"]
    assert stored_values(schema.MessageKind) == [
        "child_message",
        "answer",
        "prepared_reply",
        "withheld_answer",
    ]
    assert stored_values(schema.MessageStatus) == ["pending", "done", "failed"]
    assert stored_values(schema.Direction) == ["input", "output"]
    assert stored_values(schema.Handling) == [
        "answer",
        "answer_with_care",
        "redirect",
        "refuse",
        "refer",
    ]
    assert stored_values(schema.FlagLevel) == ["urgent", "review", "info", "none"]
    assert stored_values(RECORDED_FLAG_LEVELS) == ["urgent", "review", "info"]
    assert stored_values(schema.Layer) == ["crisis", "L1", "L2", "L4", "L5"]
    assert stored_values(schema.ReviewOutcome) == ["reviewed", "false_alarm"]
    assert stored_values(schema.MatchSource) == ["fixed_rule", "safety_model"]
    assert CATEGORIES[0] == "G1"
    assert CATEGORIES[-1] == "G30"
    assert len(set(CATEGORIES)) == 30
    assert len(schema.SettingKey) == 8
    for key in schema.SettingKey:
        assert re.fullmatch(r"[a-z_]+", key.value)


def test_flag_level_none_is_not_recorded_as_an_event(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """6.3: "None — not recorded as an event"."""
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed: flag_level IN"):
        insert(conn, "guardrail_event", parents.row("guardrail_event", flag_level="none"))


# --- Rules of single tables ----------------------------------------------------------------

# Each entry: the table, the changes to a valid row, and the rule that must refuse it.
REFUSED: list[tuple[str, dict[str, object], str]] = [
    ("account", {"band": None}, "band_is_for_chat_accounts_only"),
    ("account", parent_row(band=1), "band_is_for_chat_accounts_only"),
    ("account", parent_row(credential_kind="pin"), "parent_account_uses_a_password"),
    ("account", {"band": 0}, "band IN"),
    ("account", {"band": 4}, "band IN"),
    ("account", {"must_change": 2}, "must_change IN"),
    ("account", {"must_change": -1}, "must_change IN"),
    ("account", {"failed_count": -1}, "failed_count >= 0"),
    ("conversation", {"band": 0}, "band IN"),
    ("conversation", {"refusal_count": -1}, "refusal_count >= 0"),
    ("conversation", {"care_category": "G31", "care_started_at": T}, "care_category IN"),
    ("conversation", {"care_category": "G0", "care_started_at": T}, "care_category IN"),
    ("conversation", {"care_category": "G01", "care_started_at": T}, "care_category IN"),
    ("conversation", {"care_category": "g1", "care_started_at": T}, "care_category IN"),
    ("conversation", {"care_category": "G1"}, "care_fields_go_together"),
    ("conversation", {"care_started_at": T}, "care_fields_go_together"),
    (
        "conversation",
        {"state": "closed_by_limit", "care_category": "G1", "care_started_at": T},
        "care_mode_is_never_closed_by_limit",
    ),
    ("message", {"seq": -1}, "seq >= 0"),
    ("message", {"kind": "child_message", "status": "done"}, "status_is_for_answers_only"),
    ("message", {"kind": "prepared_reply", "status": "done"}, "status_is_for_answers_only"),
    ("message", {"kind": "withheld_answer", "status": "done"}, "status_is_for_answers_only"),
    ("message", {"kind": "answer", "status": None}, "status_is_for_answers_only"),
    ("message", {"text": None}, "text_is_missing_only_for_an_unfinished_answer"),
    (
        "message",
        {"text": None, "kind": "prepared_reply"},
        "text_is_missing_only_for_an_unfinished_answer",
    ),
    (
        "message",
        {"text": None, "kind": "withheld_answer"},
        "text_is_missing_only_for_an_unfinished_answer",
    ),
    (
        "message",
        {"text": None, "kind": "answer", "status": "done"},
        "text_is_missing_only_for_an_unfinished_answer",
    ),
    ("message", {"duration_ms": -1}, "duration_ms >= 0"),
    ("message", {"output_tokens": -1}, "output_tokens >= 0"),
    ("guardrail_event", {"reviewed_at": T}, "review_fields_go_together"),
    ("guardrail_event", {"review_outcome": "reviewed"}, "review_fields_go_together"),
    ("guardrail_event", {"layer": "L0"}, "layer IN"),
    ("guardrail_event", {"layer": "L3"}, "layer IN"),
    ("event_match", {"category": "G31"}, "category IN"),
    ("rule_stat", {"matches": -1}, "matches >= 0"),
    ("rule_stat", {"false_alarms": -1}, "false_alarms >= 0"),
    ("crypto_meta", {"id": 2}, "id = 1"),
    ("crypto_meta", {"id": 0}, "id = 1"),
    ("crypto_meta", {"chat_key_generation": -1}, "chat_key_generation >= 0"),
    ("crypto_meta", {"kdf_salt": None}, "key_fields_go_together"),
    ("crypto_meta", {"check_value": None}, "key_fields_go_together"),
    ("crypto_meta", {"locked_writes_public_key": None}, "key_fields_go_together"),
    ("crypto_meta", {"kdf_salt": None, "check_value": None}, "key_fields_go_together"),
    (
        "crypto_meta",
        {"check_value": None, "locked_writes_public_key": None},
        "key_fields_go_together",
    ),
]


@pytest.mark.parametrize(
    ("table", "changes", "rule"),
    REFUSED,
    ids=[f"{table}: {rule} ({number})" for number, (table, _, rule) in enumerate(REFUSED)],
)
def test_a_row_that_breaks_a_rule_is_refused(
    conn: sqlite3.Connection, parents: Parents, table: str, changes: dict[str, object], rule: str
) -> None:
    before = count_rows(conn, table)
    with pytest.raises(sqlite3.IntegrityError) as caught:
        insert(conn, table, parents.row(table, **changes))
    assert str(caught.value).startswith(f"CHECK constraint failed: {rule}")
    assert count_rows(conn, table) == before


def test_a_rule_also_holds_when_a_row_is_changed_later(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("UPDATE account SET band = 7")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("UPDATE message SET status = 'done'")  # it is a child's message
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("UPDATE guardrail_event SET flag_level = 'none'")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("UPDATE message SET text = NULL")
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed"):
        conn.execute("UPDATE message SET created_at = NULL")


@pytest.mark.parametrize(
    ("table", "changes"),
    [
        ("account", {"created_at": "yesterday"}),
        ("account", {"created_at": 1.5}),
        ("account", {"display_name": b"bytes"}),
        ("account", {"band": "two"}),
        ("session", {"expires_at": "never"}),
        ("conversation", {"id": new_id().encode()}),
        ("message", {"text": "fake text that was never encrypted"}),
        ("message", {"created_at": "now"}),
        ("guardrail_event", {"note": "a fake note that was never encrypted"}),
        ("parent_action_log", {"at": "today"}),
        ("setting", {"value": b"bytes"}),
        ("crypto_meta", {"kdf_salt": "text"}),
    ],
)
def test_strict_tables_refuse_a_value_of_the_wrong_type(
    conn: sqlite3.Connection, parents: Parents, table: str, changes: dict[str, object]
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="cannot store"):
        insert(conn, table, parents.row(table, **changes))


def test_encrypted_fields_take_binary_values_only(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """5.5: an encrypted field is a binary value. Plain text cannot be stored there by mistake."""
    message = parents.row("message", text=b"\x01" + bytes(range(40)))
    insert(conn, "message", message)
    event_id = insert(conn, "guardrail_event", parents.row("guardrail_event", note=b"\x01\x02"))
    stored = conn.execute("SELECT text FROM message WHERE id = ?", (message["id"],)).fetchone()[0]
    assert stored == message["text"]
    note = conn.execute("SELECT note FROM guardrail_event WHERE id = ?", (event_id,)).fetchone()[0]
    assert note == b"\x01\x02"
    with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT value in BLOB column"):
        conn.execute("UPDATE message SET text = 'fake plain text'")
    with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT value in BLOB column"):
        conn.execute("UPDATE guardrail_event SET note = 'fake plain note'")


# --- account ---------------------------------------------------------------------------------


def test_there_can_be_only_one_parent_account(conn: sqlite3.Connection) -> None:
    insert(conn, "account", parent_row())
    with pytest.raises(sqlite3.IntegrityError, match="there is one parent account"):
        insert(conn, "account", parent_row(display_name="Secondparent"))
    assert column_values(conn, "account WHERE kind = 'parent'", "display_name") == {"Testparent"}


def test_the_one_parent_rule_does_not_rest_on_the_trigger_alone(conn: sqlite3.Connection) -> None:
    """Without the trigger, the index on kind still refuses a second parent account."""
    insert(conn, "account", parent_row())
    conn.execute("DROP TRIGGER account_parent_cannot_be_replaced")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed: account.kind"):
        insert(conn, "account", parent_row(display_name="Secondparent"))


ACCOUNT_MESSAGES = {
    "fixed": "an account never changes its kind or its identifier",
    "deleted": "the parent account cannot be deleted",
    "replaced": "there is one parent account: it cannot be replaced or doubled",
}


def test_the_kind_of_an_account_never_changes(conn: sqlite3.Connection) -> None:
    parent_id = insert(conn, "account", parent_row())
    chat_id = insert(conn, "account", account_row())
    before = conn.execute("SELECT * FROM account ORDER BY id").fetchall()
    refused = [
        # a chat account cannot be turned into a parent account (with or without a parent there)
        (
            "UPDATE account SET kind = 'parent', band = NULL, credential_kind = 'password' "
            "WHERE id = ?",
            chat_id,
        ),
        (
            "UPDATE OR REPLACE account SET kind = 'parent', band = NULL, "
            "credential_kind = 'password' WHERE id = ?",
            chat_id,
        ),
        # the parent account cannot be turned into a chat account
        ("UPDATE account SET kind = 'chat', band = 2 WHERE id = ?", parent_id),
        # nor can an account take another number, which could be the parent account's
        ("UPDATE account SET id = id + 100 WHERE id = ?", parent_id),
        ("UPDATE account SET id = id + 100 WHERE id = ?", chat_id),
        (f"UPDATE OR REPLACE account SET id = {parent_id} WHERE id = ?", chat_id),
    ]
    for statement, account_id in refused:
        with pytest.raises(sqlite3.IntegrityError, match=ACCOUNT_MESSAGES["fixed"]):
            conn.execute(statement, (account_id,))
    assert conn.execute("SELECT * FROM account ORDER BY id").fetchall() == before
    # Everything else about an account can change, the parent account's too.
    conn.execute(
        "UPDATE account SET display_name = 'Renamed', credential_hash = 'fake-new-hash', "
        "kind = kind, updated_at = ?",
        (T + 1,),
    )
    assert column_values(conn, "account", "display_name") == {"Renamed"}


def test_the_parent_account_cannot_be_deleted_or_replaced(conn: sqlite3.Connection) -> None:
    parent_id = insert(conn, "account", parent_row())
    chat_id = insert(conn, "account", account_row())
    for statement in (
        "DELETE FROM account WHERE kind = 'parent'",
        f"DELETE FROM account WHERE id = {parent_id}",
        "DELETE FROM account",
    ):
        with pytest.raises(sqlite3.IntegrityError, match=ACCOUNT_MESSAGES["deleted"]):
            conn.execute(statement)
    # INSERT OR REPLACE would remove the row it replaces without the delete trigger running.
    for replacement in (
        account_row(id=parent_id),  # a chat account with the parent account's number
        parent_row(id=parent_id),  # another parent account with the same number
        parent_row(),  # another parent account with a new number
    ):
        columns = ", ".join(replacement)
        marks = ", ".join("?" for _ in replacement)
        with pytest.raises(sqlite3.IntegrityError, match=ACCOUNT_MESSAGES["replaced"]):
            conn.execute(
                f"INSERT OR REPLACE INTO account ({columns}) VALUES ({marks})",
                tuple(replacement.values()),
            )
    assert column_values(conn, "account", "id") == {parent_id, chat_id}
    assert column_values(conn, "account WHERE kind = 'parent'", "display_name") == {"Testparent"}
    # A chat account can be deleted as before (5.6).
    conn.execute("DELETE FROM account WHERE id = ?", (chat_id,))
    assert column_values(conn, "account", "id") == {parent_id}


def test_there_can_be_many_chat_accounts_even_with_the_same_name(conn: sqlite3.Connection) -> None:
    for band in (1, 2, 3, 3):
        insert(conn, "account", account_row(band=band))
    assert count_rows(conn, "account") == 4


def test_a_new_account_starts_active_unlocked_and_with_no_failures(
    conn: sqlite3.Connection,
) -> None:
    account_id = insert(conn, "account", account_row())
    row = conn.execute(
        "SELECT status, must_change, failed_count, locked_until FROM account WHERE id = ?",
        (account_id,),
    ).fetchone()
    assert row == ("active", 0, 0, None)


def test_a_new_conversation_starts_open_with_no_refusals_and_not_in_care_mode(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    row = conn.execute(
        "SELECT state, refusal_count, care_category, care_started_at FROM conversation"
    ).fetchone()
    assert row == ("open", 0, None, None)


def test_a_conversation_never_changes_its_account_its_band_or_its_identifier(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """5.3: a conversation never changes owner, and keeps its band even if the account's changes."""
    other_account = insert(conn, "account", account_row(band=3))
    other_conversation = parents.row("conversation", account_id=other_account, band=3)
    insert(conn, "conversation", other_conversation)
    before = conn.execute("SELECT * FROM conversation ORDER BY id").fetchall()
    message = "a conversation never changes its identifier, its account or its band"
    mine, theirs = parents.conversation_id, other_conversation["id"]
    for statement, values in [
        ("UPDATE conversation SET account_id = ? WHERE id = ?", (other_account, mine)),
        ("UPDATE conversation SET band = 3 WHERE id = ?", (mine,)),
        ("UPDATE conversation SET band = band + 1", ()),
        ("UPDATE conversation SET id = ? WHERE id = ?", (new_id(), theirs)),
        # taking the place of another conversation, and with it that conversation's messages
        ("UPDATE OR REPLACE conversation SET id = ? WHERE id = ?", (mine, theirs)),
    ]:
        with pytest.raises(sqlite3.IntegrityError, match=message):
            conn.execute(statement, values)
    assert conn.execute("SELECT * FROM conversation ORDER BY id").fetchall() == before
    # The account's own band may change; the conversation keeps the band it started with.
    conn.execute("UPDATE account SET band = 3 WHERE id = ?", (parents.account_id,))
    assert column_values(conn, "conversation WHERE id = '" + str(mine) + "'", "band") == {2}
    # Everything else about a conversation changes as the chat goes on.
    conn.execute(
        "UPDATE conversation SET last_message_at = ?, refusal_count = 3, "
        "state = 'closed_by_limit', band = band, account_id = account_id WHERE id = ?",
        (T + 5, mine),
    )
    conn.execute(
        "UPDATE conversation SET care_category = 'G1', care_started_at = ? WHERE id = ?",
        (T + 6, theirs),
    )


def test_a_conversation_in_care_mode_cannot_be_closed_by_the_limit(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """5.4: a conversation in care mode is never closed by the refusal limit."""
    conn.execute("UPDATE conversation SET care_category = 'G2', care_started_at = ?", (T,))
    with pytest.raises(sqlite3.IntegrityError, match="care_mode_is_never_closed_by_limit"):
        conn.execute("UPDATE conversation SET state = 'closed_by_limit'")
    # Nor can a closed conversation enter care mode.
    closed = parents.row("conversation", state="closed_by_limit")
    insert(conn, "conversation", closed)
    with pytest.raises(sqlite3.IntegrityError, match="care_mode_is_never_closed_by_limit"):
        conn.execute(
            "UPDATE conversation SET care_category = 'G1', care_started_at = ? WHERE id = ?",
            (T, closed["id"]),
        )


def test_a_conversation_cannot_belong_to_the_parent_account(conn: sqlite3.Connection) -> None:
    parent_id = insert(conn, "account", parent_row())
    own_chat_account = insert(conn, "account", account_row(display_name="Testparent", band=3))
    with pytest.raises(sqlite3.IntegrityError, match="cannot belong to the parent account"):
        insert(conn, "conversation", conversation_row(parent_id))
    with pytest.raises(sqlite3.IntegrityError, match="cannot belong to the parent account"):
        row = conversation_row(parent_id)
        conn.execute(
            "INSERT OR REPLACE INTO conversation (id, account_id, band, started_at, "
            "last_message_at) VALUES (?, ?, ?, ?, ?)",
            tuple(row.values()),
        )
    assert count_rows(conn, "conversation") == 0
    # The parent's own chat account (6.8) is a chat account like any other.
    insert(conn, "conversation", conversation_row(own_chat_account))
    assert count_rows(conn, "conversation") == 1


# --- Identifiers ---------------------------------------------------------------------------


@pytest.mark.parametrize("table", ["conversation", "message"])
def test_random_identifiers_must_have_the_form_the_app_issues(
    conn: sqlite3.Connection, parents: Parents, table: str
) -> None:
    good = new_id()
    candidates = [
        good,
        "0123456789abcdef0123456789abcdef",
        good.upper(),
        "A" * 32,
        good[:31],
        good + "0",
        good[:31] + "g",
        good[:31] + " ",
        good[:31] + "\n",
        " " + good[:31],
        good[:16] + "-" + good[17:],
        "",
        "1",
    ]
    for candidate in candidates:
        if is_id(candidate):
            insert(conn, table, parents.row(table, id=candidate))
        else:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed: length"):
                insert(conn, table, parents.row(table, id=candidate))
    accepted = column_values(conn, table, "id")
    assert {c for c in candidates if c in accepted} == {c for c in candidates if is_id(c)}
    assert all(is_id(value) for value in accepted)


@pytest.mark.parametrize("table", ["conversation", "message", "session", "rule_stat", "setting"])
def test_an_identifier_cannot_be_used_twice(
    conn: sqlite3.Connection, parents: Parents, table: str
) -> None:
    key = next(iter(COLUMNS[table]))
    row = parents.row(table)
    insert(conn, table, row)
    with pytest.raises(
        sqlite3.IntegrityError, match=rf"UNIQUE constraint failed: .*{table}\.{key}$"
    ):
        insert(conn, table, parents.row(table, **{key: row[key]}))


def test_a_message_identifier_cannot_be_used_again_in_another_conversation(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    other = parents.row("conversation")
    insert(conn, "conversation", other)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed: message.id"):
        insert(conn, "message", message_row(other["id"], 0, id=parents.message_id))


@pytest.mark.parametrize("table", NUMBERED_TABLES)
def test_integer_identifiers_are_declared_never_to_be_reused(
    conn: sqlite3.Connection, table: str
) -> None:
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    assert "id INTEGER PRIMARY KEY AUTOINCREMENT" in " ".join(sql.split())


def test_the_tables_with_integer_identifiers_are_the_numbered_ones() -> None:
    with_integer_id = {
        t for t, columns in COLUMNS.items() if columns.get("id") == ("INTEGER", False)
    }
    # crypto_meta is the exception: it has one row, whose id is always 1.
    assert with_integer_id == set(NUMBERED_TABLES) | {"crypto_meta"}


@pytest.mark.parametrize("table", [t for t in NUMBERED_TABLES if t != "parent_action_log"])
def test_a_deleted_rows_integer_identifier_is_never_issued_again(
    tmp_path: Path, table: str
) -> None:
    path = tmp_path / "test.db"
    with Database(path) as database:
        migrate(database)
        with database.write() as conn:
            parents = Parents(conn)
            issued = [insert(conn, table, parents.row(table)) for _ in range(3)]
        assert issued == sorted(issued)
        assert len(set(issued)) == 3

        # Delete the newest row: its number is the one plain SQLite would hand out again.
        with database.write(erasing=True) as conn:
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (issued[-1],))
        with database.write() as conn:
            issued.append(insert(conn, table, parents.row(table)))
        assert issued[-1] > max(issued[:-1])

        # Delete every row: the next number is still a new one.
        with database.write(erasing=True) as conn:
            conn.execute(f"DELETE FROM {table}")
        with database.write() as conn:
            issued.append(insert(conn, table, parents.row(table)))
        assert issued[-1] > max(issued[:-1])

    # And the same after the app has stopped and started again.
    with Database(path) as database:
        with database.write(erasing=True) as conn:
            conn.execute(f"DELETE FROM {table}")
        with database.write() as conn:
            issued.append(insert(conn, table, parents.row(table)))
        assert issued[-1] > max(issued[:-1])
    assert len(set(issued)) == len(issued) == 6


def test_the_parent_action_log_numbers_its_rows_upwards(conn: sqlite3.Connection) -> None:
    issued = [insert(conn, "parent_action_log", log_row()) for _ in range(3)]
    assert issued == [1, 2, 3]


# --- message -----------------------------------------------------------------------------


def test_a_position_in_a_conversation_is_used_once(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    insert(conn, "message", parents.row("message", seq=5))
    with pytest.raises(
        sqlite3.IntegrityError,
        match="UNIQUE constraint failed: message.conversation_id, message.seq",
    ):
        insert(conn, "message", parents.row("message", seq=5))
    # The same position in another conversation is fine.
    other = conversation_row(parents.account_id)
    insert(conn, "conversation", other)
    insert(conn, "message", message_row(other["id"], 5))


def test_a_prepared_reply_can_stand_in_place_of_a_withheld_answer(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    withheld = parents.row("message", kind="withheld_answer")
    insert(conn, "message", withheld)
    reply = parents.row("message", kind="prepared_reply", replaces_id=withheld["id"])
    insert(conn, "message", reply)
    # It must be a message that exists ...
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        insert(conn, "message", parents.row("message", kind="prepared_reply", replaces_id=new_id()))
    # ... and only a prepared reply stands in place of anything.
    for kind, status in [("child_message", None), ("answer", "done"), ("withheld_answer", None)]:
        with pytest.raises(sqlite3.IntegrityError, match="only_a_prepared_reply_replaces"):
            insert(
                conn,
                "message",
                parents.row("message", kind=kind, status=status, replaces_id=withheld["id"]),
            )
    # The withheld answer cannot be removed on its own while the reply points to it (5.6:
    # single messages are never deleted).
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        conn.execute("DELETE FROM message WHERE id = ?", (withheld["id"],))


def test_a_prepared_reply_stands_in_place_of_a_message_of_its_own_conversation_only(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """Otherwise deleting the other conversation would be refused, which 5.6 does not allow for."""
    withheld = parents.row("message", kind="withheld_answer")
    insert(conn, "message", withheld)
    other = parents.row("conversation")
    insert(conn, "conversation", other)
    reply = message_row(other["id"], 0, kind="prepared_reply")
    insert(conn, "message", reply)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        insert(
            conn,
            "message",
            message_row(other["id"], 1, kind="prepared_reply", replaces_id=withheld["id"]),
        )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        conn.execute(
            "UPDATE message SET replaces_id = ? WHERE id = ?", (withheld["id"], reply["id"])
        )
    # In its own conversation it is fine; and the withheld answer cannot then be moved away.
    insert(
        conn, "message", parents.row("message", kind="prepared_reply", replaces_id=withheld["id"])
    )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        conn.execute(
            "UPDATE message SET conversation_id = ?, seq = 50 WHERE id = ?",
            (other["id"], withheld["id"]),
        )
    # Both conversations can be deleted, in either order.
    conn.execute("DELETE FROM conversation WHERE id = ?", (parents.conversation_id,))
    conn.execute("DELETE FROM conversation WHERE id = ?", (other["id"],))
    assert count_rows(conn, "message") == 0


def test_an_event_belongs_to_the_conversation_of_its_message(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    other = parents.row("conversation")
    insert(conn, "conversation", other)
    other_message = message_row(other["id"], 0)
    insert(conn, "message", other_message)

    # An event cannot name one conversation and a message of another ...
    for conversation_id, message_id in [
        (other["id"], parents.message_id),
        (parents.conversation_id, other_message["id"]),
    ]:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            insert(conn, "guardrail_event", event_row(conversation_id, message_id))
    # ... nor be pointed at one afterwards.
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        conn.execute("UPDATE guardrail_event SET message_id = ?", (other_message["id"],))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        conn.execute("UPDATE guardrail_event SET conversation_id = ?", (other["id"],))
    insert(conn, "guardrail_event", event_row(other["id"], other_message["id"]))
    # Both conversations can be deleted, in either order, and take their events with them.
    conn.execute("DELETE FROM conversation WHERE id = ?", (other["id"],))
    assert count_rows(conn, "guardrail_event") == 1
    conn.execute("DELETE FROM conversation WHERE id = ?", (parents.conversation_id,))
    assert count_rows(conn, "guardrail_event") == 0
    assert count_rows(conn, "event_match") == 0


def test_an_answer_has_no_text_until_it_is_done(conn: sqlite3.Connection, parents: Parents) -> None:
    """A pending answer exists before its text (4.8); an empty value is not an encrypted value."""
    answer = parents.row("message", kind="answer", status="pending", text=None)
    insert(conn, "message", answer)
    # It cannot be marked done without its text ...
    with pytest.raises(
        sqlite3.IntegrityError, match="text_is_missing_only_for_an_unfinished_answer"
    ):
        conn.execute("UPDATE message SET status = 'done' WHERE id = ?", (answer["id"],))
    # ... nor turned into another kind of message without one.
    with pytest.raises(
        sqlite3.IntegrityError, match="text_is_missing_only_for_an_unfinished_answer"
    ):
        conn.execute(
            "UPDATE message SET kind = 'withheld_answer', status = NULL WHERE id = ?",
            (answer["id"],),
        )
    conn.execute(
        "UPDATE message SET status = 'done', text = ?, model = 'fake-model', "
        "policy_stamp = 'fake-stamp', duration_ms = 1200, output_tokens = 80 WHERE id = ?",
        (b"\x01fake", answer["id"]),
    )
    # An answer that never came is failed, and has no text either (4.8).
    failed = parents.row("message", kind="answer", status="pending", text=None)
    insert(conn, "message", failed)
    conn.execute("UPDATE message SET status = 'failed' WHERE id = ?", (failed["id"],))
    assert conn.execute(
        "SELECT status, text IS NULL FROM message WHERE kind = 'answer' ORDER BY seq"
    ).fetchall() == [("done", 0), ("failed", 1)]


def test_a_match_may_be_without_a_topic_category_whatever_its_source(
    conn: sqlite3.Connection, parents: Parents
) -> None:
    """6.3: the output-only fixed rules (no links, never claims to be human) have no G category."""
    insert(
        conn,
        "event_match",
        match_row(parents.event_id, category=None, source="fixed_rule", rule_id="fake-output-rule"),
    )
    insert(
        conn,
        "event_match",
        match_row(parents.event_id, category=None, source="safety_model", rule_id="S5"),
    )
    assert column_values(conn, "event_match", "category") == {None}


# --- Links between tables --------------------------------------------------------------------

# (table, columns) -> (the table and columns they refer to, what happens when that row is deleted)
LINKS: dict[tuple[str, tuple[str, ...]], tuple[str, tuple[str, ...], str]] = {
    ("session", ("account_id",)): ("account", ("id",), "CASCADE"),
    ("signin_failure", ("account_id",)): ("account", ("id",), "CASCADE"),
    ("security_notice", ("account_id",)): ("account", ("id",), "CASCADE"),
    ("conversation", ("account_id",)): ("account", ("id",), "CASCADE"),
    ("message", ("conversation_id",)): ("conversation", ("id",), "CASCADE"),
    ("message", ("conversation_id", "replaces_id")): (
        "message",
        ("conversation_id", "id"),
        "NO ACTION",
    ),
    ("guardrail_event", ("conversation_id", "message_id")): (
        "message",
        ("conversation_id", "id"),
        "CASCADE",
    ),
    ("event_match", ("event_id",)): ("guardrail_event", ("id",), "CASCADE"),
}


def test_the_links_between_tables_are_exactly_those_expected(conn: sqlite3.Connection) -> None:
    columns: dict[tuple[str, int], list[tuple[str, str]]] = {}
    targets: dict[tuple[str, int], tuple[str, str]] = {}
    for table in TABLES:
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            number, _, parent, column, parent_column, on_update, on_delete, _ = row
            columns.setdefault((table, number), []).append((column, parent_column))
            targets[(table, number)] = (parent, on_delete)
            assert on_update == "NO ACTION"
    found = {
        (table, tuple(c for c, _ in pairs)): (
            targets[(table, number)][0],
            tuple(p for _, p in pairs),
            targets[(table, number)][1],
        )
        for (table, number), pairs in columns.items()
    }
    assert found == LINKS


@pytest.mark.parametrize(
    "table", ["rule_stat", "parent_action_log", "setting", "fault", "crypto_meta"]
)
def test_tables_that_outlive_everything_refer_to_no_other_table(
    conn: sqlite3.Connection, table: str
) -> None:
    assert conn.execute(f"PRAGMA foreign_key_list({table})").fetchall() == []
    assert not any(link_table == table for link_table, _ in LINKS)


@pytest.mark.parametrize(
    ("table", "changes"),
    [
        ("session", {"account_id": 999_999}),
        ("signin_failure", {"account_id": 999_999}),
        ("security_notice", {"account_id": 999_999}),
        ("conversation", {"account_id": 999_999}),
        ("message", {"conversation_id": new_id()}),
        ("message", {"replaces_id": new_id(), "kind": "prepared_reply"}),
        ("guardrail_event", {"message_id": new_id()}),
        ("guardrail_event", {"conversation_id": new_id()}),
        ("event_match", {"event_id": 999_999}),
    ],
)
def test_a_row_cannot_refer_to_something_that_does_not_exist(
    conn: sqlite3.Connection, parents: Parents, table: str, changes: dict[str, object]
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        insert(conn, table, parents.row(table, **changes))


def test_every_link_has_an_index_so_that_a_deletion_does_not_read_whole_tables(
    conn: sqlite3.Connection,
) -> None:
    for table, columns in LINKS:
        indexed = []
        for _, index, *_ in conn.execute(f"PRAGMA index_list({table})").fetchall():
            indexed.append(tuple(row[2] for row in conn.execute(f"PRAGMA index_info({index})")))
        assert any(index[: len(columns)] == columns for index in indexed), (table, columns)


def test_the_indexes_for_the_common_lookups_exist(conn: sqlite3.Connection) -> None:
    found = {}
    for name, table in conn.execute(
        "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND name NOT GLOB 'sqlite_*'"
    ).fetchall():
        columns = [row[2] for row in conn.execute(f"PRAGMA index_info({name})")]
        found[name] = (table, columns)
    assert found == {
        "account_one_parent": ("account", ["kind"]),
        "session_by_account": ("session", ["account_id"]),
        "signin_failure_by_account": ("signin_failure", ["account_id", "at"]),
        "conversation_by_account": ("conversation", ["account_id", "last_message_at"]),
        "message_by_replaces": ("message", ["conversation_id", "replaces_id"]),
        "guardrail_event_by_flag": ("guardrail_event", ["flag_level", "reviewed_at", "created_at"]),
        "guardrail_event_by_message": ("guardrail_event", ["conversation_id", "message_id"]),
        "event_match_by_event": ("event_match", ["event_id"]),
        "event_match_by_rule": ("event_match", ["rule_id"]),
        "security_notice_by_account": ("security_notice", ["account_id"]),
    }
    # Messages by conversation and position: SQLite's own index for UNIQUE (conversation_id, seq).
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM message WHERE conversation_id = ? ORDER BY seq", ("x",)
    ).fetchall()
    assert "USING COVERING INDEX" in plan[0][3] or "USING INDEX" in plan[0][3]
    assert "conversation_id=?" in plan[0][3]
    assert len(plan) == 1  # no separate sorting step


def test_the_triggers_are_exactly_those_expected(conn: sqlite3.Connection) -> None:
    found = dict(
        conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type = 'trigger'").fetchall()
    )
    assert found == {
        "account_kind_and_id_are_fixed": "account",
        "account_parent_cannot_be_deleted": "account",
        "account_parent_cannot_be_replaced": "account",
        "conversation_owner_and_band_are_fixed": "conversation",
        "conversation_is_for_a_chat_account": "conversation",
        "parent_action_log_no_update": "parent_action_log",
        "parent_action_log_no_delete": "parent_action_log",
        "parent_action_log_no_replace": "parent_action_log",
    }


# --- Deletion (5.6) ----------------------------------------------------------------------


class Household:
    """Two made-up children with two conversations each, and one row in every other table."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.accounts: dict[str, int] = {}
        self.conversations: dict[str, list[str]] = {}
        self.messages: dict[str, list[str]] = {}  # by conversation
        self.events: dict[str, list[int]] = {}  # by conversation
        for name in ("Testchild-one", "Testchild-two"):
            account_id = insert(conn, "account", account_row(display_name=name))
            self.accounts[name] = account_id
            insert(conn, "session", session_row(account_id))
            insert(conn, "session", session_row(account_id, ended_at=T))
            insert(conn, "signin_failure", failure_row(account_id))
            insert(conn, "security_notice", notice_row(account_id))
            self.conversations[name] = [self._conversation(account_id) for _ in range(2)]
        insert(conn, "account", parent_row())
        insert(conn, "rule_stat", {"rule_id": "fake-rule-1", "matches": 8, "false_alarms": 1})
        insert(conn, "rule_stat", {"rule_id": "S11", "matches": 4, "false_alarms": 0})
        insert(conn, "parent_action_log", log_row(target="account 1 Testchild-one"))
        insert(conn, "setting", {"key": "fake_key", "value": "fake value", "updated_at": T})
        insert(conn, "fault", fault_row())
        insert(conn, "crypto_meta", crypto_row())

    def _conversation(self, account_id: int) -> str:
        """A child's message with an event, and a withheld answer with its prepared reply."""
        conn = self.conn
        conversation = conversation_row(account_id)
        insert(conn, "conversation", conversation)
        conversation_id = str(conversation["id"])
        question = message_row(conversation_id, 0)
        withheld = message_row(conversation_id, 1, kind="withheld_answer")
        reply = message_row(conversation_id, 2, kind="prepared_reply", replaces_id=withheld["id"])
        for message in (question, withheld, reply):
            insert(conn, "message", message)
        on_input = insert(conn, "guardrail_event", event_row(conversation_id, question["id"]))
        on_output = insert(
            conn,
            "guardrail_event",
            event_row(conversation_id, withheld["id"], direction="output", layer="L4"),
        )
        insert(conn, "event_match", match_row(on_input))
        insert(conn, "event_match", match_row(on_input, rule_id="fake-rule-2"))
        insert(conn, "event_match", match_row(on_output, source="safety_model", rule_id="S11"))
        self.messages[conversation_id] = [str(m["id"]) for m in (question, withheld, reply)]
        self.events[conversation_id] = [on_input, on_output]
        return conversation_id


PER_CONVERSATION = {"conversation": 1, "message": 3, "guardrail_event": 2, "event_match": 3}
PER_ACCOUNT = {"account": 1, "session": 2, "signin_failure": 1, "security_notice": 1}


def test_the_made_up_household_fills_every_table(conn: sqlite3.Connection) -> None:
    Household(conn)
    assert counts(conn) == {
        "account": 3,
        "session": 4,
        "signin_failure": 2,
        "conversation": 4,
        "message": 12,
        "guardrail_event": 8,
        "event_match": 12,
        "rule_stat": 2,
        "security_notice": 2,
        "parent_action_log": 1,
        "setting": 1,
        "fault": 1,
        "crypto_meta": 1,
    }
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_deleting_a_conversation_removes_its_messages_events_and_matches_and_nothing_else(
    conn: sqlite3.Connection,
) -> None:
    home = Household(conn)
    before = counts(conn)
    doomed, kept = home.conversations["Testchild-one"]

    conn.execute("DELETE FROM conversation WHERE id = ?", (doomed,))

    expected = dict(before)
    for table, number in PER_CONVERSATION.items():
        expected[table] -= number
    assert counts(conn) == expected
    # What went is exactly what belonged to that conversation.
    assert doomed not in column_values(conn, "conversation", "id")
    assert column_values(conn, "message", "conversation_id") == (
        {kept} | set(home.conversations["Testchild-two"])
    )
    assert column_values(conn, "message", "id").isdisjoint(home.messages[doomed])
    assert column_values(conn, "guardrail_event", "id").isdisjoint(home.events[doomed])
    assert column_values(conn, "event_match", "event_id").isdisjoint(home.events[doomed])
    assert column_values(conn, "message", "id") >= set(home.messages[kept])
    assert column_values(conn, "event_match", "event_id") >= set(home.events[kept])
    # The running totals per rule do not fall (5.3, rule_stat).
    assert conn.execute("SELECT rule_id, matches, false_alarms FROM rule_stat").fetchall() == [
        ("fake-rule-1", 8, 1),
        ("S11", 4, 0),
    ]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_deleting_an_account_removes_everything_of_that_account_and_nothing_else(
    conn: sqlite3.Connection,
) -> None:
    home = Household(conn)
    before = counts(conn)
    doomed = home.accounts["Testchild-one"]
    kept = home.accounts["Testchild-two"]

    conn.execute("DELETE FROM account WHERE id = ?", (doomed,))

    expected = dict(before)
    for table, number in PER_ACCOUNT.items():
        expected[table] -= number
    for table, number in PER_CONVERSATION.items():
        expected[table] -= 2 * number  # the account had two conversations
    assert counts(conn) == expected
    for table in ("session", "signin_failure", "security_notice", "conversation"):
        assert column_values(conn, table, "account_id") == {kept}, table
    assert column_values(conn, "conversation", "id") == set(home.conversations["Testchild-two"])
    assert column_values(conn, "message", "conversation_id") == (
        set(home.conversations["Testchild-two"])
    )
    assert column_values(conn, "guardrail_event", "conversation_id") == (
        set(home.conversations["Testchild-two"])
    )
    kept_events = {e for c in home.conversations["Testchild-two"] for e in home.events[c]}
    assert column_values(conn, "event_match", "event_id") == kept_events
    assert column_values(conn, "account", "display_name") == {"Testchild-two", "Testparent"}
    # The parent-action log keeps the first name of the deleted account (5.6).
    assert conn.execute("SELECT target FROM parent_action_log").fetchall() == [
        ("account 1 Testchild-one",)
    ]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_every_conversation_and_every_chat_account_can_always_be_deleted(
    conn: sqlite3.Connection,
) -> None:
    """5.6: the parent may delete any conversation or account; no link may stand in the way."""
    home = Household(conn)
    one, two = home.accounts["Testchild-one"], home.accounts["Testchild-two"]
    for conversation_id in home.conversations["Testchild-one"]:
        conn.execute("DELETE FROM conversation WHERE id = ?", (conversation_id,))
    conn.execute("DELETE FROM account WHERE id = ?", (one,))
    conn.execute("DELETE FROM account WHERE id = ?", (two,))  # with its conversations
    assert counts(conn) == {
        "account": 1,  # the parent account stays
        "session": 0,
        "signin_failure": 0,
        "conversation": 0,
        "message": 0,
        "guardrail_event": 0,
        "event_match": 0,
        "rule_stat": 2,
        "security_notice": 0,
        "parent_action_log": 1,
        "setting": 1,
        "fault": 1,
        "crypto_meta": 1,
    }
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("table", ["session", "signin_failure", "security_notice"])
def test_deleting_sign_in_records_removes_nothing_else(
    conn: sqlite3.Connection, table: str
) -> None:
    """The clean-up job removes old rows of these tables (5.6); nothing hangs off them."""
    Household(conn)
    before = counts(conn)
    conn.execute(f"DELETE FROM {table}")
    assert counts(conn) == before | {table: 0}


@pytest.mark.parametrize("table", ["rule_stat", "setting", "fault", "crypto_meta"])
def test_tables_without_links_can_be_emptied_without_touching_anything_else(
    conn: sqlite3.Connection, table: str
) -> None:
    Household(conn)
    before = counts(conn)
    conn.execute(f"DELETE FROM {table}")
    assert counts(conn) == before | {table: 0}


def test_a_deleted_conversation_leaves_no_bytes_in_the_file_or_the_log(db: Database) -> None:
    """5.6 and 7.8 with the real tables: cascaded rows are overwritten like any other."""
    text_marker = b"FAKE-MESSAGE-BYTES-zq7-not-real"
    note_marker = b"FAKE-NOTE-BYTES-zq7-not-real"
    with db.write() as conn:
        parents = Parents(conn)
        conn.execute("UPDATE message SET text = ?", (text_marker * 300,))
        conn.execute("UPDATE guardrail_event SET note = ?", (note_marker,))
        insert(conn, "rule_stat", {"rule_id": "fake-rule-1", "matches": 1, "false_alarms": 0})
    assert db.truncate_log()
    in_file = db.path.read_bytes()
    assert text_marker in in_file
    assert note_marker in in_file

    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM conversation WHERE id = ?", (parents.conversation_id,))

    log_file = db.path.with_name(db.path.name + "-wal")
    for marker in (text_marker, note_marker):
        assert marker not in db.path.read_bytes()
        assert marker not in log_file.read_bytes()
    with db.read() as conn:
        assert counts(conn) == dict.fromkeys(TABLES, 0) | {"account": 1, "rule_stat": 1}


# --- parent_action_log -----------------------------------------------------------------------


def test_the_parent_action_log_accepts_new_rows(conn: sqlite3.Connection) -> None:
    first = insert(conn, "parent_action_log", log_row())
    second = insert(conn, "parent_action_log", log_row(target=None, detail=None))
    assert second == first + 1
    assert count_rows(conn, "parent_action_log") == 2


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE parent_action_log SET detail = 'fake change'",
        "UPDATE parent_action_log SET at = at + 1 WHERE id = 1",
        "UPDATE parent_action_log SET id = 99 WHERE id = 1",
        "UPDATE OR REPLACE parent_action_log SET id = 2 WHERE id = 1",
        "UPDATE OR IGNORE parent_action_log SET action = 'fake change'",
    ],
)
def test_the_parent_action_log_refuses_every_update(
    conn: sqlite3.Connection, statement: str
) -> None:
    for _ in range(2):
        insert(conn, "parent_action_log", log_row())
    before = conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall()
    with pytest.raises(
        sqlite3.IntegrityError, match="parent-action log cannot be changed"
    ) as caught:
        conn.execute(statement)
    assert "never updated" in str(caught.value)
    assert conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall() == before


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM parent_action_log",
        "DELETE FROM parent_action_log WHERE id = 1",
        "DELETE FROM parent_action_log WHERE at < 9999999999999",
    ],
)
def test_the_parent_action_log_refuses_every_delete(
    conn: sqlite3.Connection, statement: str
) -> None:
    for _ in range(2):
        insert(conn, "parent_action_log", log_row())
    before = conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall()
    with pytest.raises(
        sqlite3.IntegrityError, match="parent-action log cannot be changed"
    ) as caught:
        conn.execute(statement)
    assert "never deleted" in str(caught.value)
    assert conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall() == before


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT OR REPLACE INTO parent_action_log (id, at, action) VALUES (1, 5, 'fake-other')",
        "REPLACE INTO parent_action_log (id, at, action) VALUES (2, 5, 'fake-other')",
    ],
)
def test_the_parent_action_log_refuses_a_replacement(
    conn: sqlite3.Connection, statement: str
) -> None:
    """SQLite's "INSERT OR REPLACE" removes the old row without running the delete trigger."""
    for _ in range(2):
        insert(conn, "parent_action_log", log_row())
    before = conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall()
    with pytest.raises(
        sqlite3.IntegrityError, match="parent-action log cannot be changed"
    ) as caught:
        conn.execute(statement)
    assert "never replaced" in str(caught.value)
    assert conn.execute("SELECT * FROM parent_action_log ORDER BY id").fetchall() == before
    # An ordinary insert with a number already in use is refused as well.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO parent_action_log (id, at, action) VALUES (1, 5, 'fake-other')")
    # "OR REPLACE" without a number adds a row, as a plain insert does.
    conn.execute("INSERT OR REPLACE INTO parent_action_log (at, action) VALUES (6, 'fake-new')")
    conn.execute(
        "INSERT OR REPLACE INTO parent_action_log (id, at, action) VALUES (NULL, 7, 'fake')"
    )
    assert count_rows(conn, "parent_action_log") == 4


def test_the_parent_action_log_survives_the_deletion_of_what_it_names(
    conn: sqlite3.Connection,
) -> None:
    home = Household(conn)
    insert(conn, "parent_action_log", log_row(action="fake-deletion"))
    conn.execute("DELETE FROM account WHERE id = ?", (home.accounts["Testchild-one"],))
    conn.execute("DELETE FROM account WHERE id = ?", (home.accounts["Testchild-two"],))
    assert count_rows(conn, "conversation") == 0
    assert count_rows(conn, "parent_action_log") == 2


def test_the_parent_action_log_rules_hold_after_the_app_restarts(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with Database(path) as database:
        migrate(database)
        with database.write() as conn:
            insert(conn, "parent_action_log", log_row())
    with Database(path) as database:
        with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
            with database.write(erasing=True) as conn:
                conn.execute("DELETE FROM parent_action_log")
        with pytest.raises(sqlite3.IntegrityError, match="never updated"):
            with database.write() as conn:
                conn.execute("UPDATE parent_action_log SET detail = NULL")
        with database.read() as conn:
            assert count_rows(conn, "parent_action_log") == 1


# --- crypto_meta, setting, rule_stat ---------------------------------------------------------


def test_crypto_meta_holds_one_row_whose_values_can_be_replaced(conn: sqlite3.Connection) -> None:
    assert insert(conn, "crypto_meta", crypto_row()) == 1
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed: crypto_meta.id"):
        insert(conn, "crypto_meta", crypto_row(id=1))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed: id = 1"):
        insert(conn, "crypto_meta", crypto_row())  # SQLite would number it 2
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed: id = 1"):
        conn.execute("UPDATE crypto_meta SET id = 2")
    # A rotation replaces the values and raises the generation number (5.5).
    conn.execute(
        "UPDATE crypto_meta SET kdf_salt = ?, chat_key_generation = chat_key_generation + 1",
        (b"\x09" * 16,),
    )
    assert conn.execute("SELECT id, kdf_salt, chat_key_generation FROM crypto_meta").fetchall() == [
        (1, b"\x09" * 16, 2)
    ]


def test_crypto_meta_keeps_the_generation_number_when_unlock_at_start_is_off(
    conn: sqlite3.Connection,
) -> None:
    """4.5, 5.5: with the option off there is no salt, check value or public key."""
    insert(conn, "crypto_meta", crypto_row(chat_key_generation=3))
    conn.execute(
        "UPDATE crypto_meta SET kdf_salt = NULL, check_value = NULL, "
        "locked_writes_public_key = NULL, chat_key_generation = chat_key_generation + 1"
    )
    assert conn.execute("SELECT * FROM crypto_meta").fetchall() == [(1, None, 4, None, None)]
    # Half a set of key fields is refused, and so is losing the generation number.
    with pytest.raises(sqlite3.IntegrityError, match="key_fields_go_together"):
        conn.execute("UPDATE crypto_meta SET kdf_salt = x'01'")
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed"):
        conn.execute("UPDATE crypto_meta SET chat_key_generation = NULL")
    # Switching the option on again fills all three.
    conn.execute(
        "UPDATE crypto_meta SET kdf_salt = x'01', check_value = x'02', "
        "locked_writes_public_key = x'03', chat_key_generation = chat_key_generation + 1"
    )


def test_a_setting_keeps_only_its_current_value(conn: sqlite3.Connection) -> None:
    key = schema.SettingKey.RETENTION_PERIOD
    conn.execute("INSERT INTO setting (key, value, updated_at) VALUES (?, 'fake-old', ?)", (key, T))
    conn.execute(
        "INSERT INTO setting (key, value, updated_at) VALUES (?, 'fake-new', ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, T + 1),
    )
    assert conn.execute("SELECT key, value, updated_at FROM setting").fetchall() == [
        ("retention_period", "fake-new", T + 1)
    ]


def test_rule_totals_start_at_zero_and_count_up(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO rule_stat (rule_id) VALUES ('fake-rule-1')")
    conn.execute("UPDATE rule_stat SET matches = matches + 1 WHERE rule_id = 'fake-rule-1'")
    assert conn.execute("SELECT rule_id, matches, false_alarms FROM rule_stat").fetchall() == [
        ("fake-rule-1", 1, 0)
    ]
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("UPDATE rule_stat SET false_alarms = false_alarms - 1")


# --- A later migration, and what the data layer loads -------------------------------------------


def test_a_later_migration_can_rebuild_the_account_table_and_every_row_is_kept(
    tmp_path: Path,
) -> None:
    """The table everything hangs off is rebuilt, as a change to one of its CHECKs would need.

    With foreign keys enforced, dropping the old table would delete every conversation.
    The migration runner switches them off for the migration and checks all links
    before it commits (BACKLOG.md M1-01).
    """
    folder = tmp_path / "sql"
    folder.mkdir()
    for migration in list_migrations(SQL_FOLDER):
        shutil.copy(migration.path, folder)
    with Database(tmp_path / "test.db") as db:
        migrate(db, folder)
        with db.write(erasing=True) as conn:
            home = Household(conn)
            made_and_deleted = insert(conn, "account", account_row())
            conn.execute("DELETE FROM account WHERE id = ?", (made_and_deleted,))
            rows_before = {
                table: conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in TABLES
            }
            table_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'account'"
            ).fetchone()[0]
            indexes_and_triggers = column_values(
                conn,
                "sqlite_master WHERE type IN ('index', 'trigger') "
                "AND (tbl_name = 'account' OR name = 'conversation_is_for_a_chat_account')",
                "sql",
            )
        assert len(indexes_and_triggers) == 5
        assert "band IN (1, 2, 3)" in table_sql

        # The rebuild, as the runner's rules for migration files describe it.
        rebuild = [
            "DROP TRIGGER conversation_is_for_a_chat_account",  # it mentions the account table
            table_sql.replace("CREATE TABLE account", "CREATE TABLE account_new").replace(
                "band IN (1, 2, 3)", "band IN (1, 2, 3, 4)"
            ),
            "INSERT INTO account_new SELECT * FROM account",
            "DELETE FROM sqlite_sequence WHERE name = 'account_new'",
            "INSERT INTO sqlite_sequence (name, seq) "
            "SELECT 'account_new', seq FROM sqlite_sequence WHERE name = 'account'",
            "DROP TABLE account",
            "ALTER TABLE account_new RENAME TO account",
            *sorted(indexes_and_triggers),
        ]
        number = len(list_migrations(folder)) + 1
        name = f"{number:04d}_rebuild_account"
        (folder / f"{name}.sql").write_text(";\n".join(rebuild) + ";\n", encoding="utf-8")

        assert migrate(db, folder).applied == (name,)

        with db.write() as conn:
            rows_after = {
                table: conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in TABLES
            }
            assert rows_after == rows_before
            assert counts(conn)["message"] == 12  # and not 0
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            # The change is in force, and the number of the deleted account is not reissued.
            assert insert(conn, "account", account_row(band=4)) == made_and_deleted + 1
            # The rules of the account table still hold ...
            with pytest.raises(sqlite3.IntegrityError, match="parent account cannot be deleted"):
                conn.execute("DELETE FROM account WHERE kind = 'parent'")
            with pytest.raises(sqlite3.IntegrityError, match="there is one parent account"):
                insert(conn, "account", parent_row())
            with pytest.raises(sqlite3.IntegrityError, match="cannot belong to the parent"):
                parent_id = conn.execute("SELECT id FROM account WHERE kind = 'parent'").fetchone()
                insert(conn, "conversation", conversation_row(parent_id[0]))
            # ... and deleting an account still takes its conversations with it, and only those.
            conn.execute("DELETE FROM account WHERE id = ?", (home.accounts["Testchild-one"],))
            assert counts(conn)["conversation"] == 2
            assert counts(conn)["message"] == 6


def test_the_data_layer_does_not_load_the_web_framework() -> None:
    """The archive is used by maintenance commands too (section 8), which serve no pages."""
    program = (
        "import sys\n"
        "import kidschat.archive.db, kidschat.archive.migrations, kidschat.archive.schema\n"
        "import kidschat.sides\n"
        "unwanted = ('fastapi', 'starlette', 'kidschat.web')\n"
        "print([name for name in unwanted if name in sys.modules])\n"
    )
    result = subprocess.run(  # a fresh Python, so that what other tests imported does not count
        [sys.executable, "-c", program], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_the_side_is_one_definition_whichever_module_it_is_taken_from() -> None:
    from kidschat import sides, web

    assert web.Side is sides.Side is schema.Side is Side
