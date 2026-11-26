"""Level B: the lock state (ARCHITECTURE.md 4.5, 5.5, 7.7; BACKLOG.md M1-07).

Against a real database file. The acceptance of M1-07: text written while locked is
readable after unlock and not before.
"""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive import crypto
from kidschat.archive import lock as lock_module
from kidschat.archive.conversations import Conversations
from kidschat.archive.crypto import (
    ChatKeys,
    Column,
    InvalidSecret,
    LockedSealer,
    PlainSealer,
    WrongMode,
    WrongSecret,
)
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock, LockState, SystemLocked, Unlocked
from kidschat.logs import Sensitive, capture
from kidschat.startup import open_archive

pytestmark = pytest.mark.integration

AOIFE = 2


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with open_archive(tmp_path) as opened:
        with opened.write() as conn:
            conn.execute(
                "INSERT INTO account (id, kind, display_name, band, credential_kind, "
                "credential_hash, created_at, updated_at) "
                "VALUES (?, 'chat', 'Aoife', 1, 'pin', 'not-a-real-hash', 1, 1)",
                (AOIFE,),
            )
        yield opened


def set_up_key(db: Database) -> Sensitive[str]:
    secret = crypto.generate_unlock_secret()
    crypto.save_crypto_meta(db, crypto.new_crypto_meta(secret))
    return secret


def stored(db: Database) -> list[bytes]:
    with db.read() as conn:
        return [row[0] for row in conn.execute("SELECT text FROM message ORDER BY seq")]


def actions(db: Database) -> list[tuple[str, str | None]]:
    with db.read() as conn:
        return conn.execute(
            "SELECT action, detail FROM parent_action_log WHERE action IN ('unlock', 'lock') "
            "ORDER BY id"
        ).fetchall()


def write(db: Database, lock: Lock, text: str) -> str:
    _, message = Conversations(db).add_child_message(AOIFE, None, Sensitive(text), lock.sealer())
    return message.id


# --- The three states ----------------------------------------------------------------------


def test_without_a_chat_key_the_system_is_plain_and_text_is_stored_as_it_is(db: Database) -> None:
    with capture() as lines:
        lock = Lock(db)
    assert lock.state is LockState.PLAIN and not lock.locked
    assert isinstance(lock.sealer(), PlainSealer) and isinstance(lock.opener(), PlainSealer)
    assert [line["event"] for line in lines] == ["lock_state"]
    assert lines[0]["fields"] == {"state": "plain"}
    write(db, lock, "TAGGED plain")
    assert stored(db) == [b"\x00TAGGED plain"]
    # Nothing to unlock or lock.
    with pytest.raises(WrongMode):
        lock.unlock(crypto.generate_unlock_secret())
    assert lock.lock() is False
    assert actions(db) == []


def test_with_a_chat_key_the_system_starts_locked_and_stores_to_the_public_key(
    db: Database,
) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    assert lock.state is LockState.LOCKED and lock.locked
    assert isinstance(lock.sealer(), LockedSealer)
    with pytest.raises(SystemLocked):
        lock.opener()
    message_id = write(db, lock, "TAGGED while locked")
    [blob] = stored(db)
    assert blob[0] == 2 and b"TAGGED" not in blob
    # Readable after unlock and not before (the acceptance of M1-07).
    with capture() as lines:
        done = lock.unlock(secret)
    assert done == Unlocked(reencrypted=1, unreadable=0, repaired=False)
    assert lock.state is LockState.UNLOCKED and not lock.locked
    keys = lock.opener()
    assert isinstance(keys, ChatKeys) and lock.sealer() is keys
    [blob] = stored(db)
    assert blob[0] == 1  # re-encrypted under the chat key (5.5)
    assert keys.open(blob, Column.MESSAGE_TEXT, message_id).reveal() == "TAGGED while locked"
    assert actions(db) == [("unlock", "values written while locked re-encrypted: 1")]
    assert [line["fields"] for line in lines if line["event"] == "lock_state"] == [
        {"state": "unlocked", "reencrypted": 1, "unreadable": 0}
    ]
    # Written while unlocked: under the chat key at once.
    write(db, lock, "TAGGED after")
    assert [blob[0] for blob in stored(db)] == [1, 1]
    on_disk = b"".join(p.read_bytes() for p in db.path.parent.iterdir())
    assert b"TAGGED" not in on_disk


def test_lock_now_overwrites_the_keys_and_locks_until_the_secret_is_pasted_again(
    db: Database,
) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    lock.unlock(secret)
    keys = lock.opener()
    with capture() as lines:
        assert lock.lock() is True
    assert lock.state is LockState.LOCKED
    assert keys.discarded  # overwritten in memory (7.7)
    assert isinstance(lock.sealer(), LockedSealer)
    with pytest.raises(SystemLocked):
        lock.opener()
    assert actions(db) == [
        ("unlock", "values written while locked re-encrypted: 0"),
        ("lock", None),
    ]
    assert lines[0]["fields"] == {"state": "locked"}
    # Locked already: nothing more happens.
    assert lock.lock() is False
    assert len(actions(db)) == 2
    # And again: the same secret unlocks it.
    write(db, lock, "TAGGED meanwhile")
    assert lock.unlock(secret).reencrypted == 1


def test_unlocking_needs_this_systems_secret(db: Database) -> None:
    set_up_key(db)
    lock = Lock(db)
    with pytest.raises(InvalidSecret):
        lock.unlock(Sensitive("not a secret"))
    with pytest.raises(WrongSecret):
        lock.unlock(crypto.generate_unlock_secret())
    assert lock.state is LockState.LOCKED
    assert actions(db) == []


def test_unlocking_while_unlocked_checks_the_secret_and_changes_nothing(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    lock.unlock(secret)
    keys = lock.opener()
    made: list[ChatKeys] = []
    real = crypto.unlock

    def remembering(*args: object) -> ChatKeys:
        made.append(real(*args))
        return made[-1]

    monkeypatch.setattr(lock_module.crypto, "unlock", remembering)
    assert lock.unlock(secret) == Unlocked(0, 0, False, already=True)
    assert lock.opener() is keys and not keys.discarded
    assert [k.discarded for k in made] == [True]  # the second set of keys is overwritten
    with pytest.raises(WrongSecret):
        lock.unlock(crypto.generate_unlock_secret())
    assert len(actions(db)) == 1


# --- Re-encryption at unlock (5.5; OQ-18, OQ-19) ---------------------------------------------


def test_every_value_written_while_locked_is_re_encrypted_in_both_columns(db: Database) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    ids = [write(db, lock, f"TAGGED {n}") for n in range(3)]
    sealer = lock.sealer()
    with db.write() as conn:  # a parent's note on an event, written while locked
        conn.execute(
            "INSERT INTO guardrail_event (id, conversation_id, message_id, direction, handling, "
            "flag_level, layer, policy_stamp, created_at, note) "
            "SELECT 7, conversation_id, id, 'input', 'refer', 'urgent', 'crisis', 'p', 1, ? "
            "FROM message WHERE id = ?",
            (sealer.seal(Sensitive("TAGGED note"), Column.GUARDRAIL_EVENT_NOTE, 7), ids[0]),
        )
    assert lock.unlock(secret) == Unlocked(4, 0, False)
    keys = lock.opener()
    for message_id, blob in zip(ids, stored(db), strict=True):
        assert blob[0] == 1
        assert keys.open(blob, Column.MESSAGE_TEXT, message_id).reveal().startswith("TAGGED")
    with db.read() as conn:
        [(note,)] = conn.execute("SELECT note FROM guardrail_event").fetchall()
    assert note[0] == 1
    assert keys.open(note, Column.GUARDRAIL_EVENT_NOTE, 7).reveal() == "TAGGED note"
    assert actions(db) == [("unlock", "values written while locked re-encrypted: 4")]
    # A second unlock (after a lock) finds nothing to do.
    lock.lock()
    assert lock.unlock(secret).reencrypted == 0


def test_a_value_written_to_another_key_is_left_as_it_is_and_counted(db: Database) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    stranger = LockedSealer(crypto.new_crypto_meta(crypto.generate_unlock_secret()))
    good = write(db, lock, "TAGGED good")
    _, bad = Conversations(db).add_child_message(AOIFE, None, Sensitive("TAGGED bad"), stranger)
    with capture() as lines:
        done = lock.unlock(secret)
    assert done == Unlocked(reencrypted=1, unreadable=1, repaired=False)
    formats = {row_id: blob[0] for row_id, blob in zip([good, bad.id], stored(db), strict=True)}
    assert formats == {good: 1, bad.id: 2}
    assert actions(db) == [("unlock", "values written while locked re-encrypted: 1; unreadable: 1")]
    [warning] = [line for line in lines if line["event"] == "locked_write_unreadable"]
    assert warning["fields"] == {"table": "message", "row": bad.id}
    # The one that opens is readable; the other is not, and the keys say so.
    with pytest.raises(crypto.DamagedValue):
        lock.opener().open(stored(db)[1], Column.MESSAGE_TEXT, bad.id)


def test_an_altered_public_key_is_repaired_from_the_secret_at_unlock(db: Database) -> None:
    secret = set_up_key(db)
    right = crypto.load_crypto_meta(db)
    with db.write() as conn:
        another = crypto.new_crypto_meta(crypto.generate_unlock_secret()).locked_writes_public_key
        conn.execute("UPDATE crypto_meta SET locked_writes_public_key = ?", (another,))
    lock = Lock(db)
    written_to_the_wrong_key = write(db, lock, "TAGGED lost")
    with capture() as lines:
        done = lock.unlock(secret)
    assert done == Unlocked(reencrypted=0, unreadable=1, repaired=True)
    assert crypto.load_crypto_meta(db) == right
    assert actions(db) == [
        (
            "unlock",
            "values written while locked re-encrypted: 0; unreadable: 1; "
            "locked-writes public key repaired",
        )
    ]
    assert "crypto_meta_repaired" in [line["event"] for line in lines]
    # From now on, text written while locked is to the right key.
    lock.lock()
    readable = write(db, lock, "TAGGED found")
    assert lock.unlock(secret) == Unlocked(1, 1, False)
    keys = lock.opener()
    blobs = dict(zip([written_to_the_wrong_key, readable], stored(db), strict=True))
    assert keys.open(blobs[readable], Column.MESSAGE_TEXT, readable).reveal() == "TAGGED found"
    assert blobs[written_to_the_wrong_key][0] == 2


def test_a_damaged_check_value_cannot_be_unlocked_or_repaired(db: Database) -> None:
    secret = set_up_key(db)
    with db.write() as conn:
        conn.execute(
            "UPDATE crypto_meta SET check_value = ?",
            (b"\x01" + bytes(12 + 16 + len(crypto.CHECK_TEXT)),),
        )
    lock = Lock(db)
    with pytest.raises(WrongSecret):  # the known text does not come out: as a wrong secret
        lock.unlock(secret)
    assert lock.state is LockState.LOCKED


def test_nothing_secret_reaches_the_log_or_the_database(db: Database) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    write(db, lock, "TAGGED text")
    with capture() as lines:
        lock.unlock(secret)
        lock.lock()
        with pytest.raises(WrongSecret):
            lock.unlock(crypto.generate_unlock_secret())
    everything = repr(lines)
    assert secret.reveal() not in everything and "TAGGED" not in everything
    conn = sqlite3.connect(db.path)
    try:
        dump = "\n".join(conn.iterdump())
    finally:
        conn.close()
    assert secret.reveal() not in dump and secret.reveal().replace("-", "") not in dump


# --- What goes wrong in the middle (lock.py, choice 3) -------------------------------------------


def test_a_re_encryption_that_fails_leaves_the_system_locked_for_the_next_try(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    message_id = write(db, lock, "TAGGED text")

    def failing(conn: sqlite3.Connection, keys: ChatKeys) -> tuple[int, int]:
        lock_module.reencrypt_locked_writes.__wrapped__(conn, keys)  # type: ignore[attr-defined]
        raise sqlite3.OperationalError("disk I/O error")

    real = lock_module.reencrypt_locked_writes
    failing.__wrapped__ = real  # type: ignore[attr-defined]
    monkeypatch.setattr(lock_module, "reencrypt_locked_writes", failing)
    with pytest.raises(sqlite3.OperationalError):
        lock.unlock(secret)
    assert lock.state is LockState.LOCKED
    with pytest.raises(SystemLocked):
        lock.opener()
    assert [blob[0] for blob in stored(db)] == [2]  # nothing was rewritten
    assert actions(db) == []
    monkeypatch.undo()
    assert lock.unlock(secret) == Unlocked(1, 0, False)
    assert (
        lock.opener().open(stored(db)[0], Column.MESSAGE_TEXT, message_id).reveal() == "TAGGED text"
    )


def test_lock_now_waits_for_an_unlock_in_progress(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    secret = set_up_key(db)
    lock = Lock(db)
    write(db, lock, "TAGGED text")
    real = lock_module.reencrypt_locked_writes

    def slowly(conn: sqlite3.Connection, keys: ChatKeys) -> tuple[int, int]:
        time.sleep(0.3)
        return real(conn, keys)

    monkeypatch.setattr(lock_module, "reencrypt_locked_writes", slowly)
    unlocking = threading.Thread(target=lock.unlock, args=(secret,))
    unlocking.start()
    time.sleep(0.1)
    assert lock.lock() is True  # waited for the unlock, then locked
    unlocking.join()
    assert lock.state is LockState.LOCKED
    assert [blob[0] for blob in stored(db)] == [1]  # the unlock finished its work
    assert actions(db) == [
        ("unlock", "values written while locked re-encrypted: 1"),
        ("lock", None),
    ]


def test_the_unlock_rewrites_in_an_erasing_write(db: Database) -> None:
    secret = set_up_key(db)
    lock = Lock(db)
    write(db, lock, "TAGGED text")
    [before] = stored(db)
    lock.unlock(secret)
    on_disk = b"".join(p.read_bytes() for p in db.path.parent.iterdir())
    assert before[1:] not in on_disk  # the value written while locked is gone from the files
