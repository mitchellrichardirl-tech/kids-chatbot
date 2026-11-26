"""Turning "unlock at start" on or off (ARCHITECTURE.md 4.5, 5.5).

BACKLOG.md M1-07 (for the try-out's set-up command; the settings page of M1-16 calls
the same two functions). Each is one erasing write (5.5: "rewrites every encrypted field
and crypto_meta in one transaction and raises the chat-key generation number"):

* ``turn_on`` — with a new unlock secret (kidschat.archive.crypto.generate_unlock_secret,
  shown once to the parent): writes the new ``crypto_meta`` row, and encrypts every
  stored text under the chat key (format 0 to format 1).
* ``turn_off`` — with the current secret, which proves the parent and gives the chat
  key: decrypts every stored text (formats 1 and 2 to format 0) and leaves ``crypto_meta``
  with no key material, its generation raised.

Both set the ``unlock_at_start`` setting to match, which records the change in the
parent-action log (kidschat.archive.settings). The app must not be running on the
database meanwhile: its lock state was read at start (kidschat.archive.lock).
"""

from __future__ import annotations

import sqlite3

from kidschat import clock
from kidschat.archive import action_log, crypto
from kidschat.archive.action_log import ParentAction
from kidschat.archive.conversations import Opener
from kidschat.archive.crypto import Column, CryptoMeta, FieldFormat, PlainSealer, Sealer
from kidschat.archive.db import Database
from kidschat.archive.schema import SettingKey
from kidschat.logs import Label, Sensitive, log

__all__ = ["turn_off", "turn_on"]

# The two encrypted columns (5.5): table, id column, text column, and the column label.
COLUMNS = (
    ("message", "id", "text", Column.MESSAGE_TEXT),
    ("guardrail_event", "id", "note", Column.GUARDRAIL_EVENT_NOTE),
)


def turn_on(db: Database, secret: Sensitive[str]) -> int:
    """Encrypt every stored text under the key of this new secret. Returns how many
    values were rewritten. Raises ``crypto.WrongMode`` if a chat key is set up already."""
    meta = crypto.load_crypto_meta(db)
    if meta is not None and meta.has_chat_key:
        raise crypto.WrongMode('"unlock at start" is on already')
    generation = (0 if meta is None else meta.chat_key_generation) + 1
    new_meta = crypto.new_crypto_meta(secret, generation=generation)
    keys = crypto.unlock(new_meta, secret)
    try:
        with db.write(erasing=True) as conn:
            crypto.write_crypto_meta(conn, new_meta)
            count = _rewrite(conn, (FieldFormat.PLAIN,), PlainSealer(), keys)
            _set(conn, "on", generation, count)
    finally:
        keys.discard()
    log.event("unlock_at_start", state=Label("on"), rewritten=count)
    return count


def turn_off(db: Database, secret: Sensitive[str]) -> int:
    """Decrypt every stored text with the key of the current secret, and drop the key
    material. Returns how many values were rewritten. Raises as ``crypto.unlock`` does,
    ``crypto.WrongMode`` if there is no chat key, and ``crypto.DamagedValue`` for a
    stored text that does not open (one written while locked to a key that was not this
    secret's, OQ-19): then nothing is changed, since it is all one write."""
    meta = crypto.load_crypto_meta(db)
    if meta is None or not meta.has_chat_key:
        raise crypto.WrongMode('"unlock at start" is off already')
    keys = crypto.unlock(meta, secret)
    generation = meta.chat_key_generation + 1
    try:
        with db.write(erasing=True) as conn:
            count = _rewrite(conn, (FieldFormat.CHAT_KEY, FieldFormat.LOCKED), keys, PlainSealer())
            crypto.write_crypto_meta(conn, CryptoMeta(chat_key_generation=generation))
            _set(conn, "off", generation, count)
    finally:
        keys.discard()
    log.event("unlock_at_start", state=Label("off"), rewritten=count)
    return count


def _rewrite(
    conn: sqlite3.Connection, formats: tuple[FieldFormat, ...], opener: Opener, sealer: Sealer
) -> int:
    """Read every value of these formats with ``opener`` and store it again with ``sealer``."""
    count = 0
    for table, id_column, text_column, column in COLUMNS:
        rows = conn.execute(
            f"SELECT {id_column}, {text_column} FROM {table} WHERE {text_column} IS NOT NULL"  # noqa: S608
        ).fetchall()
        for row_id, blob in rows:
            if crypto.format_of(blob) not in formats:
                continue
            conn.execute(
                f"UPDATE {table} SET {text_column} = ? WHERE {id_column} = ?",  # noqa: S608
                (sealer.seal(opener.open(blob, column, row_id), column, row_id), row_id),
            )
            count += 1
    return count


def _set(conn: sqlite3.Connection, value: str, generation: int, count: int) -> None:
    """The setting, and the change in the parent-action log, in the same write."""
    conn.execute(
        "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (SettingKey.UNLOCK_AT_START.value, value, clock.now_ms()),
    )
    action_log.record(
        conn,
        ParentAction.SETTING_CHANGE,
        target=f"setting {SettingKey.UNLOCK_AT_START.value}",
        detail=f"{value}; chat-key generation {generation}; {count} stored texts rewritten",
    )
