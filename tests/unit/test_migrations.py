"""Level A: the migration runner (ARCHITECTURE.md 5.1, "Layout changes").

Most tests use a temporary folder of made-up migrations, so that they test the runner
and not the app's tables. The last section runs the app's own migration files.
"""

import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive.db import Database
from kidschat.archive.migrations import (
    SQL_FOLDER,
    DatabaseTooNewError,
    MigrationError,
    MigrationFailedError,
    MigrationFilesError,
    MigrationOutcome,
    current_version,
    list_migrations,
    migrate,
)
from kidschat.clock import FakeClock, use_clock
from kidschat.logs import capture

pytestmark = pytest.mark.unit

# Three made-up migrations. The third has a trigger, whose body contains semicolons.
MADE_UP = {
    "0001_first.sql": """
        CREATE TABLE pet (
            id   INTEGER PRIMARY KEY,
            name TEXT NOT NULL
        ) STRICT;
    """,
    "0002_second.sql": """
        ALTER TABLE pet ADD COLUMN legs INTEGER NOT NULL DEFAULT 4;
        CREATE TABLE toy (
            id     INTEGER PRIMARY KEY,
            pet_id INTEGER NOT NULL REFERENCES pet (id) ON DELETE CASCADE
        ) STRICT;
    """,
    "0003_third.sql": """
        CREATE INDEX toy_by_pet ON toy (pet_id);
        CREATE TABLE tally (toys INTEGER NOT NULL) STRICT;
        INSERT INTO tally (toys) VALUES (0);
        CREATE TRIGGER toy_counted AFTER INSERT ON toy
        BEGIN
            UPDATE tally SET toys = toys + 1;
            SELECT 1;
        END;
    """,
}
NEWEST = len(MADE_UP)
NAMES = tuple(name.removesuffix(".sql") for name in MADE_UP)

START_MS = 1_800_000_000_000


def make_folder(parent: Path, files: dict[str, str], name: str = "sql") -> Path:
    folder = parent / name
    folder.mkdir()
    for file_name, sql in files.items():
        (folder / file_name).write_text(sql, encoding="utf-8")
    return folder


def first(count: int) -> dict[str, str]:
    """The first ``count`` made-up migrations."""
    return dict(list(MADE_UP.items())[:count])


def layout(db: Database) -> list[tuple[str, ...]]:
    """Everything SQLite knows about the tables, indexes and triggers, for comparing."""
    with db.read() as conn:
        return conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()


def version_rows(db: Database) -> list[tuple[int, str, int]]:
    with db.read() as conn:
        return conn.execute(
            "SELECT version, name, applied_at FROM schema_version ORDER BY version"
        ).fetchall()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "test.db") as database:
        yield database


@pytest.fixture
def clock() -> Iterator[FakeClock]:
    with use_clock(FakeClock(START_MS)) as fake:
        yield fake


class Hook:
    """Stands in for the backup snapshot: it records each call and the version it found."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.calls: list[tuple[Path, int, int]] = []
        self.versions_seen: list[int] = []

    def __call__(self, path: Path, from_version: int, to_version: int) -> None:
        self.calls.append((path, from_version, to_version))
        self.versions_seen.append(current_version(self.db))


# --- Applying --------------------------------------------------------------------------


def test_migrations_apply_from_empty(tmp_path: Path, db: Database, clock: FakeClock) -> None:
    folder = make_folder(tmp_path, MADE_UP)
    assert current_version(db) == 0

    outcome = migrate(db, folder)

    assert outcome == MigrationOutcome(from_version=0, to_version=NEWEST, applied=NAMES)
    assert current_version(db) == NEWEST
    assert version_rows(db) == [(n, NAMES[n - 1], START_MS) for n in (1, 2, 3)]
    with db.write() as conn:
        conn.execute("INSERT INTO pet (id, name) VALUES (1, 'made-up pet')")
        conn.execute("INSERT INTO toy (pet_id) VALUES (1)")
    with db.read() as conn:
        assert conn.execute("SELECT legs FROM pet").fetchall() == [(4,)]
        assert conn.execute("SELECT toys FROM tally").fetchall() == [(1,)]  # the trigger ran


@pytest.mark.parametrize("earlier", range(NEWEST + 1))
def test_migrations_apply_from_each_earlier_version(
    tmp_path: Path, db: Database, clock: FakeClock, earlier: int
) -> None:
    # The layout a brand-new database gets, to compare with.
    all_of_them = make_folder(tmp_path, MADE_UP)
    with Database(tmp_path / "fresh.db") as fresh:
        migrate(fresh, all_of_them)
        wanted = layout(fresh)

    # A database as an earlier release left it, with a row in it if it has the table yet.
    migrate(db, make_folder(tmp_path, first(earlier), name="earlier"))
    assert current_version(db) == earlier
    if earlier >= 1:
        with db.write() as conn:
            conn.execute("INSERT INTO pet (id, name) VALUES (1, 'made-up pet')")

    clock.advance(60_000)
    outcome = migrate(db, all_of_them)

    assert outcome == MigrationOutcome(earlier, NEWEST, NAMES[earlier:])
    assert current_version(db) == NEWEST
    assert layout(db) == wanted
    times = [START_MS] * earlier + [START_MS + 60_000] * (NEWEST - earlier)
    assert version_rows(db) == [(n, NAMES[n - 1], times[n - 1]) for n in (1, 2, 3)]
    if earlier >= 1:
        with db.read() as conn:  # the row is still there, with the new column filled in
            assert conn.execute("SELECT name, legs FROM pet").fetchall() == [("made-up pet", 4)]


def test_running_again_changes_nothing(tmp_path: Path, db: Database, clock: FakeClock) -> None:
    folder = make_folder(tmp_path, MADE_UP)
    migrate(db, folder)
    before = (layout(db), version_rows(db))
    clock.advance(60_000)

    outcome = migrate(db, folder)

    assert outcome == MigrationOutcome(NEWEST, NEWEST, ())
    assert (layout(db), version_rows(db)) == before


def test_an_empty_folder_leaves_an_empty_database_alone(tmp_path: Path, db: Database) -> None:
    outcome = migrate(db, make_folder(tmp_path, {}))
    assert outcome == MigrationOutcome(0, 0, ())
    assert layout(db) == []


def test_the_version_table_is_strict_and_survives_reopening(tmp_path: Path, db: Database) -> None:
    migrate(db, make_folder(tmp_path, MADE_UP))
    with db.read() as conn:
        strict = conn.execute(
            "SELECT strict FROM pragma_table_list WHERE name = 'schema_version'"
        ).fetchone()[0]
    assert strict == 1
    with Database(db.path) as again:
        assert current_version(again) == NEWEST


def test_each_applied_migration_is_logged_by_number_and_name_only(
    tmp_path: Path, db: Database
) -> None:
    with capture() as records:
        migrate(db, make_folder(tmp_path, MADE_UP))
    assert [(r["event"], r["fields"]) for r in records] == [
        ("migration_applied", {"version": n, "name": NAMES[n - 1]}) for n in (1, 2, 3)
    ]


# --- The hook for the backup snapshot --------------------------------------------------


def test_the_hook_is_not_called_for_a_brand_new_database(tmp_path: Path, db: Database) -> None:
    hook = Hook(db)
    migrate(db, make_folder(tmp_path, MADE_UP), before_migrate=hook)
    assert hook.calls == []
    assert current_version(db) == NEWEST


def test_the_hook_is_not_called_when_nothing_is_pending(tmp_path: Path, db: Database) -> None:
    folder = make_folder(tmp_path, MADE_UP)
    migrate(db, folder)
    hook = Hook(db)
    migrate(db, folder, before_migrate=hook)
    assert hook.calls == []


@pytest.mark.parametrize("earlier", [1, 2])
def test_the_hook_is_called_once_before_anything_is_applied(
    tmp_path: Path, db: Database, earlier: int
) -> None:
    migrate(db, make_folder(tmp_path, first(earlier), name="earlier"))
    hook = Hook(db)

    migrate(db, make_folder(tmp_path, MADE_UP), before_migrate=hook)

    assert hook.calls == [(db.path, earlier, NEWEST)]
    assert hook.versions_seen == [earlier]  # nothing had been applied when it ran
    assert current_version(db) == NEWEST


def test_the_hook_is_called_for_a_database_with_tables_but_no_version(
    tmp_path: Path, db: Database
) -> None:
    with db.write() as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY) STRICT")
    hook = Hook(db)
    migrate(db, make_folder(tmp_path, MADE_UP), before_migrate=hook)
    assert hook.calls == [(db.path, 0, NEWEST)]


def test_if_the_hook_fails_nothing_is_applied(tmp_path: Path, db: Database) -> None:
    migrate(db, make_folder(tmp_path, first(1), name="earlier"))
    before = layout(db)

    def failing_hook(path: Path, from_version: int, to_version: int) -> None:
        raise RuntimeError("made-up snapshot failure")

    with pytest.raises(RuntimeError, match="made-up snapshot failure"):
        migrate(db, make_folder(tmp_path, MADE_UP), before_migrate=failing_hook)
    assert current_version(db) == 1
    assert layout(db) == before


# --- A migration that fails ------------------------------------------------------------

FAKE_VALUE = "FAKE-VALUE-zq7"

FAILING = {
    "a statement SQLite refuses": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        INSERT INTO pet (id, name) VALUES (51, NULL);
    """,
    "a table that is not there": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        INSERT INTO no_such_table (id) VALUES (1);
    """,
    "a mistake in the SQL": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        CREATE TABEL wrong '{FAKE_VALUE}';
    """,
    "its own COMMIT": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        COMMIT;
        CREATE TABLE more (id INTEGER PRIMARY KEY) STRICT;
    """,
    "its own ROLLBACK": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        ROLLBACK;
    """,
    "its own BEGIN": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        BEGIN;
    """,
    "its own END in another spelling": f"""
        CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        /* a comment */ eNd /* another */ ;
    """,
    "secure-delete switched off": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        PRAGMA secure_delete = OFF;
    """,
    "the write-ahead log switched off": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        PRAGMA journal_mode = DELETE;
    """,
    "foreign keys switched by the file itself": f"""
        PRAGMA foreign_keys = ON;
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
    """,
    "another database file attached": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        ATTACH DATABASE 'fake-other.db' AS other;
    """,
    "a row that refers to nothing": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        INSERT INTO toy (id, pet_id) VALUES (1, 999);
    """,
    "its own row in schema_version": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        INSERT INTO schema_version (version, name, applied_at) VALUES (3, '0003_broken', 0);
    """,
    "a later row in schema_version": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        INSERT INTO schema_version (version, name, applied_at) VALUES (4, '0004_never', 0);
    """,
    "schema_version emptied": f"""
        INSERT INTO pet (id, name) VALUES (50, '{FAKE_VALUE}');
        DELETE FROM schema_version;
    """,
}


def assert_writer_is_as_the_layer_left_it(db: Database) -> None:
    """After a migration, failed or not: settings in force, and no way to change them."""
    with db.write() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("SAVEPOINT probe")  # BEGIN and COMMIT work again for the layer itself
        conn.execute("RELEASE probe")


@pytest.mark.parametrize("case", FAILING)
def test_a_failing_migration_rolls_back_completely_and_is_named(
    tmp_path: Path, db: Database, case: str
) -> None:
    good = make_folder(tmp_path, first(2), name="good")
    migrate(db, good)
    before = (layout(db), version_rows(db))
    files = first(2) | {"0003_broken.sql": FAILING[case], "0004_never.sql": "SELECT 1;"}
    folder = make_folder(tmp_path, files)

    with capture() as records, pytest.raises(MigrationFailedError) as caught:
        migrate(db, folder)

    message = str(caught.value)
    assert "0003_broken" in message
    assert "rolled back" in message
    assert "still at version 2" in message
    assert FAKE_VALUE not in message  # the error never carries SQL text or values
    assert "INSERT" not in message
    assert records == []
    # Nothing of the failed migration remains, and the one after it was not tried.
    assert (layout(db), version_rows(db)) == before
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM pet").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM toy").fetchone()[0] == 0
    assert_writer_is_as_the_layer_left_it(db)
    assert not (tmp_path / "fake-other.db").exists()
    assert not Path("fake-other.db").exists()
    # The writer is free again: once the file is put right, the same call succeeds.
    (folder / "0003_broken.sql").write_text("SELECT 1;", encoding="utf-8")
    assert migrate(db, folder).applied == ("0003_broken", "0004_never")


def test_the_version_row_is_written_in_the_same_transaction_as_the_migration(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If recording the version fails, nothing of the migration may remain."""
    migrate(db, make_folder(tmp_path, first(1), name="earlier"))
    before = (layout(db), version_rows(db))

    def broken_clock() -> int:
        raise RuntimeError("made-up clock failure")

    monkeypatch.setattr("kidschat.clock.now_ms", broken_clock)
    with pytest.raises(RuntimeError, match="made-up clock failure"):
        migrate(db, make_folder(tmp_path, MADE_UP))
    monkeypatch.undo()

    assert (layout(db), version_rows(db)) == before  # no toy table, no new column
    assert current_version(db) == 1
    assert_writer_is_as_the_layer_left_it(db)
    assert migrate(db, tmp_path / "sql").applied == NAMES[1:]


def test_foreign_keys_are_enforced_again_after_migrating(tmp_path: Path, db: Database) -> None:
    migrate(db, make_folder(tmp_path, MADE_UP))
    assert_writer_is_as_the_layer_left_it(db)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        with db.write() as conn:
            conn.execute("INSERT INTO toy (pet_id) VALUES (999)")


def test_migrations_before_the_failing_one_stay_applied(tmp_path: Path, db: Database) -> None:
    files = first(2) | {"0003_broken.sql": FAILING["a table that is not there"]}
    with pytest.raises(MigrationFailedError, match="0003_broken"):
        migrate(db, make_folder(tmp_path, files))
    assert current_version(db) == 2
    assert [row[1] for row in version_rows(db)] == ["0001_first", "0002_second"]


def test_a_failure_in_the_very_first_migration_leaves_the_database_empty(
    tmp_path: Path, db: Database
) -> None:
    folder = make_folder(tmp_path, {"0001_broken.sql": "CREATE TABLE a (id INTEGER); NONSENSE;"})
    with pytest.raises(MigrationFailedError, match="0001_broken"):
        migrate(db, folder)
    assert layout(db) == []  # not even the version table
    assert current_version(db) == 0


# --- Rebuilding a table that other tables refer to ----------------------------------------

# SQLite cannot change a column or a CHECK in place: the table is rebuilt. The owner table
# has identifiers that are never reused, and the thing table refers to it.
BEFORE_REBUILD = {
    "0001_first.sql": """
        CREATE TABLE owner (
            id   INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL
        ) STRICT;
        CREATE TABLE thing (
            id       INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owner (id) ON DELETE CASCADE
        ) STRICT;
        CREATE INDEX thing_by_owner ON thing (owner_id);
    """,
}
# The rebuild as the runner's rules describe it. {rows} and {counter} are filled in below.
REBUILD = """
    CREATE TABLE owner_new (
        id   INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL CHECK (length(name) <= 40)
    ) STRICT;
    INSERT INTO owner_new (id, name) SELECT id, name FROM owner {rows};
    {counter}
    DROP TABLE owner;
    ALTER TABLE owner_new RENAME TO owner;
"""
KEEP_THE_COUNTER = """
    DELETE FROM sqlite_sequence WHERE name = 'owner_new';
    INSERT INTO sqlite_sequence (name, seq)
        SELECT 'owner_new', seq FROM sqlite_sequence WHERE name = 'owner';
"""


def database_with_owners_and_things(tmp_path: Path, db: Database) -> None:
    """Owners 1 and 2 with three things between them; owner 3 was made and deleted."""
    migrate(db, make_folder(tmp_path, BEFORE_REBUILD, name="before"))
    with db.write() as conn:
        for name in ("made-up one", "made-up two", "made-up three"):
            conn.execute("INSERT INTO owner (name) VALUES (?)", (name,))
        conn.execute("INSERT INTO thing (id, owner_id) VALUES (10, 1), (11, 1), (12, 2)")
    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM owner WHERE id = 3")


def owners_and_things(db: Database) -> tuple[list[tuple[int, str]], list[tuple[int, int]]]:
    with db.read() as conn:
        return (
            conn.execute("SELECT id, name FROM owner ORDER BY id").fetchall(),
            conn.execute("SELECT id, owner_id FROM thing ORDER BY id").fetchall(),
        )


def test_a_migration_can_rebuild_a_table_that_others_refer_to_and_every_row_is_kept(
    tmp_path: Path, db: Database
) -> None:
    database_with_owners_and_things(tmp_path, db)
    rows_before = owners_and_things(db)
    assert rows_before == (
        [(1, "made-up one"), (2, "made-up two")],
        [(10, 1), (11, 1), (12, 2)],
    )
    rebuild = REBUILD.format(rows="", counter=KEEP_THE_COUNTER)
    folder = make_folder(tmp_path, BEFORE_REBUILD | {"0002_rebuild.sql": rebuild})

    outcome = migrate(db, folder)

    assert outcome.applied == ("0002_rebuild",)
    assert owners_and_things(db) == rows_before  # dropping the old table deleted nothing
    assert_writer_is_as_the_layer_left_it(db)
    with db.write() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # The new rule is in force, and the link from thing to owner still works both ways.
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            conn.execute("INSERT INTO owner (name) VALUES (?)", ("x" * 41,))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            conn.execute("INSERT INTO thing (id, owner_id) VALUES (13, 999)")
        # The number of the deleted owner is not issued again.
        new_owner = conn.execute("INSERT INTO owner (name) VALUES ('made-up four')").lastrowid
        assert new_owner == 4
        conn.execute("DELETE FROM owner WHERE id = 1")
        assert conn.execute("SELECT id FROM thing").fetchall() == [(12,)]


def test_a_rebuild_that_leaves_rows_referring_to_nothing_is_rolled_back(
    tmp_path: Path, db: Database
) -> None:
    database_with_owners_and_things(tmp_path, db)
    before = (layout(db), version_rows(db), owners_and_things(db))
    rebuild = REBUILD.format(rows="WHERE id = 1", counter=KEEP_THE_COUNTER)  # owner 2 is lost
    folder = make_folder(tmp_path, BEFORE_REBUILD | {"0002_rebuild.sql": rebuild})

    with pytest.raises(MigrationFailedError) as caught:
        migrate(db, folder)

    message = str(caught.value)
    assert "0002_rebuild" in message
    assert "refer to rows which do not exist" in message
    assert "rolled back" in message
    assert "made-up" not in message
    assert (layout(db), version_rows(db), owners_and_things(db)) == before
    assert_writer_is_as_the_layer_left_it(db)


def test_a_rebuild_that_loses_the_identifier_counter_is_rolled_back(
    tmp_path: Path, db: Database
) -> None:
    """Otherwise the next owner would get the number 3, which a deleted owner once had (5.1)."""
    database_with_owners_and_things(tmp_path, db)
    before = (layout(db), version_rows(db), owners_and_things(db))
    rebuild = REBUILD.format(rows="", counter="")
    folder = make_folder(tmp_path, BEFORE_REBUILD | {"0002_rebuild.sql": rebuild})

    with pytest.raises(MigrationFailedError, match="0002_rebuild.*identifier counter"):
        migrate(db, folder)

    assert (layout(db), version_rows(db), owners_and_things(db)) == before
    with db.write() as conn:
        assert conn.execute("INSERT INTO owner (name) VALUES ('made-up four')").lastrowid == 4


def test_a_migration_may_drop_a_numbered_table_for_good(tmp_path: Path, db: Database) -> None:
    database_with_owners_and_things(tmp_path, db)
    drop = "DROP TABLE thing; DROP TABLE owner;"
    migrate(db, make_folder(tmp_path, BEFORE_REBUILD | {"0002_drop.sql": drop}))
    assert current_version(db) == 2


# --- Databases and folders that are refused ---------------------------------------------


def test_a_released_migration_that_has_been_renamed_is_refused(
    tmp_path: Path, db: Database
) -> None:
    folder = make_folder(tmp_path, first(2))
    migrate(db, folder)
    before = (layout(db), version_rows(db))
    (folder / "0002_second.sql").rename(folder / "0002_other.sql")
    hook = Hook(db)

    # Refused when nothing is pending ...
    with pytest.raises(MigrationFilesError, match="0002.*0002_other.*must not be renamed"):
        migrate(db, folder, before_migrate=hook)
    # ... and when something is: the new migration is not applied on top of a different past.
    (folder / "0003_third.sql").write_text(MADE_UP["0003_third.sql"], encoding="utf-8")
    with pytest.raises(MigrationFilesError, match="must not be renamed") as caught:
        migrate(db, folder, before_migrate=hook)

    assert "0002_second" not in str(caught.value)  # what the database holds is not quoted
    assert hook.calls == []
    assert (layout(db), version_rows(db)) == before
    # With the name put back, all is well.
    (folder / "0002_other.sql").rename(folder / "0002_second.sql")
    assert migrate(db, folder).applied == ("0003_third",)


def test_a_database_from_a_newer_release_is_refused_and_left_alone(
    tmp_path: Path, db: Database
) -> None:
    migrate(db, make_folder(tmp_path, MADE_UP))
    before = (layout(db), version_rows(db))
    hook = Hook(db)
    older_release = make_folder(tmp_path, first(2), name="older")

    with pytest.raises(DatabaseTooNewError, match="made by a newer release") as caught:
        migrate(db, older_release, before_migrate=hook)

    assert "version 3" in str(caught.value)
    assert "version 2" in str(caught.value)
    assert isinstance(caught.value, MigrationError)
    assert hook.calls == []
    assert (layout(db), version_rows(db)) == before


@pytest.mark.parametrize(
    ("file_names", "complaint"),
    [
        (["0001_a.sql", "0003_c.sql"], "0002 is missing"),
        (["0002_b.sql", "0003_c.sql"], "0001 is missing"),
        (["0000_zero.sql", "0001_a.sql"], "start at 0001"),
        (["0001_a.sql", "0002_b.sql", "0002_c.sql"], "two migration files have the number 0002"),
        (["0001_a.sql", "2_b.sql"], "'2_b.sql' is not named like"),
        (["0001_a.sql", "00002_b.sql"], "is not named like"),
        (["0001_a.sql", "0002-b.sql"], "is not named like"),
        (["0001_a.sql", "0002_Capital.sql"], "is not named like"),
        (["0001_a.sql", "0002_.sql"], "is not named like"),
        (["0001_a.sql", "notes.sql"], "is not named like"),
    ],
)
def test_wrongly_numbered_or_named_files_are_refused_and_nothing_is_applied(
    tmp_path: Path, db: Database, file_names: list[str], complaint: str
) -> None:
    folder = make_folder(tmp_path, {name: "SELECT 1;" for name in file_names})
    with pytest.raises(MigrationFilesError, match=complaint):
        list_migrations(folder)
    with pytest.raises(MigrationFilesError, match=complaint):
        migrate(db, folder)
    assert layout(db) == []


def test_files_are_ordered_by_number_and_other_files_are_ignored(tmp_path: Path) -> None:
    files = {name: "SELECT 1;" for name in ("0002_b.sql", "0001_z.sql", "0003_a.sql")}
    folder = make_folder(tmp_path, files | {"README.txt": "not a migration"})
    (folder / "__pycache__").mkdir()
    found = list_migrations(folder)
    assert [(m.version, m.name) for m in found] == [(1, "0001_z"), (2, "0002_b"), (3, "0003_a")]
    assert [m.path for m in found] == [folder / f"{m.name}.sql" for m in found]


def test_a_damaged_version_table_is_refused(tmp_path: Path, db: Database) -> None:
    folder = make_folder(tmp_path, MADE_UP)
    migrate(db, folder)
    with db.write() as conn:
        conn.execute("DELETE FROM schema_version WHERE version = 2")
    with pytest.raises(MigrationError, match="schema_version"):
        current_version(db)
    with pytest.raises(MigrationError, match="schema_version"):
        migrate(db, folder)


def test_an_emptied_version_table_counts_as_version_zero(tmp_path: Path, db: Database) -> None:
    migrate(db, make_folder(tmp_path, first(1)))
    with db.write() as conn:
        conn.execute("DELETE FROM schema_version")
    assert current_version(db) == 0


def test_a_migration_cannot_be_applied_twice(tmp_path: Path, db: Database) -> None:
    """The version number is the table's key, so SQLite itself refuses a second row."""
    migrate(db, make_folder(tmp_path, first(1)))
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("INSERT INTO schema_version (version, name, applied_at) VALUES (1, 'x', 0)")


# --- The app's own migration files -----------------------------------------------------


def test_the_apps_migration_files_are_well_numbered() -> None:
    found = list_migrations()
    assert found == list_migrations(SQL_FOLDER)
    assert [m.version for m in found] == list(range(1, len(found) + 1))
    assert found, "the app has at least its first migration"


def test_the_apps_migrations_apply_from_empty_and_from_each_earlier_version(
    tmp_path: Path,
) -> None:
    """No chat text is needed: every step runs on a database that holds no rows at all."""
    found = list_migrations()
    with Database(tmp_path / "fresh.db") as fresh:
        outcome = migrate(fresh)
        assert outcome.applied == tuple(m.name for m in found)
        assert current_version(fresh) == len(found)
        wanted = layout(fresh)
        assert migrate(fresh).applied == ()

    for earlier in range(1, len(found)):
        folder = tmp_path / f"up-to-{earlier}"
        folder.mkdir()
        for migration in found[:earlier]:
            shutil.copy(migration.path, folder / migration.path.name)
        with Database(tmp_path / f"from-{earlier}.db") as old:
            migrate(old, folder)
            assert current_version(old) == earlier
            calls: list[tuple[Path, int, int]] = []
            migrate(old, before_migrate=lambda *args: calls.append(args))  # noqa: B023
            assert calls == [(old.path, earlier, len(found))]
            assert current_version(old) == len(found)
            assert layout(old) == wanted
