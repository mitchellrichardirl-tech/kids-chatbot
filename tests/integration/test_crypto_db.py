"""Level B: encrypted text and crypto_meta in a real database file (ARCHITECTURE.md 5.5,
5.3 crypto_meta, 7.8; backlog M1-03).

The database is made by the app's own migrations, and every read and write goes
through ``Database``, as the app will do it.
"""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive.crypto import (
    BadCryptoMeta,
    ChatKeys,
    Column,
    CryptoMeta,
    DamagedValue,
    FieldFormat,
    LockedSealer,
    PlainSealer,
    Sealer,
    WrongSecret,
    format_of,
    generate_unlock_secret,
    load_crypto_meta,
    needs_reencryption,
    new_crypto_meta,
    read_crypto_meta,
    save_crypto_meta,
    unlock,
    write_crypto_meta,
)
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.ids import new_id
from kidschat.logs import Sensitive

pytestmark = pytest.mark.integration

MESSAGE = Column.MESSAGE_TEXT
NOTE = Column.GUARDRAIL_EVENT_NOTE

# Obviously made-up content, long and unusual enough not to occur in a file by chance.
MARKER = "FAKE-MARKER-zq7-not-real-text-zq7"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "archive.db") as database:
        migrate(database)
        yield database


@pytest.fixture
def conversation(db: Database) -> str:
    """A chat account with one conversation; returns the conversation's identifier."""
    conversation_id = new_id()
    with db.write() as conn:
        account_id = conn.execute(
            "INSERT INTO account (kind, display_name, band, credential_kind, credential_hash,"
            " created_at, updated_at) VALUES ('chat', 'Test child', 2, 'pin', 'x', 0, 0)"
        ).lastrowid
        conn.execute(
            "INSERT INTO conversation (id, account_id, band, started_at, last_message_at)"
            " VALUES (?, ?, 2, 0, 0)",
            (conversation_id, account_id),
        )
    return conversation_id


def add_message(db: Database, conversation_id: str, seq: int, sealer: Sealer, text: str) -> str:
    """Store a child's message, its text sealed for its own row; return its identifier."""
    message_id = new_id()
    value = sealer.seal(Sensitive(text), MESSAGE, message_id)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO message (id, conversation_id, seq, kind, text, created_at)"
            " VALUES (?, ?, ?, 'child_message', ?, 0)",
            (message_id, conversation_id, seq, value),
        )
    return message_id


def add_event(db: Database, conversation_id: str, message_id: str) -> int:
    with db.write() as conn:
        event_id = conn.execute(
            "INSERT INTO guardrail_event (conversation_id, message_id, direction, handling,"
            " flag_level, layer, policy_stamp, created_at)"
            " VALUES (?, ?, 'input', 'refer', 'urgent', 'crisis', 'test', 0)",
            (conversation_id, message_id),
        ).lastrowid
    assert event_id is not None
    return event_id


def set_note(db: Database, event_id: int, note: bytes) -> None:
    with db.write(erasing=True) as conn:  # it may replace a stored note
        conn.execute("UPDATE guardrail_event SET note = ? WHERE id = ?", (note, event_id))


def message_text(db: Database, message_id: str) -> bytes:
    with db.read() as conn:
        return conn.execute("SELECT text FROM message WHERE id = ?", (message_id,)).fetchone()[0]


def event_note(db: Database, event_id: int) -> bytes:
    with db.read() as conn:
        return conn.execute(
            "SELECT note FROM guardrail_event WHERE id = ?", (event_id,)
        ).fetchone()[0]


def on_disk(db: Database) -> bytes:
    """Everything SQLite has on disk for the database: the file and its write-ahead log."""
    wal = db.path.with_name(db.path.name + "-wal")
    return db.path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")


# --- crypto_meta ---------------------------------------------------------------------------


def test_there_is_no_crypto_meta_before_set_up(db: Database) -> None:
    assert load_crypto_meta(db) is None


def test_crypto_meta_is_written_and_read_back(db: Database) -> None:
    meta = new_crypto_meta(generate_unlock_secret())
    save_crypto_meta(db, meta)
    assert load_crypto_meta(db) == meta


def test_saving_again_replaces_the_one_row(db: Database) -> None:
    first = new_crypto_meta(generate_unlock_secret())
    second = new_crypto_meta(generate_unlock_secret(), generation=2)
    save_crypto_meta(db, first)
    save_crypto_meta(db, second)
    assert load_crypto_meta(db) == second
    with db.read() as conn:
        assert conn.execute("SELECT id FROM crypto_meta").fetchall() == [(1,)]
    assert first.kdf_salt is not None and first.kdf_salt not in on_disk(db)


def test_saving_is_an_erasing_write(db: Database) -> None:
    save_crypto_meta(db, new_crypto_meta(generate_unlock_secret()))
    wal = db.path.with_name(db.path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_a_meta_without_keys_is_stored_with_the_key_fields_empty(db: Database) -> None:
    save_crypto_meta(db, CryptoMeta(chat_key_generation=0))
    with db.read() as conn:
        row = conn.execute("SELECT * FROM crypto_meta").fetchone()
    assert row == (1, None, 0, None, None)
    assert load_crypto_meta(db) == CryptoMeta(chat_key_generation=0)


def test_switching_between_with_and_without_keys_keeps_one_row(db: Database) -> None:
    save_crypto_meta(db, CryptoMeta(chat_key_generation=0))
    meta = new_crypto_meta(generate_unlock_secret())
    save_crypto_meta(db, meta)
    assert load_crypto_meta(db) == meta
    save_crypto_meta(db, CryptoMeta(chat_key_generation=2))
    assert load_crypto_meta(db) == CryptoMeta(chat_key_generation=2)


def test_the_database_refuses_key_fields_that_are_not_together(db: Database) -> None:
    meta = new_crypto_meta(generate_unlock_secret())
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute(
            "INSERT INTO crypto_meta (id, kdf_salt, chat_key_generation) VALUES (1, ?, 1)",
            (meta.kdf_salt,),
        )


def test_a_stored_row_that_set_up_would_not_write_is_refused_on_reading(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO crypto_meta VALUES (1, ?, 1, ?, ?)", (b"short", b"\x01" * 51, bytes(32))
        )
    with pytest.raises(BadCryptoMeta):
        load_crypto_meta(db)


def test_writing_works_inside_a_larger_erasing_write(db: Database) -> None:
    meta = new_crypto_meta(generate_unlock_secret())
    with db.write(erasing=True) as conn:
        write_crypto_meta(conn, meta)
        assert read_crypto_meta(conn) == meta
    assert load_crypto_meta(db) == meta


# --- Stored text ---------------------------------------------------------------------------


@pytest.fixture
def secret() -> Sensitive[str]:
    return generate_unlock_secret()


@pytest.fixture
def keys(db: Database, secret: Sensitive[str]) -> Iterator[ChatKeys]:
    """Set-up, then an unlock from what was stored, as after a restart."""
    save_crypto_meta(db, new_crypto_meta(secret))
    meta = load_crypto_meta(db)
    assert meta is not None
    unlocked = unlock(meta, secret)
    yield unlocked
    unlocked.discard()


def test_encrypted_text_round_trips_through_the_database(
    db: Database, conversation: str, keys: ChatKeys
) -> None:
    text = "Dia dhuit! Tá brón orm 😢 " + MARKER
    message_id = add_message(db, conversation, 0, keys, text)
    event_id = add_event(db, conversation, message_id)
    set_note(db, event_id, keys.seal(Sensitive("Talked it through. " + MARKER), NOTE, event_id))
    assert keys.open(message_text(db, message_id), MESSAGE, message_id).reveal() == text
    assert keys.open(event_note(db, event_id), NOTE, event_id).reveal().startswith("Talked")
    assert MARKER.encode() not in on_disk(db)


def test_a_value_moved_to_another_row_in_the_database_fails(
    db: Database, conversation: str, keys: ChatKeys
) -> None:
    first = add_message(db, conversation, 0, keys, "first")
    second = add_message(db, conversation, 1, keys, "second")
    assert keys.open(message_text(db, second), MESSAGE, second).reveal() == "second"
    with db.write(erasing=True) as conn:  # someone copies the first text over the second
        conn.execute(
            "UPDATE message SET text = (SELECT text FROM message WHERE id = ?) WHERE id = ?",
            (first, second),
        )
    with pytest.raises(DamagedValue):
        keys.open(message_text(db, second), MESSAGE, second)
    event_id = add_event(db, conversation, first)
    set_note(db, event_id, message_text(db, first))  # a message's text moved into a note
    with pytest.raises(DamagedValue):
        keys.open(event_note(db, event_id), NOTE, event_id)


def test_a_wrong_secret_is_detected_against_the_stored_meta(db: Database, keys: ChatKeys) -> None:
    meta = load_crypto_meta(db)
    assert meta is not None
    with pytest.raises(WrongSecret):
        unlock(meta, generate_unlock_secret())


def test_text_written_while_locked_is_readable_after_unlock_and_reencrypted(
    db: Database, conversation: str, secret: Sensitive[str]
) -> None:
    save_crypto_meta(db, new_crypto_meta(secret))
    # Locked, after a restart: only the stored public key is there.
    meta = load_crypto_meta(db)
    assert meta is not None
    locked = LockedSealer(meta)
    message_id = add_message(db, conversation, 0, locked, MARKER)
    event_id = add_event(db, conversation, message_id)
    set_note(db, event_id, locked.seal(Sensitive("a note"), NOTE, event_id))
    old_values = [message_text(db, message_id), event_note(db, event_id)]
    assert all(needs_reencryption(value) for value in old_values)
    # Empty columns, which are left alone: an event with no note yet, and an answer
    # still pending (it has no text).
    event_without_note = add_event(db, conversation, message_id)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO message (id, conversation_id, seq, kind, status, created_at)"
            " VALUES (?, ?, 1, 'answer', 'pending', 0)",
            (new_id(), conversation),
        )

    # The unlock: re-encrypt every value written while locked, in one erasing write.
    keys = unlock(meta, secret)
    with db.write(erasing=True) as conn:
        rows = conn.execute("SELECT id, text FROM message WHERE text IS NOT NULL").fetchall()
        for row_id, value in rows:
            if needs_reencryption(value):
                conn.execute(
                    "UPDATE message SET text = ? WHERE id = ?",
                    (keys.reencrypt(value, MESSAGE, row_id), row_id),
                )
        rows = conn.execute(
            "SELECT id, note FROM guardrail_event WHERE note IS NOT NULL"
        ).fetchall()
        for row_id, value in rows:
            if needs_reencryption(value):
                conn.execute(
                    "UPDATE guardrail_event SET note = ? WHERE id = ?",
                    (keys.reencrypt(value, NOTE, row_id), row_id),
                )

    assert format_of(message_text(db, message_id)) is FieldFormat.CHAT_KEY
    assert format_of(event_note(db, event_id)) is FieldFormat.CHAT_KEY
    assert keys.open(message_text(db, message_id), MESSAGE, message_id).reveal() == MARKER
    assert keys.open(event_note(db, event_id), NOTE, event_id).reveal() == "a note"
    assert event_note(db, event_without_note) is None
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM message WHERE text IS NULL").fetchone()[0] == 1
    stored = on_disk(db)
    for old in old_values:  # overwritten in the file, and not left in the log
        assert old[1:33] not in stored
    keys.discard()


def test_plain_text_round_trips_when_unlock_at_start_is_off(
    db: Database, conversation: str
) -> None:
    save_crypto_meta(db, CryptoMeta(chat_key_generation=0))
    plain = PlainSealer()
    message_id = add_message(db, conversation, 0, plain, "Hello 👋")
    assert plain.open(message_text(db, message_id), MESSAGE, message_id).reveal() == "Hello 👋"
