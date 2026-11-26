"""The lock state: locked at start, unlocked by the parent, "Lock now" (ARCHITECTURE.md
4.5, 5.5, 7.7; the "system locked" row of 4.8).

BACKLOG.md M1-07. The ``Lock`` is one object, made at start and shared by the message
flow (which asks it how to store and read text: kidschat.chat.flow, ``TextKeys``) and
the parent pages (which unlock and lock it: kidschat.pages.parent). It is in one of
three states:

* **plain** — "unlock at start" is off (4.5): ``crypto_meta`` holds no chat key. Text is
  stored as it is (format 0). Nothing to unlock, nothing to lock.
* **locked** — a chat key is set up, and the app does not hold it: at every start, and
  after "Lock now". The app can sign people in and store text written while locked to
  the locked-writes public key (format 2, 5.5), but cannot read any chat text. Children
  see "resting" (4.8).
* **unlocked** — the parent has pasted the chat unlock secret (4.5): the chat key and the
  locked-writes private key are in memory (``ChatKeys``) and nowhere else.

**Unlock.** The secret is checked against ``crypto_meta``'s check value
(kidschat.archive.crypto). Then, in one erasing write, every value written while locked
(format 2) in ``message.text`` and ``guardrail_event.note`` is re-encrypted under the chat
key (5.5), and the unlock goes in the parent-action log with how many values that was
(5.3; BACKLOG.md OQ-18). A value written while locked that does not open — written to a
public key that was not this secret's (OQ-19) — is left as it is, counted, and named in
the technical log by its row; it does not stop the unlock. If the stored public key is
not the one this secret gives (the row was altered), the key is worked out again from
the secret and saved (``repaired_crypto_meta``), and the parent is told (OQ-19).

**Lock now.** The keys are overwritten in memory (7.7) and the state goes back to locked;
the parent-action log gets the entry. An answer the model is still writing is stored
when it comes as text written while locked (format 2), and is re-encrypted at the next
unlock: nothing is lost and nothing waits in memory (5.5).

Choices where the specification is silent:

1. The state is taken from ``crypto_meta`` alone: a chat key there means "unlock at
   start" is on. The ``unlock_at_start`` row of the ``setting`` table is not read: the
   two could disagree, and the key material is what decides whether anything can be
   read. (The settings page, M1-16, turns the option on or off by making or removing
   the key material, in one transaction with the rewrite of every stored text, 5.5.)
2. Unlocking while unlocked checks the secret and changes nothing: a second parent tab,
   or the page sent twice, does no harm and the right secret is still required.
3. The state changes to unlocked before the re-encryption starts, so that a message
   stored at that moment is written under the chat key rather than to the public key.
   One that was written to the public key in the same instant stays format 2 until the
   next unlock; the unlocked system reads both formats, so it is readable meanwhile.
   If the re-encryption fails (the database, say), nothing was rewritten, the keys are
   discarded and the state goes back to locked: the next unlock does it all again.
   "Lock now" waits for an unlock in progress to finish.
4. A wrong or malformed secret is a warning in the technical log and nothing else: the
   secret has 256 random bits, and the parent pages are reachable only at the host PC
   (7.2), so no lockout is needed.
5. A store that began with the keys and found them discarded ("Lock now" in the same
   instant) is done again with the locked-writes public key (kidschat.chat.flow).
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from enum import StrEnum

from kidschat.archive import action_log, crypto
from kidschat.archive.action_log import ParentAction
from kidschat.archive.conversations import Opener
from kidschat.archive.crypto import (
    BadCryptoMeta,
    ChatKeys,
    Column,
    CryptoMeta,
    DamagedValue,
    LockedSealer,
    PlainSealer,
    Sealer,
    WrongMode,
)
from kidschat.archive.db import Database
from kidschat.logs import Ident, Sensitive, log

__all__ = ["Lock", "LockState", "SystemLocked", "Unlocked", "reencrypt_locked_writes"]


class LockState(StrEnum):
    PLAIN = "plain"  # "unlock at start" off: no chat key
    LOCKED = "locked"
    UNLOCKED = "unlocked"


class SystemLocked(Exception):
    """Chat text was asked for while the system is locked."""


@dataclass(frozen=True)
class Unlocked:
    """What an unlock did, for the page and the log."""

    reencrypted: int  # values written while locked, now under the chat key
    unreadable: int  # values written while locked that did not open (OQ-19)
    repaired: bool  # the stored public key was worked out again from the secret (OQ-19)
    already: bool = False  # the system was unlocked already (choice 2)


# The two encrypted columns (5.5): table, id column, text column, and the column label.
_COLUMNS = (
    ("message", "id", "text", Column.MESSAGE_TEXT),
    ("guardrail_event", "id", "note", Column.GUARDRAIL_EVENT_NOTE),
)


class Lock:
    """The lock state of the running app. Made once, at start, from the database."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._meta: CryptoMeta | None = crypto.load_crypto_meta(db)
        self._keys: ChatKeys | None = None
        self._change = threading.Lock()
        has_key = self._meta is not None and self._meta.has_chat_key
        self.state = LockState.LOCKED if has_key else LockState.PLAIN
        log.event("lock_state", state=self.state)

    # --- As the message flow sees it (kidschat.chat.flow, TextKeys) ------------------

    @property
    def locked(self) -> bool:
        return self.state == LockState.LOCKED

    def sealer(self) -> Sealer:
        """How text is stored now: as it is, to the public key, or under the chat key."""
        keys = self._keys
        if keys is not None:
            return keys
        if self._meta is not None and self._meta.has_chat_key:
            return LockedSealer(self._meta)
        return PlainSealer()

    def opener(self) -> Opener:
        """How stored text is read now. Raises SystemLocked while locked: the flow asks
        ``locked`` first and reads no text then."""
        keys = self._keys
        if keys is not None:
            return keys
        if self._meta is not None and self._meta.has_chat_key:
            raise SystemLocked("the system is locked: chat text cannot be read")
        return PlainSealer()

    # --- As the parent pages see it ----------------------------------------------------

    def unlock(self, secret: Sensitive[str]) -> Unlocked:
        """Check the secret, hold the keys, re-encrypt what was written while locked.

        Raises ``crypto.InvalidSecret`` (not an unlock secret at all), ``crypto.WrongSecret``
        (not this system's), ``crypto.WrongMode`` ("unlock at start" is off) or
        ``crypto.BadCryptoMeta`` (the stored row is damaged beyond repair). Blocking: call
        it off the request loop.
        """
        meta = self._meta
        if meta is None or not meta.has_chat_key:
            raise WrongMode('"unlock at start" is off: there is nothing to unlock')
        repaired = False
        try:
            keys = crypto.unlock(meta, secret)
        except BadCryptoMeta:
            meta = crypto.repaired_crypto_meta(meta, secret)  # raises if it cannot
            keys = crypto.unlock(meta, secret)
            repaired = True
        with self._change:  # held throughout: "Lock now" waits for the unlock to finish
            if self._keys is not None:  # choice 2
                keys.discard()
                return Unlocked(0, 0, False, already=True)
            if repaired:
                crypto.save_crypto_meta(self._db, meta)
                self._meta = meta
                log.warning("crypto_meta_repaired")
            self._keys = keys
            self.state = LockState.UNLOCKED  # choice 3
            try:
                with self._db.write(erasing=True) as conn:
                    done, unreadable = reencrypt_locked_writes(conn, keys)
                    detail = f"values written while locked re-encrypted: {done}"
                    if unreadable:
                        detail += f"; unreadable: {unreadable}"
                    if repaired:
                        detail += "; locked-writes public key repaired"
                    action_log.record(conn, ParentAction.UNLOCK, detail=detail)
            except Exception:
                # Nothing was rewritten (the write rolled back); back to locked, so that
                # the next unlock does the whole of it again.
                self._keys = None
                self.state = LockState.LOCKED
                keys.discard()
                raise
        log.event("lock_state", state=self.state, reencrypted=done, unreadable=unreadable)
        return Unlocked(done, unreadable, repaired)

    def lock(self) -> bool:
        """Overwrite the keys and go back to locked (7.7, "Lock now"). False if there was
        nothing to lock (plain, or locked already)."""
        with self._change:
            keys = self._keys
            if keys is None:
                return False
            self._keys = None
            self.state = LockState.LOCKED
            keys.discard()
        with self._db.write() as conn:
            action_log.record(conn, ParentAction.LOCK)
        log.event("lock_state", state=self.state)
        return True


def reencrypt_locked_writes(conn: sqlite3.Connection, keys: ChatKeys) -> tuple[int, int]:
    """Rewrite every value written while locked (format 2) under the chat key, inside the
    caller's erasing write. Returns how many were rewritten and how many did not open."""
    done = unreadable = 0
    for table, id_column, text_column, column in _COLUMNS:
        rows = conn.execute(
            f"SELECT {id_column}, {text_column} FROM {table} "  # noqa: S608 - fixed names
            f"WHERE {text_column} IS NOT NULL AND substr({text_column}, 1, 1) = X'02'"
        ).fetchall()
        for row_id, blob in rows:
            if not crypto.needs_reencryption(blob):
                continue
            try:
                rewritten = keys.reencrypt(blob, column, row_id)
            except DamagedValue:
                unreadable += 1
                log.warning("locked_write_unreadable", table=Ident(table), row=Ident(str(row_id)))
                continue
            conn.execute(
                f"UPDATE {table} SET {text_column} = ? WHERE {id_column} = ?",  # noqa: S608
                (rewritten, row_id),
            )
            done += 1
    return done, unreadable
