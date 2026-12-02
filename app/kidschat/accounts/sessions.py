"""Sessions: one row for each signed-in browser (ARCHITECTURE.md 7.5, 5.3).

This is part 1 of BACKLOG.md M1-06: the rules, kept in the database. There is no web
code here. Cookies and the sign-in and sign-out requests are part 2; the CSRF token and
the parent's list of sessions are part 3.

The rules (7.5):

* The browser holds a random 256-bit identifier. The database holds only its SHA-256
  hash (``session.id_hash``), so the database cannot be used to take over a session.
* A session is valid only on the side it was started on.
* A chat session lasts 30 days at most. After 30 minutes without activity it is not
  ended: it is returned as ``NEEDS_CREDENTIAL``, and the page asks for the PIN or
  password again. Once that has been checked, ``renew()`` puts the session back in use.
* A parent session ends after 30 minutes without activity, and after 8 hours at most.
* ``find(..., activity=False)`` is for the page's polling for an answer, which does not
  count as activity. The caller must say which it is: there is no default.
* ``renew()`` gives the session a new identifier (7.5: a new one at every sign-in and
  re-authentication); the old one stops working. The 30 days or 8 hours still run from
  the first sign-in. It takes the account whose PIN or password was checked, and does
  nothing if the session is another account's.

For the code that will use this (M1-06b): a session in state ``NEEDS_CREDENTIAL`` is
signed in to nothing. Check ``session.active``, not only that a session was found.
The methods read and write the database, so a request handler calls them on a worker
thread (``asyncio.to_thread``), as ``AccountService`` does for its own work.

Choices where the specification is silent:

1. A session that is found to be over (too old, idle on the parent side, or its account
   disabled) is marked ended there and then, with the time it was noticed.
2. A session is not valid while its account is disabled, even if the row was not ended.
3. ``start()`` refuses an account that does not exist, is disabled, or belongs to the
   other side (a chat account on the parent side, the parent account on the family
   side), although the sign-in check has refused these already (P3).
4. Identifiers are wrapped in ``Sensitive`` and never logged; nor is the hash.
5. If the clock has been set back by more than a minute since a session's last activity,
   the session counts as idle: a parent session ends and a chat session asks for the PIN
   or password. Otherwise setting the clock back would stretch the 30 minutes. (The
   limits rely on the host PC's clock; a step smaller than the idle time goes unseen.)
6. A session that is over but is never asked for again keeps an empty ``ended_at``
   until something looks: ``end_overdue()`` marks every such session ended. The list
   for the parent and the ending of an account's sessions both do that first, so what
   they show and count is what the rules above say; the clean-up job (M4-02) will too.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from dataclasses import dataclass, replace
from enum import StrEnum

from kidschat import clock
from kidschat.archive.db import Database
from kidschat.archive.schema import AccountKind, AccountStatus
from kidschat.clock import DAY, HOUR, MINUTE
from kidschat.logs import Sensitive, log
from kidschat.sides import Side

CHAT_IDLE_MS = 30 * MINUTE
CHAT_MAX_MS = 30 * DAY
PARENT_IDLE_MS = 30 * MINUTE
PARENT_MAX_MS = 8 * HOUR

IDENTIFIER_BYTES = 32
"""256 random bits (7.5), written as 43 letters, digits, "-" and "_"."""

MAX_DEVICE_LABEL = 60

CLOCK_SLACK_MS = MINUTE
"""How far the clock may appear to have gone back before choice 5 applies."""

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{43}")
_KIND_FOR_SIDE = {Side.FAMILY: AccountKind.CHAT, Side.PARENT: AccountKind.PARENT}


class SessionState(StrEnum):
    ACTIVE = "active"
    NEEDS_CREDENTIAL = "needs_credential"
    """A chat session idle for 30 minutes: the PIN or password is asked for again."""


class EndReason(StrEnum):
    """Why a session ended; for the technical log."""

    SIGNED_OUT = "signed_out"
    TOO_OLD = "too_old"
    IDLE = "idle"
    ACCOUNT_DISABLED = "account_disabled"


class SessionRefused(Exception):
    """No session may be started for this account on this side."""


@dataclass(frozen=True)
class Session:
    """A session that is not over. ``id_hash`` is not a secret; the identifier is."""

    id_hash: str
    account_id: int
    side: Side
    device_label: str
    created_at: int
    last_activity_at: int
    expires_at: int
    state: SessionState

    @property
    def active(self) -> bool:
        """Whether the person is signed in. False while the PIN or password is awaited."""
        return self.state == SessionState.ACTIVE


class Sessions:
    """The sessions in one database. Safe on any thread; see the note on worker threads."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def start(
        self, account_id: int, side: Side | str, device_label: str
    ) -> tuple[Sensitive[str], Session]:
        """Start a session after a sign-in that was accepted; return its new identifier.

        The identifier goes to the browser and is not kept here. Raises
        ``SessionRefused`` (choice 3) or, for a label that is empty or too long,
        ``ValueError``.
        """
        side = Side(side)
        if type(account_id) is not int:
            raise TypeError("an account identifier is a whole number")
        label = device_label.strip()
        if not 1 <= len(label) <= MAX_DEVICE_LABEL:
            raise ValueError(f"a device label is 1 to {MAX_DEVICE_LABEL} characters")
        identifier = _new_identifier()
        now = clock.now_ms()
        session = Session(
            id_hash=_hash(identifier),
            account_id=account_id,
            side=side,
            device_label=label,
            created_at=now,
            last_activity_at=now,
            expires_at=now + (CHAT_MAX_MS if side == Side.FAMILY else PARENT_MAX_MS),
            state=SessionState.ACTIVE,
        )
        with self._db.write() as conn:
            inserted = conn.execute(
                "INSERT INTO session (id_hash, account_id, side, device_label, created_at, "
                "last_activity_at, expires_at) "
                "SELECT ?, id, ?, ?, ?, ?, ? FROM account WHERE id = ? AND kind = ? AND status = ?",
                (
                    session.id_hash,
                    side.value,
                    label,
                    now,
                    now,
                    session.expires_at,
                    account_id,
                    _KIND_FOR_SIDE[side].value,
                    AccountStatus.ACTIVE.value,
                ),
            ).rowcount
        if not inserted:
            raise SessionRefused("no session for this account on this side")
        log.event("session_started", account=account_id, side=side)
        return identifier, session

    def find(
        self, identifier: Sensitive[str], side: Side | str, *, activity: bool
    ) -> Session | None:
        """Return the session this identifier belongs to on this side, or None.

        None means: sign in. A session that is not ``active`` means: ask for the PIN or
        password again, then call ``renew()``. With ``activity=True`` an active session's
        idle time starts again; pass False for polling.
        """
        side = Side(side)
        id_hash = _hash_if_well_formed(identifier)
        if id_hash is None:
            return None
        now = clock.now_ms()
        found = self._read(id_hash, side, now)
        if found is None:
            return None
        session, over = found
        if over is not None:
            self._end(id_hash, side, over)
            return None
        if session.active and activity:
            with self._db.write() as conn:
                touched = conn.execute(
                    "UPDATE session SET last_activity_at = ? "
                    "WHERE id_hash = ? AND side = ? AND ended_at IS NULL",
                    (now, id_hash, side.value),
                ).rowcount
            if not touched:  # ended by someone else a moment ago
                return None
            return replace(session, last_activity_at=now)
        return session

    def renew(
        self, identifier: Sensitive[str], side: Side | str, account_id: int
    ) -> tuple[Sensitive[str], Session] | None:
        """Give a session a new identifier, after its PIN or password was checked again.

        ``account_id`` is the account whose PIN or password was checked. The session is
        active again from now; the old identifier stops working. Returns None if the
        session is over, unknown or another account's: then the person signs in afresh.

        The old hash is replaced, so this is an erasing write (kidschat.archive.db).
        """
        side = Side(side)
        old_hash = _hash_if_well_formed(identifier)
        if old_hash is None:
            return None
        new_identifier = _new_identifier()
        new_hash = _hash(new_identifier)
        now = clock.now_ms()
        with self._db.write(erasing=True) as conn:
            found = _look_up(conn, old_hash, side, now)
            if found is None or found[0].account_id != account_id:
                return None
            session, over = found
            if over is None:
                conn.execute(
                    "UPDATE session SET id_hash = ?, last_activity_at = ? WHERE id_hash = ?",
                    (new_hash, now, old_hash),
                )
        if over is not None:
            self._end(old_hash, side, over)
            return None
        log.event("session_renewed", account=session.account_id, side=side)
        renewed = replace(
            session, id_hash=new_hash, last_activity_at=now, state=SessionState.ACTIVE
        )
        return new_identifier, renewed

    def list_for_account(self, account_id: int) -> list[Session]:
        """The sessions of an account that are not over, for the parent's list (7.5).

        The one used most recently comes first. A chat session waiting for its PIN or
        password is in the list, with ``active`` False. Sessions found to be over are
        marked ended first (choice 6).
        """
        now = clock.now_ms()
        with self._db.write() as conn:
            swept = mark_overdue_ended(conn, now, account_id)
            rows = conn.execute(
                "SELECT id_hash, side FROM session WHERE account_id = ? AND ended_at IS NULL "
                "ORDER BY last_activity_at DESC, created_at DESC",
                (account_id,),
            ).fetchall()
            found = [_look_up(conn, id_hash, Side(side), now) for id_hash, side in rows]
        _log_swept(swept)
        return [session for session, _over in filter(None, found)]

    def last_used(self, account_id: int) -> int | None:
        """When the account was last used, from its sessions, ended ones included; None
        if it has none. Ended sessions are removed 30 days after they end (5.6, M4-02),
        so this looks back about 30 days, not further (M1-16a: no "last sign-in" is
        stored)."""
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT max(last_activity_at) FROM session WHERE account_id = ?", (account_id,)
            ).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def end_overdue(self) -> int:
        """Mark ended every session that is over by the rules here. Returns how many."""
        with self._db.write() as conn:
            swept = mark_overdue_ended(conn, clock.now_ms())
        _log_swept(swept)
        return swept

    def end(self, identifier: Sensitive[str], side: Side | str) -> bool:
        """End a session: "Sign out" and "Switch person" (7.5). False if there was none."""
        side = Side(side)
        id_hash = _hash_if_well_formed(identifier)
        return id_hash is not None and self._end(id_hash, side, EndReason.SIGNED_OUT)

    def _read(self, id_hash: str, side: Side, now: int) -> tuple[Session, EndReason | None] | None:
        with self._db.read() as conn:
            return _look_up(conn, id_hash, side, now)

    def _end(self, id_hash: str, side: Side, reason: EndReason) -> bool:
        """Mark a session ended, unless it has been already. One statement, so no race."""
        with self._db.write() as conn:
            ended = conn.execute(
                "UPDATE session SET ended_at = ? "
                "WHERE id_hash = ? AND side = ? AND ended_at IS NULL RETURNING account_id",
                (clock.now_ms(), id_hash, side.value),
            ).fetchone()
        if ended is None:
            return False
        log.event("session_ended", account=ended[0], side=side, reason=reason)
        return True


def _look_up(
    conn: sqlite3.Connection, id_hash: str, side: Side, now: int
) -> tuple[Session, EndReason | None] | None:
    """Find a session that has not been ended, and say whether it is over all the same."""
    row = conn.execute(
        "SELECT session.account_id, session.device_label, session.created_at, "
        "session.last_activity_at, session.expires_at, account.status "
        "FROM session JOIN account ON account.id = session.account_id "
        "WHERE session.id_hash = ? AND session.side = ? AND session.ended_at IS NULL",
        (id_hash, side.value),
    ).fetchone()
    if row is None:
        return None
    account_id, device_label, created_at, last_activity_at, expires_at, status = row
    idle = now - last_activity_at
    clock_set_back = idle < -CLOCK_SLACK_MS  # choice 5
    over: EndReason | None = None
    if status != AccountStatus.ACTIVE:
        over = EndReason.ACCOUNT_DISABLED
    elif now >= expires_at:
        over = EndReason.TOO_OLD
    elif side == Side.PARENT and (idle >= PARENT_IDLE_MS or clock_set_back):
        over = EndReason.IDLE
    needs_credential = side == Side.FAMILY and (idle >= CHAT_IDLE_MS or clock_set_back)
    session = Session(
        id_hash=id_hash,
        account_id=account_id,
        side=side,
        device_label=device_label,
        created_at=created_at,
        last_activity_at=last_activity_at,
        expires_at=expires_at,
        state=SessionState.NEEDS_CREDENTIAL if needs_credential else SessionState.ACTIVE,
    )
    return session, over


def mark_overdue_ended(
    conn: sqlite3.Connection,
    now: int,
    account_id: int | None = None,
    *,
    by_time_only: bool = False,
) -> int:
    """Mark ended the sessions that are over but were never asked for again (choice 6).

    For one account, or for all. Inside the caller's write transaction. The conditions
    are those of ``_look_up``, written as one statement; a test holds the two together.
    ``by_time_only`` leaves the sessions of a disabled account to the caller: the account
    service ends and counts those itself when it disables an account.
    """
    return conn.execute(
        "UPDATE session SET ended_at = :now WHERE ended_at IS NULL "
        "AND (:account IS NULL OR account_id = :account) "
        "AND (expires_at <= :now "
        "     OR (side = 'parent' AND (:now - last_activity_at >= :parent_idle "
        "                              OR :now - last_activity_at < -:slack)) "
        "     OR (NOT :by_time_only "
        "         AND account_id IN (SELECT id FROM account WHERE status <> 'active')))",
        {
            "now": now,
            "account": account_id,
            "by_time_only": by_time_only,
            "parent_idle": PARENT_IDLE_MS,
            "slack": CLOCK_SLACK_MS,
        },
    ).rowcount


def _log_swept(count: int) -> None:
    if count:
        log.event("sessions_swept", count=count)


def _new_identifier() -> Sensitive[str]:
    return Sensitive(secrets.token_urlsafe(IDENTIFIER_BYTES))


def _hash(identifier: Sensitive[str]) -> str:
    return hashlib.sha256(identifier.reveal().encode("ascii")).hexdigest()


def _hash_if_well_formed(identifier: Sensitive[str]) -> str | None:
    """The hash of an identifier as it came from a browser; None if it cannot be one."""
    if not isinstance(identifier, Sensitive):
        raise TypeError("a session identifier is passed wrapped in Sensitive")
    value = identifier.reveal()
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        return None
    return _hash(identifier)
