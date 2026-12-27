"""Accounts and sign-in checks: what the sign-in pages and the parent's account pages call.

ARCHITECTURE.md 4.4 ("Accounts and sessions"), 7.4 (accounts and sign-in), 5.3 (the
account, signin_failure, security_notice and parent_action_log tables), 7.5 (the parent
ending an account's sessions; the parent password again before deleting or exporting)
and 6.2 (bands). There are no pages yet (BACKLOG.md M1-12 and M1-13); this is the layer
they will call, one ``AccountService`` for the whole app.

What it does:

* Creates the parent account (password only; there is one) and chat accounts (a PIN or
  a password, a band, a first name, a colour and a picture).
* Lets the parent disable and enable a chat account, change its band, lift its sign-in
  lock, end its sessions, and reset its PIN or password to a temporary one that must be
  changed at the next sign-in (7.4).
* Checks sign-ins (``sign_in``): a chat account on the family side only and the parent
  account on the parent side only (4.3 C2, 4.4), with the escalating lockout, the parent
  delay and the global slow-down of 7.4 (the rules are in lockout.py).
* Lets the holder of an account change its PIN or password after entering the current
  one (7.4), and the parent change the parent password or enter it again to confirm a
  deletion or an export (7.5).
* Sets a new parent password for the reset command at the host PC (7.4, section 8).

How it keeps the rules of the database layer (db.py, 5.1): each change is one write
transaction, with its parent-action log entry in the same transaction when the parent
did it. No transaction is open while a hash is computed: the hash is made first, and
the write checks that the account has not changed meanwhile. A write that replaces a
stored hash is an erasing write. Database calls run in a worker thread, hashing in the
hasher's own pool, so the event loop is never held up.

Secrets arrive as ``Sensitive[str]`` and are revealed only by the rules (credentials.py)
and the hasher. Nothing secret, and no hash, is logged or returned; log events carry
identifiers and fixed words only.

Choices made here where the specification is silent (each is also said where it applies):

1. Attempts on a locked chat account are refused without checking the PIN or password,
   and are not counted as failures, nor recorded in signin_failure.
2. An attempt on an unknown account, a disabled account or an account of the other side
   is refused at once, without a hash: the accounts' names and identifiers are shown on
   the sign-in page, so there is nothing to hide, and a hash costs 64 MiB. It counts
   towards the global slow-down but writes no signin_failure row (an unknown account
   has no row to point to; the others are not the guessing the lockout is for).
3. Attempts on one account are checked one at a time, so that many sent at once cannot
   all be checked before the lock takes effect. A parent attempt that must be delayed
   waits its 30 seconds before its turn, so that waits overlap; at most
   lockout.PARENT_MAX_WAITING wait at once, and a further one is turned away at once as
   BUSY (not checked, not counted, not in the parent-action log).
4. Entering the current PIN or password to change it, or the parent password to confirm
   a deletion or an export, is an attempt like a sign-in: it is refused while the
   account is locked, and a wrong one counts towards the lockout (or the parent delay).
   Otherwise a signed-in session left open on a shared device would allow unlimited
   guessing.
5. The parent-action log records the parent's own sign-ins and failed sign-ins (5.3,
   7.12 "every action taken through the parent account"), not those of chat accounts.
   A wrong parent password when changing it or confirming is a failed sign-in with a
   detail saying so; a right one writes no "sign-in" entry.
6. A first name is trimmed, put in Unicode NFC, and must be 1 to 30 characters with no
   control characters or line breaks; it must differ from every other account's name
   (including the parent account's), ignoring case.
7. Ending an account's sessions sets session.ended_at (5.3: "Set by sign-out, 'Switch
   person', the parent, or expiry"); the rows are kept. A change of PIN or password
   ends the account's other sessions (7.7: the remedy for an exposed password is to
   change it); the session it was made from is kept if its identifier hash is given.
8. account.updated_at is changed by changes to the account (name, band, status,
   credential), not by sign-in bookkeeping (failure counts, locks, re-hashing).
"""

from __future__ import annotations

import asyncio
import sqlite3
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from kidschat import clock
from kidschat.accounts import credentials, lockout
from kidschat.accounts.credentials import CheckResult, Rule
from kidschat.accounts.hashing import CredentialHasher, UnreadableHash
from kidschat.accounts.lockout import GlobalSlowDown, NoticeKind, Sleep
from kidschat.accounts.sessions import mark_overdue_ended
from kidschat.archive import action_log
from kidschat.archive.action_log import ParentAction
from kidschat.archive.db import Database
from kidschat.archive.schema import AccountKind, AccountStatus, Band, CredentialKind
from kidschat.logs import Sensitive, log
from kidschat.sides import Side

NAME_MAX_LENGTH = 30
DEFAULT_PARENT_NAME = "Parent"

# The largest identifier SQLite can hold. An identifier outside 1..this is no account.
_LARGEST_ID = 2**63 - 1

# Characters a first name may not contain: control characters, broken surrogates, and
# line and paragraph separators (Unicode categories).
_NOT_IN_A_NAME = frozenset({"Cc", "Cs", "Zl", "Zp"})

_ACCOUNT_COLUMNS = (
    "id, kind, display_name, colour, picture, band, credential_kind, must_change, status, "
    "failed_count, locked_until, created_at, updated_at, credential_hash"
)


# --- Results and errors ---------------------------------------------------------------


class SignInOutcome(StrEnum):
    """What a sign-in attempt (or the check of a current PIN or password) came to."""

    OK = "ok"
    MUST_CHANGE = "must_change"  # right, but a new PIN or password must be chosen first
    WRONG = "wrong"
    LOCKED = "locked"  # refused unchecked, or this failure started a lock
    DISABLED = "disabled"
    WRONG_SIDE = "wrong_side"  # a chat account on the parent side, or the reverse
    UNKNOWN_ACCOUNT = "unknown_account"
    BUSY = "busy"  # too many delayed parent attempts waiting already: try again shortly


@dataclass(frozen=True)
class SignInResult:
    """The outcome of an attempt. ``locked_until`` is set when the outcome is LOCKED."""

    outcome: SignInOutcome
    account_id: int
    locked_until: int | None = None

    @property
    def accepted(self) -> bool:
        """True when the PIN or password was right (OK or MUST_CHANGE)."""
        return self.outcome in (SignInOutcome.OK, SignInOutcome.MUST_CHANGE)


class ConfirmPurpose(StrEnum):
    """Why the parent is asked for the password again (7.5)."""

    DELETE = "delete"
    EXPORT = "export"


@dataclass(frozen=True)
class Account:
    """An account as the pages see it. The hash is never handed out."""

    id: int
    kind: AccountKind
    display_name: str
    colour: str | None
    picture: str | None
    band: Band | None
    credential_kind: CredentialKind
    must_change: bool
    status: AccountStatus
    failed_count: int
    locked_until: int | None  # as stored; see lock_end()
    created_at: int
    updated_at: int

    def lock_end(self, now_ms: int | None = None) -> int | None:
        """When the account's sign-in lock ends, or None if it is not locked (lockout.py).

        At the latest the lock's length from now, even if the clock has been set back.
        """
        now = clock.now_ms() if now_ms is None else now_ms
        return lockout.lock_end(self.locked_until, self.failed_count, now)

    def is_locked(self, now_ms: int | None = None) -> bool:
        """Say whether the account's sign-in lock is in force (now, unless a time is given)."""
        return self.lock_end(now_ms) is not None

    @property
    def side(self) -> Side:
        """The side on which the account signs in (4.4)."""
        return Side.PARENT if self.kind == AccountKind.PARENT else Side.FAMILY


class AccountError(Exception):
    """An account operation was refused. Messages never contain a secret or a name."""


class AccountNotFound(AccountError):
    """No account has that identifier."""


class NotAChatAccount(AccountError):
    """The operation is for chat accounts only, and the account is the parent account."""


class ParentAccountExists(AccountError):
    """There is already a parent account; there is only ever one (5.3)."""


class CredentialRejected(AccountError):
    """A new PIN or password does not meet its rules. ``failed`` lists every rule not met."""

    def __init__(self, failed: tuple[Rule, ...]) -> None:
        super().__init__("the PIN or password does not meet: " + ", ".join(r.id for r in failed))
        self.failed = failed


class NameProblem(StrEnum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    NOT_PRINTABLE = "not_printable"  # a control character or a line break
    TAKEN = "taken"  # another account has it, ignoring case


class InvalidName(AccountError):
    """A first name was refused; ``problem`` says why."""

    def __init__(self, problem: NameProblem) -> None:
        super().__init__(f"the name was refused: {problem.value}")
        self.problem = problem


class InvalidBand(AccountError):
    """A band that is not 1, 2 or 3 (6.2)."""


@dataclass(frozen=True)
class _Purpose:
    """Why a PIN or password is being checked, for the parent-action log (choice 5)."""

    log_sign_in: bool  # write a "sign-in" entry when the parent's password is right
    failure_detail: str | None  # the detail of a "failed sign-in" entry


_SIGN_IN = _Purpose(log_sign_in=True, failure_detail=None)
_CHANGE = _Purpose(log_sign_in=False, failure_detail="wrong current password when changing it")
_CONFIRM = {
    ConfirmPurpose.DELETE: _Purpose(False, "wrong password when confirming a deletion"),
    ConfirmPurpose.EXPORT: _Purpose(False, "wrong password when confirming an export"),
}


@dataclass(frozen=True)
class _Checked:
    """The outcome of one attempt, for the service itself.

    ``left_hash`` is the hash an accepted attempt left on the account; ``failed`` says
    whether the attempt counts as a failure for the global slow-down.
    """

    result: SignInResult
    left_hash: str | None = None
    failed: bool = False


# --- The service ----------------------------------------------------------------------


class AccountService:
    """Account operations and sign-in checks. Make one at start and share it.

    ``sleep`` is how delays are waited (asyncio.sleep; tests pass a fake), and
    ``slow_down`` the global counter of failed sign-ins, held in memory (7.4, 5.3).
    """

    def __init__(
        self,
        db: Database,
        hasher: CredentialHasher,
        *,
        sleep: Sleep = asyncio.sleep,
        slow_down: GlobalSlowDown | None = None,
    ) -> None:
        self._db = db
        self._hasher = hasher
        self._sleep = sleep
        self._slow_down = slow_down if slow_down is not None else GlobalSlowDown()
        self._one_at_a_time: dict[int, asyncio.Lock] = {}  # per existing account (choice 3)
        self._parent_waiting = 0  # parent attempts waiting out the delay (choice 3)

    # --- Reading ------------------------------------------------------------------------

    async def get_account(self, account_id: int) -> Account | None:
        """Return an account, or None if there is none with that identifier."""
        found = await asyncio.to_thread(self._read, account_id)
        return None if found is None else found[0]

    async def list_accounts(self) -> list[Account]:
        """Return every account, the parent account first, then chat accounts by identifier."""
        return await asyncio.to_thread(self._read_all)

    async def parent_account_id(self) -> int | None:
        """Return the parent account's identifier, or None before set-up has created it."""
        return await asyncio.to_thread(self._parent_id)

    # --- Creating -----------------------------------------------------------------------

    async def create_parent_account(
        self, password: Sensitive[str], *, display_name: str = DEFAULT_PARENT_NAME
    ) -> int:
        """Create the parent account (set-up, 4.4): password only, at least 12 characters.

        Raises CredentialRejected, InvalidName or ParentAccountExists. The name defaults
        to "Parent"; 5.3 requires one but the spec does not say what it is.
        """
        _require_sensitive(password)
        _refuse_if_failed(credentials.check_parent_password(password))
        name = clean_name(display_name)
        credential_hash = await self._hasher.hash(password)
        account_id = await asyncio.to_thread(
            self._insert,
            AccountKind.PARENT,
            name,
            None,
            CredentialKind.PASSWORD,
            credential_hash,
            None,
            None,
        )
        log.event("account_created", account=account_id, kind=AccountKind.PARENT)
        return account_id

    async def create_chat_account(
        self,
        display_name: str,
        *,
        band: Band | int,
        credential_kind: CredentialKind | str,
        credential: Sensitive[str],
        colour: str | None = None,
        picture: str | None = None,
        must_change: bool = False,
    ) -> int:
        """Create a chat account, as the parent (4.4 "add") or at set-up.

        ``must_change`` makes the child choose their own PIN or password at the first
        sign-in, as after a reset: the parent's pages set it (decision 3, "each child
        chooses"; BACKLOG.md OQ-51 d); the try-out's set-up command does not.

        The kind may be a CredentialKind or its plain name ("pin" or "password"), as a
        form sends it; anything else raises ValueError. The colour and the picture are
        names from the built-in set, stored as given; they are checked by the pages that
        offer them (M1-12). Raises CredentialRejected, InvalidName or InvalidBand.
        """
        _require_sensitive(credential)
        credential_kind = CredentialKind(credential_kind)  # a plain "pin" from a form, too
        checked_band = _band(band)
        _refuse_if_failed(credentials.check(credential_kind, credential))
        name = clean_name(display_name)
        credential_hash = await self._hasher.hash(credential)
        account_id = await asyncio.to_thread(
            self._insert,
            AccountKind.CHAT,
            name,
            checked_band,
            credential_kind,
            credential_hash,
            colour,
            picture,
            must_change,
        )
        log.event("account_created", account=account_id, kind=AccountKind.CHAT)
        return account_id

    # --- Parent actions on chat accounts ------------------------------------------------

    async def disable(self, account_id: int) -> None:
        """Disable a chat account and end its sessions (7.5). Its conversations remain."""
        await asyncio.to_thread(self._set_status, account_id, AccountStatus.DISABLED)

    async def enable(self, account_id: int) -> None:
        """Enable a disabled chat account again."""
        await asyncio.to_thread(self._set_status, account_id, AccountStatus.ACTIVE)

    async def set_band(self, account_id: int, band: Band | int) -> None:
        """Move a chat account to another band (6.2). Conversations keep their own band."""
        checked_band = _band(band)
        await asyncio.to_thread(self._set_band, account_id, checked_band)

    async def lift_lock(self, account_id: int) -> None:
        """Lift a chat account's sign-in lock at once and clear its failure count (7.4)."""
        await asyncio.to_thread(self._lift_lock, account_id)

    async def end_sessions(self, account_id: int) -> int:
        """End all of an account's active sessions (7.5). Returns how many were ended."""
        return await asyncio.to_thread(self._end_sessions_as_parent, account_id)

    async def reset_credential(
        self,
        account_id: int,
        temporary: Sensitive[str],
        *,
        kind: CredentialKind | str | None = None,
    ) -> None:
        """Set a temporary PIN or password for a chat account, as the parent (7.4).

        The temporary one must meet the same rules as any other. The child must change it
        at the next sign-in (must_change); the failure count and any lock are cleared, and
        the account's sessions are ended. ``kind`` switches between PIN and password; by
        default the account keeps its kind. The parent password is reset with
        ``reset_parent_password``, by the command at the host PC.
        """
        _require_sensitive(temporary)
        account, _ = await self._existing_chat_account(account_id)
        new_kind = account.credential_kind if kind is None else CredentialKind(kind)
        _refuse_if_failed(credentials.check(new_kind, temporary))
        credential_hash = await self._hasher.hash(temporary)
        await asyncio.to_thread(self._write_reset, account_id, new_kind, credential_hash)

    # --- The parent password ----------------------------------------------------------

    async def reset_parent_password(self, new: Sensitive[str]) -> None:
        """Set a new parent password, for the reset command at the host PC (7.4, section 8).

        There is no in-app recovery: only that command, which needs access to Docker,
        calls this. The new password must meet the parent rule (CredentialRejected). The
        failure count is cleared and the parent's sessions are ended. Raises
        AccountNotFound before set-up has created the parent account.
        """
        _require_sensitive(new)
        _refuse_if_failed(credentials.check_parent_password(new))
        if await self.parent_account_id() is None:
            raise AccountNotFound("there is no parent account yet")
        credential_hash = await self._hasher.hash(new)
        await asyncio.to_thread(self._write_parent_reset, credential_hash)

    async def change_parent_password(
        self,
        current: Sensitive[str],
        new: Sensitive[str],
        *,
        keep_session_id_hash: str | None = None,
    ) -> SignInResult:
        """Change the parent password on the parent pages (4.4): the current one is needed.

        The new one must be at least 12 characters (CredentialRejected otherwise, also
        when it is the same as the current one). A wrong current password counts as a
        failed attempt, with the parent delay (choice 4 at the top). The parent's other
        sessions are ended; the one with ``keep_session_id_hash``, if given, is kept.
        """
        _require_sensitive(current)
        _require_sensitive(new)
        parent_id = await self._existing_parent_id()
        failed = credentials.check_parent_password(new).failed
        if _same(current, new):
            failed += (credentials.DIFFERENT_FROM_CURRENT,)
        _refuse_if_failed(CheckResult(failed))
        checked = await self._check(parent_id, current, Side.PARENT, _CHANGE)
        if not checked.result.accepted or checked.left_hash is None:
            return checked.result
        return await self._replace_credential(
            parent_id, checked.left_hash, CredentialKind.PASSWORD, new, keep_session_id_hash
        )

    async def confirm_parent_password(
        self, password: Sensitive[str], purpose: ConfirmPurpose | str
    ) -> SignInResult:
        """Check the parent password again before a deletion or an export (7.5).

        The same delay and failure rules as a sign-in apply; a wrong password is a failed
        sign-in in the parent-action log with a detail naming the purpose, and a right one
        writes no entry (the deletion or export itself is logged by the code that does it).
        """
        _require_sensitive(password)
        purpose = ConfirmPurpose(purpose)
        parent_id = await self._existing_parent_id()
        checked = await self._check(parent_id, password, Side.PARENT, _CONFIRM[purpose])
        return checked.result

    # --- Sign-in ------------------------------------------------------------------------

    async def sign_in(
        self, account_id: int, credential: Sensitive[str], side: Side | str
    ) -> SignInResult:
        """Check a sign-in attempt with the lockout, delays and slow-down of 7.4.

        ``side`` is where the request arrived (4.3 C2). The result says OK, MUST_CHANGE
        (right, but the PIN or password must be changed before anything else), WRONG,
        LOCKED (with the lock's end), DISABLED, WRONG_SIDE, UNKNOWN_ACCOUNT or BUSY
        (choice 3 at the top). The session itself is made by the caller (M1-06).
        """
        _require_sensitive(credential)
        checked = await self._check(account_id, credential, Side(side), _SIGN_IN)
        return checked.result

    # --- Changes by the holder of a chat account -------------------------------------------

    async def change_credential(
        self,
        account_id: int,
        current: Sensitive[str],
        new: Sensitive[str],
        *,
        new_kind: CredentialKind | str | None = None,
        keep_session_id_hash: str | None = None,
    ) -> SignInResult:
        """Change a chat account's PIN or password, by the child (7.4), on the family side.

        The new one is checked against its rules first (CredentialRejected, with every
        rule not met, including "different from the one you have now"). Then the current
        one is checked as a sign-in attempt would be (choice 4 at the top). The change is
        made, must_change cleared and the account's other sessions ended (the one with
        ``keep_session_id_hash``, if given, is kept) only if the result is accepted.
        """
        _require_sensitive(current)
        _require_sensitive(new)
        account, _ = await self._existing_chat_account(account_id)
        kind = account.credential_kind if new_kind is None else CredentialKind(new_kind)
        failed = credentials.check(kind, new).failed
        # Also when the kind changes: the PIN a parent gave at a reset must not be kept
        # by calling it a password.
        if _same(current, new):
            failed += (credentials.DIFFERENT_FROM_CURRENT,)
        _refuse_if_failed(CheckResult(failed))
        checked = await self._check(account_id, current, Side.FAMILY, _CHANGE)
        if not checked.result.accepted or checked.left_hash is None:
            return checked.result
        return await self._replace_credential(
            account_id, checked.left_hash, kind, new, keep_session_id_hash
        )

    # --- The check shared by sign-in, change and confirm -------------------------------------

    async def _check(
        self, account_id: int, secret: Sensitive[str], side: Side, purpose: _Purpose
    ) -> _Checked:
        """Check one attempt, as described at the top of the module, and log its outcome."""
        async with self._slow_down.attempt(self._sleep) as tally:
            checked = await self._check_now(account_id, secret, side, purpose)
            tally.failed = checked.failed
        _logged(checked.result)
        return checked

    async def _check_now(
        self, account_id: int, secret: Sensitive[str], side: Side, purpose: _Purpose
    ) -> _Checked:
        found = await asyncio.to_thread(self._read_correcting_lock, account_id)
        refused = _refusal(found, account_id, side)
        if refused is not None:
            return refused
        assert found is not None  # a missing account is refused above
        account, _ = found
        if account.kind == AccountKind.PARENT and lockout.parent_delay_due(account.failed_count):
            if self._parent_waiting >= lockout.PARENT_MAX_WAITING:
                return _Checked(SignInResult(SignInOutcome.BUSY, account_id))
            self._parent_waiting += 1
            try:
                await self._sleep(lockout.PARENT_DELAY_MS / 1000)
            finally:
                self._parent_waiting -= 1
        async with self._lock_for(account_id):
            # Read again: an attempt ahead of this one may have changed the account.
            found = await asyncio.to_thread(self._read_correcting_lock, account_id)
            refused = _refusal(found, account_id, side)
            if refused is not None:
                return refused
            assert found is not None
            account, stored_hash = found
            if await self._matches(account_id, stored_hash, secret):
                new_hash = None
                if self._hasher.needs_rehash(stored_hash):
                    new_hash = await self._hasher.hash(secret)
                return await asyncio.to_thread(
                    self._record_success, account, stored_hash, new_hash, purpose
                )
            return await asyncio.to_thread(self._record_failure, account, side, purpose)

    async def _matches(self, account_id: int, stored_hash: str, secret: Sensitive[str]) -> bool:
        """Check a secret against an account's hash. A damaged hash matches nothing."""
        try:
            return await self._hasher.verify(stored_hash, secret)
        except UnreadableHash:
            log.error("credential_hash_unreadable", account=account_id)
            return False

    async def _replace_credential(
        self,
        account_id: int,
        checked_hash: str,
        kind: CredentialKind,
        new: Sensitive[str],
        keep_session_id_hash: str | None,
    ) -> SignInResult:
        """Store a new PIN or password after the current one (``checked_hash``) was accepted."""
        new_hash = await self._hasher.hash(new)
        return await asyncio.to_thread(
            self._write_change, account_id, checked_hash, kind, new_hash, keep_session_id_hash
        )

    def _lock_for(self, account_id: int) -> asyncio.Lock:
        return self._one_at_a_time.setdefault(account_id, asyncio.Lock())

    async def _existing_chat_account(self, account_id: int) -> tuple[Account, str]:
        found = await asyncio.to_thread(self._read, account_id)
        if found is None:
            raise AccountNotFound("no account has that identifier")
        if found[0].kind != AccountKind.CHAT:
            raise NotAChatAccount("this is for chat accounts only")
        return found

    async def _existing_parent_id(self) -> int:
        parent_id = await self.parent_account_id()
        if parent_id is None:
            raise AccountNotFound("there is no parent account yet")
        return parent_id

    # --- Database work (runs in a worker thread) ------------------------------------------

    def _read(self, account_id: int) -> tuple[Account, str] | None:
        if not _is_possible_id(account_id):
            return None
        with self._db.read() as conn:
            return _fetch(conn, account_id)

    def _read_correcting_lock(self, account_id: int) -> tuple[Account, str] | None:
        """Read an account; if its lock ends later than its length allows, store the end.

        That happens only when the clock has been set back (lockout.lock_end). Storing
        the corrected end lets the lock expire as the clock moves on.
        """
        found = self._read(account_id)
        if found is None:
            return None
        account, _ = found
        end = account.lock_end()
        if end is None or end == account.locked_until:
            return found
        with self._db.write() as conn:
            conn.execute(
                "UPDATE account SET locked_until = ? WHERE id = ? AND locked_until = ?",
                (end, account_id, account.locked_until),
            )
            return _fetch(conn, account_id)

    def _read_all(self) -> list[Account]:
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT {_ACCOUNT_COLUMNS} FROM account ORDER BY kind = 'chat', id"  # noqa: S608 - fixed text
            ).fetchall()
        return [_account(row) for row in rows]

    def _parent_id(self) -> int | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT id FROM account WHERE kind = 'parent'").fetchone()
        return None if row is None else int(row[0])

    def _insert(
        self,
        kind: AccountKind,
        name: str,
        band: Band | None,
        credential_kind: CredentialKind,
        credential_hash: str,
        colour: str | None,
        picture: str | None,
        must_change: bool = False,
    ) -> int:
        now = clock.now_ms()
        with self._db.write() as conn:
            if (
                kind == AccountKind.PARENT
                and conn.execute("SELECT 1 FROM account WHERE kind = 'parent'").fetchone()
            ):
                raise ParentAccountExists("there is already a parent account")
            _refuse_taken_name(conn, name)
            account_id = int(
                conn.execute(
                    "INSERT INTO account (kind, display_name, colour, picture, band, "
                    "credential_kind, credential_hash, must_change, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                    (
                        kind.value,
                        name,
                        colour,
                        picture,
                        band,
                        credential_kind.value,
                        credential_hash,
                        int(must_change),
                        now,
                        now,
                    ),
                ).fetchone()[0]
            )
            details = ["created"]
            if band is not None:
                details.append(f"band {int(band)}")
            details.append(_kind_word(credential_kind))
            if must_change:
                details.append("to be changed at the first sign-in")
            action_log.record(
                conn,
                ParentAction.ACCOUNT_CHANGE,
                target=_target(kind, account_id, name),
                detail=", ".join(details),
            )
        return account_id

    def _set_status(self, account_id: int, status: AccountStatus) -> None:
        with self._db.write() as conn:
            account = _chat_account_in(conn, account_id)
            if account.status == status:
                return
            conn.execute(
                "UPDATE account SET status = ?, updated_at = ? WHERE id = ?",
                (status.value, clock.now_ms(), account_id),
            )
            word = "disabled" if status == AccountStatus.DISABLED else "enabled"
            target = _target(account.kind, account_id, account.display_name)
            action_log.record(conn, ParentAction.ACCOUNT_CHANGE, target=target, detail=word)
            if status == AccountStatus.DISABLED:
                _end_sessions_logged(conn, account, only_if_any=True)
        log.event("account_status_changed", account=account_id, status=status)

    def _set_band(self, account_id: int, band: Band) -> None:
        with self._db.write() as conn:
            account = _chat_account_in(conn, account_id)
            if account.band == band:
                return
            conn.execute(
                "UPDATE account SET band = ?, updated_at = ? WHERE id = ?",
                (int(band), clock.now_ms(), account_id),
            )
            action_log.record(
                conn,
                ParentAction.ACCOUNT_CHANGE,
                target=_target(account.kind, account_id, account.display_name),
                detail=f"band {int(account.band or 0)} to {int(band)}",
            )
        log.event("account_band_changed", account=account_id, band=band)

    def _lift_lock(self, account_id: int) -> None:
        with self._db.write() as conn:
            account = _chat_account_in(conn, account_id)
            if account.failed_count == 0 and account.locked_until is None:
                return
            conn.execute(
                "UPDATE account SET failed_count = 0, locked_until = NULL WHERE id = ?",
                (account_id,),
            )
            action_log.record(
                conn,
                ParentAction.ACCOUNT_CHANGE,
                target=_target(account.kind, account_id, account.display_name),
                detail="sign-in lock lifted",
            )
        log.event("account_lock_lifted", account=account_id)

    def _end_sessions_as_parent(self, account_id: int) -> int:
        with self._db.write() as conn:
            found = _fetch(conn, account_id) if _is_possible_id(account_id) else None
            if found is None:
                raise AccountNotFound("no account has that identifier")
            ended = _end_sessions_logged(conn, found[0], only_if_any=False)
        log.event("sessions_ended", account=account_id, count=ended)
        return ended

    def _write_reset(self, account_id: int, kind: CredentialKind, credential_hash: str) -> None:
        # Erasing: the old hash is replaced and must not stay in the write-ahead log.
        with self._db.write(erasing=True) as conn:
            account = _chat_account_in(conn, account_id)
            conn.execute(
                "UPDATE account SET credential_kind = ?, credential_hash = ?, must_change = 1, "
                "failed_count = 0, locked_until = NULL, updated_at = ? WHERE id = ?",
                (kind.value, credential_hash, clock.now_ms(), account_id),
            )
            action_log.record(
                conn,
                ParentAction.RESET,
                target=_target(account.kind, account_id, account.display_name),
                detail=f"{_kind_word(kind)} reset; to be changed at the next sign-in",
            )
            _end_sessions_logged(conn, account, only_if_any=True)
        log.event("credential_reset", account=account_id, kind=kind)

    def _write_parent_reset(self, credential_hash: str) -> None:
        # Erasing: the old hash is replaced and must not stay in the write-ahead log.
        with self._db.write(erasing=True) as conn:
            row = conn.execute("SELECT id FROM account WHERE kind = 'parent'").fetchone()
            if row is None:
                raise AccountNotFound("there is no parent account yet")
            found = _fetch(conn, int(row[0]))
            assert found is not None  # the row was just read in this transaction
            account = found[0]
            conn.execute(
                "UPDATE account SET credential_hash = ?, failed_count = 0, locked_until = NULL, "
                "updated_at = ? WHERE id = ?",
                (credential_hash, clock.now_ms(), account.id),
            )
            action_log.record(
                conn,
                ParentAction.RESET,
                target=_target(account.kind, account.id, account.display_name),
                detail="password reset at the host PC",
            )
            _end_sessions_logged(conn, account, only_if_any=True)
        log.event("credential_reset", account=account.id, kind=CredentialKind.PASSWORD)

    def _record_success(
        self, checked: Account, checked_hash: str, new_hash: str | None, purpose: _Purpose
    ) -> _Checked:
        """Reset the failure count (and store a re-hash), if the account is as checked."""
        with self._db.write(erasing=new_hash is not None) as conn:
            found = _fetch(conn, checked.id)
            if found is None:
                return _Checked(SignInResult(SignInOutcome.UNKNOWN_ACCOUNT, checked.id))
            account, stored_hash = found
            if account.status == AccountStatus.DISABLED:
                return _Checked(SignInResult(SignInOutcome.DISABLED, checked.id))
            if stored_hash != checked_hash:
                # Reset by the parent while this attempt was being checked: the PIN or
                # password that was checked is no longer the account's. Not counted.
                return _Checked(SignInResult(SignInOutcome.WRONG, checked.id))
            conn.execute(
                "UPDATE account SET failed_count = 0, locked_until = NULL, "
                "credential_hash = ? WHERE id = ?",
                (new_hash or stored_hash, checked.id),
            )
            if account.kind == AccountKind.PARENT and purpose.log_sign_in:
                action_log.record(
                    conn,
                    ParentAction.SIGN_IN,
                    target=_target(account.kind, account.id, account.display_name),
                )
        if new_hash is not None:
            log.event("credential_rehashed", account=checked.id)
        outcome = SignInOutcome.MUST_CHANGE if account.must_change else SignInOutcome.OK
        return _Checked(SignInResult(outcome, checked.id), left_hash=new_hash or stored_hash)

    def _record_failure(self, checked: Account, side: Side, purpose: _Purpose) -> _Checked:
        """Count a failure, lock or notify as 7.4 says, and record it (signin_failure)."""
        now = clock.now_ms()
        with self._db.write() as conn:
            # The count is read again here, not taken from before the hash: the parent
            # may have lifted the lock meanwhile, and that must not be undone.
            found = _fetch(conn, checked.id)
            if found is None:
                return _Checked(SignInResult(SignInOutcome.UNKNOWN_ACCOUNT, checked.id))
            account, _ = found
            failures = account.failed_count + 1
            locked_until = None
            if account.kind == AccountKind.CHAT:
                lock_ms = lockout.lock_ms_after(failures)
                locked_until = None if lock_ms is None else now + lock_ms
            # Any earlier lock had expired, or this attempt would have been refused.
            conn.execute(
                "UPDATE account SET failed_count = ?, locked_until = ? WHERE id = ?",
                (failures, locked_until, account.id),
            )
            conn.execute(
                "INSERT INTO signin_failure (account_id, side, at) VALUES (?, ?, ?)",
                (account.id, side.value, now),
            )
            notice = account.kind == AccountKind.CHAT and lockout.notice_due(failures)
            if notice:
                conn.execute(
                    "INSERT INTO security_notice (kind, account_id, created_at) VALUES (?, ?, ?)",
                    (NoticeKind.REPEATED_FAILED_SIGNINS.value, account.id, now),
                )
            if account.kind == AccountKind.PARENT:
                action_log.record(
                    conn,
                    ParentAction.FAILED_SIGN_IN,
                    target=_target(account.kind, account.id, account.display_name),
                    detail=purpose.failure_detail,
                )
        if notice:
            log.warning(
                "security_notice_raised",
                account=account.id,
                kind=NoticeKind.REPEATED_FAILED_SIGNINS,
            )
        if locked_until is not None:
            result = SignInResult(SignInOutcome.LOCKED, account.id, locked_until)
        else:
            result = SignInResult(SignInOutcome.WRONG, account.id)
        return _Checked(result, failed=True)

    def _write_change(
        self,
        account_id: int,
        checked_hash: str,
        kind: CredentialKind,
        new_hash: str,
        keep_session_id_hash: str | None,
    ) -> SignInResult:
        """Store a changed PIN or password, if nothing changed it since it was checked."""
        # Erasing: the old hash is replaced and must not stay in the write-ahead log.
        with self._db.write(erasing=True) as conn:
            found = _fetch(conn, account_id)
            if found is None:
                return SignInResult(SignInOutcome.UNKNOWN_ACCOUNT, account_id)
            account, stored_hash = found
            if account.status == AccountStatus.DISABLED:
                return SignInResult(SignInOutcome.DISABLED, account_id)
            if stored_hash != checked_hash:
                return SignInResult(SignInOutcome.WRONG, account_id)  # reset meanwhile
            conn.execute(
                "UPDATE account SET credential_kind = ?, credential_hash = ?, must_change = 0, "
                "updated_at = ? WHERE id = ?",
                (kind.value, new_hash, clock.now_ms(), account_id),
            )
            if account.kind == AccountKind.PARENT:
                action_log.record(
                    conn,
                    ParentAction.ACCOUNT_CHANGE,
                    target=_target(account.kind, account_id, account.display_name),
                    detail="password changed",
                )
                _end_sessions_logged(
                    conn, account, only_if_any=True, keep_id_hash=keep_session_id_hash
                )
            else:
                # The child's own change is not a parent action: nothing for the parent log.
                _end_sessions(conn, account_id, keep_id_hash=keep_session_id_hash)
        log.event("credential_changed", account=account_id, kind=kind)
        return SignInResult(SignInOutcome.OK, account_id)


# --- Helpers ----------------------------------------------------------------------------


def clean_name(display_name: str) -> str:
    """Return a first name as it is stored, or raise InvalidName (choice 6 at the top).

    Uniqueness is checked when the account is written, inside the transaction.
    """
    if not isinstance(display_name, str):
        raise TypeError("a first name is text")
    name = unicodedata.normalize("NFC", display_name).strip()
    if not name:
        raise InvalidName(NameProblem.EMPTY)
    if len(name) > NAME_MAX_LENGTH:
        raise InvalidName(NameProblem.TOO_LONG)
    if any(unicodedata.category(character) in _NOT_IN_A_NAME for character in name):
        raise InvalidName(NameProblem.NOT_PRINTABLE)
    return name


def _refusal(found: tuple[Account, str] | None, account_id: int, side: Side) -> _Checked | None:
    """Refuse an attempt that is not checked at all (choices 1 and 2), or return None."""
    if found is None:
        return _Checked(SignInResult(SignInOutcome.UNKNOWN_ACCOUNT, account_id), failed=True)
    account, _ = found
    if account.side != side:
        return _Checked(SignInResult(SignInOutcome.WRONG_SIDE, account_id), failed=True)
    if account.status == AccountStatus.DISABLED:
        return _Checked(SignInResult(SignInOutcome.DISABLED, account_id), failed=True)
    if account.kind == AccountKind.CHAT:
        end = account.lock_end()
        if end is not None:
            # Not checked, and not counted (choice 1).
            return _Checked(SignInResult(SignInOutcome.LOCKED, account_id, end))
    return None


def _refuse_taken_name(conn: sqlite3.Connection, name: str) -> None:
    wanted = name.casefold()
    for (existing,) in conn.execute("SELECT display_name FROM account").fetchall():
        if existing.casefold() == wanted:
            raise InvalidName(NameProblem.TAKEN)


def _band(value: Band | int) -> Band:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidBand("a band is 1, 2 or 3")
    try:
        return Band(value)
    except ValueError:
        raise InvalidBand("a band is 1, 2 or 3") from None


def _require_sensitive(value: object) -> None:
    """Refuse a PIN or password that is not wrapped in Sensitive (OQ-7: wrapped on arrival)."""
    if not isinstance(value, Sensitive) or not isinstance(value.reveal(), str):
        raise TypeError("a PIN or password must arrive as Sensitive[str]")


def _refuse_if_failed(result: CheckResult) -> None:
    if not result.ok:
        raise CredentialRejected(result.failed)


def _same(first: Sensitive[str], second: Sensitive[str]) -> bool:
    """Say whether two PINs or passwords are the same once normalised (NFC)."""
    return credentials.normalise(first.reveal()) == credentials.normalise(second.reveal())


def _is_possible_id(account_id: object) -> bool:
    return (
        isinstance(account_id, int)
        and not isinstance(account_id, bool)
        and 1 <= account_id <= _LARGEST_ID
    )


def _fetch(conn: sqlite3.Connection, account_id: int) -> tuple[Account, str] | None:
    row = conn.execute(
        f"SELECT {_ACCOUNT_COLUMNS} FROM account WHERE id = ?",  # noqa: S608 - fixed text
        (account_id,),
    ).fetchone()
    return None if row is None else (_account(row), row[-1])


def _account(row: tuple) -> Account:
    return Account(
        id=row[0],
        kind=AccountKind(row[1]),
        display_name=row[2],
        colour=row[3],
        picture=row[4],
        band=None if row[5] is None else Band(row[5]),
        credential_kind=CredentialKind(row[6]),
        must_change=bool(row[7]),
        status=AccountStatus(row[8]),
        failed_count=row[9],
        locked_until=row[10],
        created_at=row[11],
        updated_at=row[12],
    )


def _chat_account_in(conn: sqlite3.Connection, account_id: int) -> Account:
    found = _fetch(conn, account_id) if _is_possible_id(account_id) else None
    if found is None:
        raise AccountNotFound("no account has that identifier")
    if found[0].kind != AccountKind.CHAT:
        raise NotAChatAccount("this is for chat accounts only")
    return found[0]


def _end_sessions(
    conn: sqlite3.Connection, account_id: int, *, keep_id_hash: str | None = None
) -> int:
    """End an account's active sessions but the one kept (choice 7). Returns how many.

    Sessions that were over already, but had not been marked so, are marked first and
    not counted (kidschat.accounts.sessions, choice 6).
    """
    mark_overdue_ended(conn, clock.now_ms(), account_id, by_time_only=True)
    return conn.execute(
        "UPDATE session SET ended_at = ? "
        "WHERE account_id = ? AND ended_at IS NULL AND id_hash IS NOT ?",
        (clock.now_ms(), account_id, keep_id_hash),
    ).rowcount


def _end_sessions_logged(
    conn: sqlite3.Connection,
    account: Account,
    *,
    only_if_any: bool,
    keep_id_hash: str | None = None,
) -> int:
    """End an account's active sessions (choice 7) and log it for the parent."""
    ended = _end_sessions(conn, account.id, keep_id_hash=keep_id_hash)
    if ended or not only_if_any:
        action_log.record(
            conn,
            ParentAction.SESSIONS_ENDED,
            target=_target(account.kind, account.id, account.display_name),
            detail=f"{ended} session{'' if ended == 1 else 's'} ended",
        )
    return ended


def _target(kind: AccountKind, account_id: int, name: str) -> str:
    return action_log.describe_target(f"{kind.value} account", account_id, name)


def _kind_word(kind: CredentialKind) -> str:
    return "PIN" if kind == CredentialKind.PIN else "password"


def _logged(result: SignInResult) -> SignInResult:
    log.event(
        "signin_checked",
        account=result.account_id if _is_possible_id(result.account_id) else None,
        outcome=result.outcome,
    )
    return result
