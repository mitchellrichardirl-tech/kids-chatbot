"""The database layer: one way to open a connection, one writer, short transactions.

ARCHITECTURE.md 5.1 ("Database settings"): one function opens every database connection
and sets foreign keys enforced, secure-delete on, full synchronous writes,
write-ahead-log mode and a 5-second busy timeout. All writes go through one connection,
each in its own immediate transaction. After every deletion the write-ahead log is
truncated, so that deleted text does not linger there (5.6, 7.8 "Deletion").

How to use it:

    db = Database(path)                      # once, at start; db.close() at the end
    with db.write() as conn:                 # BEGIN IMMEDIATE ... COMMIT, or ROLLBACK
        conn.execute("INSERT ...", (...,))
    with db.write(erasing=True) as conn:     # the same, then the log is truncated
        conn.execute("DELETE ...", (...,))
    with db.read() as conn:                  # cannot write; may run beside a write
        rows = conn.execute("SELECT ...").fetchall()

Rules for the code that calls this module:

* **Never keep a transaction open across a model call or a password hash** (5.1), nor
  across anything else that waits. Do the slow thing first, then open the block, or
  close the block, do the slow thing, and open another. A write block holds the one
  writer, so every other write waits for it. A read block that stays open stops the
  log being truncated.
* **Pass ``erasing=True`` whenever a block deletes rows, or clears or replaces stored
  text** (for example setting a note to nothing, or rewriting every encrypted field).
  Secure-delete overwrites the old content in the database file, but only once the
  log has been moved into the file, and the log itself keeps the old content until it
  is truncated. ``erasing=True`` does both straight after the commit.
* The calls block while they wait for the disk. From the web app, run them in a worker
  thread (``asyncio.to_thread``). Connections may be used from any thread.
* Use a connection only inside its ``with`` block, and finish reading what a query
  returns (``fetchall()``) before the block ends.
* ``connect()`` below is the only place in the package that opens a connection. A test
  (tests/unit/test_db.py) fails if any other module opens one itself.
* The settings cannot be changed afterwards: every connection refuses a statement that
  would set one of them, and refuses ATTACH and DETACH (see ``_refuse_unsafe``).
* SQL text and values never go to the technical log (7.8).
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType

from kidschat.logs import log

BUSY_TIMEOUT_MS = 5_000

# The database holds PIN and password hashes, so only its owner may read the file.
# SQLite gives the write-ahead log and its index the permissions of the database file.
FILE_MODE = 0o600

# Statements of the form "PRAGMA name = value" or "PRAGMA name(value)" that change
# nothing: they look something up, check the file, or move the log into the file.
# Every other PRAGMA that is given a value is refused once a connection is in use.
_HARMLESS_WITH_A_VALUE = frozenset(
    {
        "foreign_key_check",
        "foreign_key_list",
        "index_info",
        "index_list",
        "index_xinfo",
        "integrity_check",
        "quick_check",
        "table_info",
        "table_list",
        "table_xinfo",
        "wal_checkpoint",
    }
)


class DbError(Exception):
    """The database layer was used wrongly, or the database would not take a setting.

    The message never contains SQL text or stored values.
    """


class SettingNotApplied(DbError):
    """SQLite did not accept one of the settings of 5.1, so the connection was not handed out."""


class DatabaseClosed(DbError):
    """The ``Database`` was used after ``close()``."""


class NestedWrite(DbError):
    """A thread that is inside a write block asked for the writer again.

    There is one writer, so the inner call would wait for ever for the outer block.
    """


class BrokenLinks(DbError):
    """A migration left rows that refer to rows which do not exist. It was rolled back."""


def connect(path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a connection with the settings of 5.1. Every connection is opened here.

    ``read_only`` opens the file itself read-only (it is never created) and makes the
    connection refuse every statement that would write.

    The connection does not start transactions by itself: a statement outside
    ``BEGIN ... COMMIT`` takes effect at once. It may be used from any thread, by one
    thread at a time. Each setting is read back after it is set; if one did not take,
    the connection is closed and ``SettingNotApplied`` is raised. From then on the
    connection refuses statements that would change a setting. A new database file is
    created readable and writable by its owner only. The caller closes the connection.

    Most code should not call this, but use a ``Database``.
    """
    path = Path(path).resolve()
    if not read_only:
        _create_for_owner_only(path)
    mode = "ro" if read_only else "rw"
    conn = sqlite3.connect(
        f"{path.as_uri()}?mode={mode}",
        uri=True,
        timeout=BUSY_TIMEOUT_MS / 1000,
        autocommit=True,
        check_same_thread=False,
    )
    try:
        for name, value, expected in _settings(read_only=read_only):
            _apply_setting(conn, name, value, expected)
        conn.set_authorizer(_refuse_unsafe)
    except BaseException:
        conn.close()
        raise
    return conn


def _settings(*, read_only: bool) -> list[tuple[str, str, object]]:
    """The settings of 5.1, in the order they are applied.

    Each is the name of the SQLite setting (a "PRAGMA"), the value asked for, and the
    value SQLite reports once it is in force. The busy timeout comes first, so that the
    later ones wait for a busy file.
    """
    settings: list[tuple[str, str, object]] = [
        ("busy_timeout", str(BUSY_TIMEOUT_MS), BUSY_TIMEOUT_MS),
        ("journal_mode", "WAL", "wal"),  # write-ahead log
        ("synchronous", "FULL", 2),  # 2 is how SQLite reports FULL
        ("foreign_keys", "ON", 1),
        ("secure_delete", "ON", 1),  # deleted content is overwritten with zeros
    ]
    if read_only:
        settings.append(("query_only", "ON", 1))
    return settings


def _apply_setting(conn: sqlite3.Connection, name: str, value: str, expected: object) -> None:
    """Set one setting and check that it is in force."""
    try:
        # The names and values are the constants above, never anything from outside.
        conn.execute(f"PRAGMA {name} = {value}")
        in_force = conn.execute(f"PRAGMA {name}").fetchone()[0]
    except sqlite3.Error as exc:
        raise SettingNotApplied(f"the database refused the setting {name}") from exc
    if in_force != expected:
        raise SettingNotApplied(f"the database did not take the setting {name}")


def _create_for_owner_only(path: Path) -> None:
    """Create the database file, if it is not there yet, with no access for anyone but its owner."""
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    except FileExistsError:
        return
    os.close(handle)


def _refuse_unsafe(action: int, first: str | None, second: str | None, *_rest: object) -> int:
    """Decide whether a statement may run. SQLite asks this for every statement it prepares.

    Refused: a PRAGMA that is given a value (that is how a setting is changed), except
    the harmless ones listed at the top; ATTACH and DETACH, which would bring in a
    second database file that has none of the settings.
    """
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and second is not None:
        if str(first).lower() not in _HARMLESS_WITH_A_VALUE:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _refuse_unsafe_in_migration(
    action: int, first: str | None, second: str | None, *_rest: object
) -> int:
    """As ``_refuse_unsafe``, and also refuse BEGIN, COMMIT and ROLLBACK.

    A COMMIT in a migration file would otherwise make half a migration permanent.
    """
    if action == sqlite3.SQLITE_TRANSACTION:
        return sqlite3.SQLITE_DENY
    return _refuse_unsafe(action, first, second)


def open_readonly(path: Path | str) -> sqlite3.Connection:
    """Open the database file read-only, for the search tool (5.4, "Search tool").

    The file is opened in SQLite's read-only mode and the connection refuses writes as
    well. This works while the app has the database open. The file must already be
    the app's database (in write-ahead-log mode); a missing file is not created. The
    caller closes the connection.
    """
    return connect(path, read_only=True)


class Database:
    """The app's database: one writer connection, and a fresh connection for each read.

    Make one at start and share it. It may be used from any thread. Use it as a
    context manager, or call ``close()`` at the end.

    A transaction must never stay open across a model call or a password hash (5.1):
    keep ``write()`` and ``read()`` blocks short and do nothing slow inside them.

    Opening truncates the write-ahead log, in case the app stopped last time before it
    could (see ``truncation_owed``).
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._write_lock = threading.Lock()
        self._write_thread: int | None = None  # the thread inside a write block, if any
        self._truncation_owed = False
        self._writer: sqlite3.Connection | None = connect(self._path)
        self._truncate(self._writer, wait=True)

    @property
    def path(self) -> Path:
        """The database file."""
        return self._path

    @property
    def truncation_owed(self) -> bool:
        """Whether a truncation of the write-ahead log is still to be done.

        It is owed when a truncation could not finish because a read was still in
        progress. It is tried again, without waiting, after every later write, and by
        ``truncate_log()``, and when the database is next opened.
        """
        return self._truncation_owed

    def __enter__(self) -> Database:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the writer connection, after any write in progress. Safe to call twice.

        A read still in progress on another thread closes its own connection when its
        block ends. Calling this from inside a write block raises ``NestedWrite``.
        """
        self._refuse_nesting()
        with self._write_lock:
            if self._writer is not None:
                self._writer.close()
                self._writer = None

    @contextmanager
    def write(self, *, erasing: bool = False) -> Iterator[sqlite3.Connection]:
        """Run one write transaction: ``BEGIN IMMEDIATE``, the block, then ``COMMIT``.

        Only one write block runs at a time; a second thread waits for its turn. If the
        block raises anything at all, the whole transaction is rolled back and the
        exception passes on.

        Pass ``erasing=True`` for every block that deletes rows, or that clears or
        replaces stored text. Straight after the commit the write-ahead log is then
        moved into the database file and truncated: that is the moment the old content
        is overwritten in the file (secure-delete) and stops existing in the log (5.1,
        5.6, 7.8). If a read in progress prevents that for the length of the busy
        timeout, the change still stands, a warning is logged and the truncation is
        owed (see ``truncation_owed``).

        Never make a model call or hash a password inside the block (5.1).
        """
        with self._writer_turn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            if erasing:
                self._truncate(conn, wait=True)
            elif self._truncation_owed:
                self._truncate(conn, wait=False)

    @contextmanager
    def write_for_migration(self) -> Iterator[sqlite3.Connection]:
        """Run one migration's transaction. Only the migration runner calls this.

        It differs from ``write()`` in three ways:

        * Foreign keys are not enforced while the block runs. Otherwise a migration that
          rebuilds a table (make the new one, copy the rows, drop the old one, rename)
          would, at the drop, delete every row in other tables that refers to it.
        * Before the commit every link in the database is checked. If any row refers to
          a row that does not exist, everything is rolled back and ``BrokenLinks`` is
          raised.
        * Inside the block BEGIN, COMMIT and ROLLBACK are refused.

        Afterwards, whatever happened, foreign keys are enforced again.
        """
        with self._writer_turn() as conn:
            # The setting can only be changed outside a transaction, and only with the
            # connection's own refusals lifted for a moment.
            conn.set_authorizer(None)
            try:
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.set_authorizer(_refuse_unsafe_in_migration)
                    yield conn
                    conn.set_authorizer(None)
                    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                        raise BrokenLinks("rows refer to rows that do not exist")
                    conn.execute("COMMIT")
                except BaseException:
                    conn.set_authorizer(None)
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                try:
                    _apply_setting(conn, "foreign_keys", "ON", 1)
                finally:
                    conn.set_authorizer(_refuse_unsafe)

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Give a connection that can only read. It may run alongside a write.

        Everything read inside one block shows the database as it was at one moment,
        even if a write commits meanwhile. The connection is opened for the block, with
        the file itself opened read-only, and closed when the block ends, so nothing
        can be left open by mistake.

        Never make a model call or hash a password inside the block (5.1).
        """
        if self._writer is None:
            raise DatabaseClosed("the database has been closed")
        conn = connect(self._path, read_only=True)
        try:
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.close()

    def truncate_log(self) -> bool:
        """Truncate the write-ahead log now. Return True if it was emptied.

        ``write(erasing=True)`` does this itself. Call this only to retry when
        ``truncation_owed`` is set. It waits up to the busy timeout for reads to end.
        """
        with self._writer_turn() as conn:
            return self._truncate(conn, wait=True)

    def _refuse_nesting(self) -> None:
        if self._write_thread == threading.get_ident():
            raise NestedWrite("this thread is inside a write block and asked for the writer again")

    @contextmanager
    def _writer_turn(self) -> Iterator[sqlite3.Connection]:
        """Wait for the writer connection and hold it for the length of the block."""
        self._refuse_nesting()
        with self._write_lock:
            if self._writer is None:
                raise DatabaseClosed("the database has been closed")
            self._write_thread = threading.get_ident()
            try:
                yield self._writer
            finally:
                self._write_thread = None

    def _truncate(self, conn: sqlite3.Connection, *, wait: bool) -> bool:
        """Move the whole write-ahead log into the database file and cut the log to nothing.

        With ``wait``, reads in progress are given the busy timeout to end. Without it
        the attempt gives up at once: a truncation that is owed is retried after every
        write, and those writes must not each stand still for five seconds.
        """
        if wait:
            unfinished = _checkpoint(conn)
        else:
            conn.set_authorizer(None)  # to change the busy timeout for one statement
            try:
                conn.execute("PRAGMA busy_timeout = 0")
                try:
                    unfinished = _checkpoint(conn)
                finally:
                    _apply_setting(conn, "busy_timeout", str(BUSY_TIMEOUT_MS), BUSY_TIMEOUT_MS)
            finally:
                conn.set_authorizer(_refuse_unsafe)
        if unfinished and not self._truncation_owed:
            log.warning("wal_truncation_deferred")
        self._truncation_owed = unfinished
        return not unfinished


def _checkpoint(conn: sqlite3.Connection) -> bool:
    """Ask SQLite to truncate the log. Return True if it could not finish."""
    try:
        return bool(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
    except sqlite3.OperationalError:
        # The connection itself still has a query half read (see the rules at the top).
        return True
