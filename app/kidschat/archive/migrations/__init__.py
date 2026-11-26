"""Layout changes: numbered, forward-only migrations, applied at start.

ARCHITECTURE.md 5.1 ("Layout changes"): a ``schema_version`` table records the layout
version. Changes are applied by numbered, forward-only migrations at start, after a
backup snapshot.

**A migration must not need chat text.** The system is locked at start (4.5), so the
chat key is not there when migrations run: a migration may change tables, columns and
unencrypted values, but it can never read or rewrite ``message.text`` or
``guardrail_event.note``. A change to stored text runs after the next unlock, and is not
a migration.

How it works:

* A migration is a file of SQL named ``NNNN_name.sql`` in the ``sql`` folder beside this
  file: four digits, an underscore, and a name in lowercase letters, digits and
  underscores. Numbers start at 0001 and have no gaps and no duplicates.
* The layout version of a database is the number of the last migration applied to it;
  an empty database is at version 0. ``schema_version`` holds one row for each migration
  applied: its number, its name and when it was applied.
* ``migrate()`` applies, in order, every migration newer than the database. Each runs in
  its own transaction together with its ``schema_version`` row. If one fails, everything
  it did is rolled back, the migrations before it stay, and an error naming it is raised.
* There is no way back. A database made by a newer release than this code is refused.
* A migration that has been released is never edited or renamed; a further change is a
  new file. A database whose recorded names differ from the files is refused.

Rules for the person writing a migration file:

* No ``BEGIN``, ``COMMIT`` or ``ROLLBACK``: the runner owns the transaction. No PRAGMA that
  sets anything, no ATTACH. A file that contains one fails (SQLITE_AUTH).
* Foreign keys are not enforced while the file runs, and are checked as a whole before
  the commit: if any row then refers to a row that does not exist, the migration fails
  and is rolled back. This is what makes it safe to rebuild a table, which is how
  SQLite changes a column or a CHECK: create ``thing_new``, copy the rows, drop
  ``thing``, rename ``thing_new`` to ``thing`` — in that order — then create its indexes
  and triggers again. A trigger on another table that mentions ``thing`` has to be
  dropped before and created again after.
* A rebuilt table whose identifiers are ``AUTOINCREMENT`` must keep its counter, or the
  number of a deleted row could be issued again (5.1). After copying the rows and
  before the drop:
  ``DELETE FROM sqlite_sequence WHERE name = 'thing_new';`` then
  ``INSERT INTO sqlite_sequence (name, seq) SELECT 'thing_new', seq FROM sqlite_sequence
  WHERE name = 'thing';``. The runner refuses a migration that lets a counter fall or
  disappear.
* tests/unit/test_migrations.py and tests/unit/test_schema.py each hold a rebuild to copy from.
* Do not write to ``schema_version``; the runner does.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kidschat import clock
from kidschat.archive.db import BrokenLinks, Database
from kidschat.logs import Ident, log

SQL_FOLDER = Path(__file__).parent / "sql"

_FILE_NAME_FORM = re.compile(r"(\d{4})_[a-z0-9_]{1,40}\.sql")

_CREATE_VERSION_TABLE = """
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,  -- the migration's number
    name       TEXT    NOT NULL,     -- its file name without ".sql"
    applied_at INTEGER NOT NULL      -- whole milliseconds, UTC
) STRICT
"""

# Called as before_migrate(path, from_version, to_version).
BeforeMigrate = Callable[[Path, int, int], None]


class MigrationError(Exception):
    """The layout of the database could not be brought up to date.

    The message names a migration or a version. It never contains SQL text or values.
    """


class MigrationFilesError(MigrationError):
    """The migration files are wrong: a bad name, a gap or a duplicate number."""


class DatabaseTooNewError(MigrationError):
    """The database was made by a newer release than this code."""


class MigrationFailedError(MigrationError):
    """A migration failed and was rolled back."""


@dataclass(frozen=True)
class Migration:
    """One migration file."""

    version: int
    name: str  # the file name without ".sql", e.g. "0001_initial"
    path: Path


@dataclass(frozen=True)
class MigrationOutcome:
    """What ``migrate()`` did. ``applied`` holds the names of the migrations it applied."""

    from_version: int
    to_version: int
    applied: tuple[str, ...]


def list_migrations(folder: Path = SQL_FOLDER) -> list[Migration]:
    """Return the migrations in ``folder``, in order, after checking their numbering.

    Raises ``MigrationFilesError`` for a ``.sql`` file whose name has the wrong form, for
    two files with the same number, and for numbers that are not exactly 1, 2, 3, ...
    Files that do not end in ``.sql`` are ignored.
    """
    by_version: dict[int, Migration] = {}
    for path in sorted(folder.glob("*.sql")):
        match = _FILE_NAME_FORM.fullmatch(path.name)
        if match is None:
            raise MigrationFilesError(
                f"the migration file {path.name!r} is not named like 0001_name.sql"
            )
        version = int(match.group(1))
        if version in by_version:
            raise MigrationFilesError(f"two migration files have the number {version:04d}")
        by_version[version] = Migration(version, path.stem, path)
    migrations = [by_version[version] for version in sorted(by_version)]
    for place, migration in enumerate(migrations, start=1):
        if migration.version != place:
            raise MigrationFilesError(
                f"the migration numbers have a gap: {place:04d} is missing "
                "(numbers start at 0001 and go up by one)"
            )
    return migrations


def current_version(db: Database) -> int:
    """Return the layout version of the database: 0 if no migration has been applied."""
    with db.read() as conn:
        return _version(conn)


def migrate(
    db: Database,
    folder: Path = SQL_FOLDER,
    *,
    before_migrate: BeforeMigrate | None = None,
) -> MigrationOutcome:
    """Apply every migration in ``folder`` that the database does not have yet.

    Call once at start, before anything else uses the database. Migrations must not
    need chat text (see the top of this module).

    ``before_migrate(path, from_version, to_version)`` is called once, before the first
    pending migration, when the database already holds tables. It is where the backup
    snapshot is taken (5.1). It is not called for a brand-new database, nor when
    nothing is pending. If it raises, nothing is applied.

    Raises ``DatabaseTooNewError`` if the database is at a higher version than the
    newest migration in ``folder``; ``MigrationFilesError`` if the files are wrongly
    numbered, or if one that was applied to this database has since been renamed; and
    ``MigrationFailedError`` if a migration fails. That migration is then rolled back
    completely, and the ones before it remain applied.
    """
    migrations = list_migrations(folder)
    newest = len(migrations)
    with db.read() as conn:
        from_version = _version(conn)
        has_tables = _has_tables(conn)
        recorded_names = _recorded_names(conn) if from_version else {}
    if from_version > newest:
        raise DatabaseTooNewError(
            f"the database is at layout version {from_version}, but this release knows "
            f"only up to version {newest}: it was made by a newer release"
        )
    for migration in migrations[:from_version]:
        if recorded_names[migration.version] != migration.name:
            raise MigrationFilesError(
                f"migration {migration.version:04d} was applied to this database under another "
                f"name than {migration.name}: a released migration must not be renamed"
            )
    pending = migrations[from_version:]
    if pending and has_tables and before_migrate is not None:
        before_migrate(db.path, from_version, newest)
    for migration in pending:
        _apply(db, migration)
        log.event("migration_applied", version=migration.version, name=Ident(migration.name))
    return MigrationOutcome(from_version, newest, tuple(m.name for m in pending))


def _apply(db: Database, migration: Migration) -> None:
    """Run one migration and record it, in one transaction."""
    sql = migration.path.read_text(encoding="utf-8")
    before = migration.version - 1
    still_at = f"the database is still at version {before}"
    try:
        with db.write_for_migration() as conn:
            conn.execute(_CREATE_VERSION_TABLE)
            counters = _identifier_counters(conn)
            conn.executescript(sql)
            recorded = conn.execute("SELECT version FROM schema_version ORDER BY version")
            if [row[0] for row in recorded] != list(range(1, migration.version)):
                raise MigrationFailedError(
                    f"migration {migration.name} wrote to schema_version itself "
                    f"and was rolled back; {still_at}"
                )
            if _a_counter_fell(conn, counters):
                raise MigrationFailedError(
                    f"migration {migration.name} rebuilt a table without keeping its identifier "
                    f"counter (sqlite_sequence) and was rolled back; {still_at}"
                )
            conn.execute(
                "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.name, clock.now_ms()),
            )
    except BrokenLinks:
        raise MigrationFailedError(
            f"migration {migration.name} left rows that refer to rows which do not exist "
            f"and was rolled back; {still_at}"
        ) from None
    except sqlite3.Error as exc:
        # SQLite's own message stays attached as the cause, for the developer; it names
        # tables and columns, never what a row holds.
        raise MigrationFailedError(
            f"migration {migration.name} failed ({_error_code(exc)}) "
            f"and was rolled back; {still_at}"
        ) from exc


def _identifier_counters(conn: sqlite3.Connection) -> dict[str, int]:
    """Return the highest identifier issued so far for each AUTOINCREMENT table."""
    if not _table_exists(conn, "sqlite_sequence"):
        return {}
    return dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())


def _a_counter_fell(conn: sqlite3.Connection, before: dict[str, int]) -> bool:
    """Say whether a table that still exists has lost its counter or had it lowered."""
    now = _identifier_counters(conn)
    return any(
        _table_exists(conn, table) and now.get(table, -1) < highest
        for table, highest in before.items()
    )


def _version(conn: sqlite3.Connection) -> int:
    """Read the layout version, checking that ``schema_version`` holds 1, 2, 3, ... with no gap."""
    if not _table_exists(conn, "schema_version"):
        return 0
    count, lowest, highest = conn.execute(
        "SELECT count(*), min(version), max(version) FROM schema_version"
    ).fetchone()
    if count == 0:
        return 0
    if lowest != 1 or highest != count:
        raise MigrationError("the schema_version table does not hold the versions 1, 2, 3, ...")
    return highest


def _recorded_names(conn: sqlite3.Connection) -> dict[int, str]:
    """Return the name under which each migration was applied to this database."""
    return dict(conn.execute("SELECT version, name FROM schema_version").fetchall())


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return found is not None


def _has_tables(conn: sqlite3.Connection) -> bool:
    """Say whether the database holds any table of ours (SQLite's own tables do not count)."""
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
    ).fetchone()
    return found is not None


def _error_code(exc: sqlite3.Error) -> str:
    """Return SQLite's name for the kind of error, e.g. "SQLITE_CONSTRAINT_CHECK"."""
    return getattr(exc, "sqlite_errorname", None) or type(exc).__name__
