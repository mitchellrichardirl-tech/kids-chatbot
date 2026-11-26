"""Level A: the database layer (ARCHITECTURE.md 5.1, "Database settings"; 5.6; 7.8 "Deletion")."""

import asyncio
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

import kidschat
from kidschat.archive import db as db_module
from kidschat.archive.db import (
    BUSY_TIMEOUT_MS,
    FILE_MODE,
    Database,
    DatabaseClosed,
    NestedWrite,
    SettingNotApplied,
    connect,
    open_readonly,
)
from kidschat.logs import capture

pytestmark = pytest.mark.unit

# Obviously made-up content. It is long and unusual enough not to occur in a file by chance.
MARKER = b"FAKE-MARKER-zq7-not-real-text-zq7"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "test.db") as database:
        with database.write() as conn:
            conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, body BLOB NOT NULL) STRICT")
        yield database


@pytest.fixture
def short_wait(monkeypatch: pytest.MonkeyPatch) -> int:
    """Make the busy timeout 300 ms for connections opened in this test, and return it.

    For tests in which something has to wait the timeout out: they must not take five seconds.
    """
    monkeypatch.setattr(db_module, "BUSY_TIMEOUT_MS", 300)
    return 300


@pytest.fixture
def quick_db(tmp_path: Path, short_wait: int) -> Iterator[Database]:
    """As ``db``, but with the short busy timeout."""
    with Database(tmp_path / "quick.db") as database:
        with database.write() as conn:
            conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, body BLOB NOT NULL) STRICT")
        yield database


def settings_of(conn: sqlite3.Connection) -> dict[str, object]:
    """Ask SQLite itself which settings are in force on a connection."""
    names = (
        "foreign_keys",
        "secure_delete",
        "synchronous",
        "journal_mode",
        "busy_timeout",
        "query_only",
    )
    return {name: conn.execute(f"PRAGMA {name}").fetchone()[0] for name in names}


def expected_settings(*, query_only: bool) -> dict[str, object]:
    return {
        "foreign_keys": 1,
        "secure_delete": 1,
        "synchronous": 2,  # FULL
        "journal_mode": "wal",
        "busy_timeout": 5000,
        "query_only": 1 if query_only else 0,
    }


def log_file(path: Path) -> Path:
    """The write-ahead log that SQLite keeps beside a database file."""
    return path.with_name(path.name + "-wal")


def content(path: Path) -> bytes:
    return path.read_bytes() if path.exists() else b""


def count_items(database: Database) -> int:
    with database.read() as conn:
        return conn.execute("SELECT count(*) FROM item").fetchone()[0]


# --- The settings ----------------------------------------------------------------------


def test_the_busy_timeout_is_five_seconds() -> None:
    assert BUSY_TIMEOUT_MS == 5000


def test_the_writer_has_every_setting(db: Database) -> None:
    with db.write() as conn:
        assert settings_of(conn) == expected_settings(query_only=False)


def test_a_reader_has_every_setting_and_cannot_write(db: Database) -> None:
    with db.read() as conn:
        assert settings_of(conn) == expected_settings(query_only=True)


def test_every_reader_has_the_settings_not_only_the_first(db: Database) -> None:
    for _ in range(3):
        with db.read() as conn:
            assert settings_of(conn) == expected_settings(query_only=True)


def test_a_second_database_on_the_same_file_has_every_setting(db: Database) -> None:
    with Database(db.path) as second:
        with second.write() as conn:
            assert settings_of(conn) == expected_settings(query_only=False)
        with second.read() as conn:
            assert settings_of(conn) == expected_settings(query_only=True)


def test_the_connection_function_applies_every_setting(tmp_path: Path) -> None:
    conn = connect(tmp_path / "plain.db")
    try:
        assert settings_of(conn) == expected_settings(query_only=False)
    finally:
        conn.close()


def test_the_read_only_opener_has_every_setting(db: Database) -> None:
    conn = open_readonly(db.path)
    try:
        assert settings_of(conn) == expected_settings(query_only=True)
    finally:
        conn.close()


def test_the_settings_do_not_depend_on_how_sqlite_was_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some builds of SQLite turn secure-delete on by themselves. The layer must not rely on it."""
    real_connect = sqlite3.connect

    def connect_with_everything_off(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[call-overload]
        for name in ("foreign_keys", "secure_delete", "synchronous", "busy_timeout"):
            conn.execute(f"PRAGMA {name} = 0")
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect_with_everything_off)
    with Database(tmp_path / "test.db") as database:
        with database.write() as conn:
            assert settings_of(conn) == expected_settings(query_only=False)
        with database.read() as conn:
            assert settings_of(conn) == expected_settings(query_only=True)
        conn = open_readonly(database.path)
        try:
            assert settings_of(conn) == expected_settings(query_only=True)
        finally:
            conn.close()


def test_foreign_keys_are_really_enforced(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "CREATE TABLE part (id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL "
            "REFERENCES item (id)) STRICT"
        )
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("INSERT INTO part (item_id) VALUES (999)")


def test_a_setting_that_does_not_take_is_an_error_and_no_connection_is_handed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pretend SQLite should report a value for the write-ahead log that it never will.
    real_settings = db_module._settings

    def wrong_settings(*, read_only: bool) -> list[tuple[str, str, object]]:
        return [
            (name, value, "never" if name == "journal_mode" else expected)
            for name, value, expected in real_settings(read_only=read_only)
        ]

    monkeypatch.setattr(db_module, "_settings", wrong_settings)
    with pytest.raises(SettingNotApplied, match="journal_mode"):
        connect(tmp_path / "plain.db")
    with pytest.raises(SettingNotApplied):
        Database(tmp_path / "plain.db")


def test_only_the_database_module_opens_connections() -> None:
    """5.1: one function opens every connection. No other module may open one itself."""
    opens_a_connection = re.compile(
        r"sqlite3\s*\.\s*connect"  # the plain call
        r"|sqlite3\s*\.\s*Connection\s*\("  # the class called directly
        r"|from\s+sqlite3\s+import[^\n]*\b(connect|Connection)\b"  # either imported by name
        r"|import\s+sqlite3\s+as"  # the module under another name
        r"|\b_sqlite3\b|\bapsw\b|\baiosqlite\b"  # other ways into SQLite
    )
    for line in (
        "conn = sqlite3.connect(path)",
        "conn = sqlite3.Connection(path)",
        "from sqlite3 import Row, connect",
        "from sqlite3 import Connection",
        "import aiosqlite",
        "from aiosqlite import connect",
    ):
        assert opens_a_connection.search(line), line
    assert not opens_a_connection.search("import sqlite3\nconn: sqlite3.Connection | None")
    package = Path(kidschat.__file__).parent
    allowed = package / "archive" / "db.py"
    modules = sorted(package.rglob("*.py"))
    assert allowed in modules
    offenders = [
        str(module.relative_to(package))
        for module in modules
        if module != allowed and opens_a_connection.search(module.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    # And the database module itself opens connections in exactly one place.
    assert len(re.findall(r"sqlite3\.connect\(", allowed.read_text(encoding="utf-8"))) == 1
    assert "sqlite3.Connection(" not in allowed.read_text(encoding="utf-8")


def test_only_the_migration_runner_switches_foreign_keys_off() -> None:
    """``write_for_migration()`` is the one place that lifts a setting, and it has one caller."""
    package = Path(kidschat.__file__).parent
    callers = [
        str(module.relative_to(package))
        for module in sorted(package.rglob("*.py"))
        if "write_for_migration(" in module.read_text(encoding="utf-8")
    ]
    assert callers == ["archive/db.py", "archive/migrations/__init__.py"]


# --- The settings cannot be undone afterwards ------------------------------------------

SETTING_CHANGES = [
    "PRAGMA foreign_keys = OFF",
    "PRAGMA foreign_keys(0)",
    "PRAGMA FOREIGN_KEYS = off",
    "PRAGMA main.foreign_keys = OFF",
    "PRAGMA secure_delete = OFF",
    "PRAGMA secure_delete = FAST",
    "PRAGMA synchronous = OFF",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA journal_mode = DELETE",
    "PRAGMA journal_mode = MEMORY",
    "PRAGMA busy_timeout = 0",
    "PRAGMA query_only = ON",
    "PRAGMA query_only = OFF",
    "PRAGMA writable_schema = ON",
    "PRAGMA ignore_check_constraints = ON",
    "PRAGMA defer_foreign_keys = ON",
    "PRAGMA recursive_triggers = ON",
    "PRAGMA locking_mode = EXCLUSIVE",
    "PRAGMA wal_autocheckpoint = 0",
    "PRAGMA journal_size_limit = 0",
    "PRAGMA trusted_schema = ON",
    "PRAGMA schema_version = 99",
    "PRAGMA user_version = 99",
    "PRAGMA some_setting_of_a_future_sqlite = 1",
]
ALLOWED_PRAGMAS = [
    "PRAGMA foreign_keys",
    "PRAGMA secure_delete",
    "PRAGMA journal_mode",
    "PRAGMA table_info(item)",
    "PRAGMA table_xinfo(item)",
    "PRAGMA table_list",
    "PRAGMA index_list(item)",
    "PRAGMA foreign_key_list(item)",
    "PRAGMA foreign_key_check",
    "PRAGMA foreign_key_check(item)",
    "PRAGMA integrity_check",
    "PRAGMA integrity_check(5)",
    "PRAGMA quick_check",
    "SELECT name FROM pragma_table_info('item')",
    "SELECT name FROM pragma_table_list WHERE schema = 'main'",
]


@pytest.mark.parametrize("statement", SETTING_CHANGES)
def test_no_connection_lets_a_setting_be_changed_after_it_is_handed_out(
    db: Database, statement: str
) -> None:
    with db.write() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute(statement)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.executescript(f"SELECT 1; {statement};")
        assert settings_of(conn) == expected_settings(query_only=False)
    with db.read() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute(statement)
        assert settings_of(conn) == expected_settings(query_only=True)
    for conn in (connect(db.path), open_readonly(db.path)):
        try:
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                conn.execute(statement)
        finally:
            conn.close()
    # The setting is still in force on the writer in a later block, too.
    with db.write() as conn:
        assert settings_of(conn) == expected_settings(query_only=False)


def test_a_reader_cannot_be_turned_into_a_writer(db: Database) -> None:
    with db.read() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("PRAGMA query_only = OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
        # Even with both refusals lifted by hand, the file itself is open read-only.
        conn.set_authorizer(None)
        conn.execute("PRAGMA query_only = OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
    assert count_items(db) == 0


def test_no_connection_can_attach_another_database_file(tmp_path: Path, db: Database) -> None:
    other = tmp_path / "other.db"
    with db.write() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("ATTACH DATABASE ? AS other", (str(other),))
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("ATTACH ':memory:' AS other")
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("DETACH DATABASE main")
    with db.read() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("ATTACH DATABASE ? AS other", (str(other),))
    assert not other.exists()


@pytest.mark.parametrize("statement", ALLOWED_PRAGMAS)
def test_statements_that_only_look_things_up_are_still_allowed(
    db: Database, statement: str
) -> None:
    with db.write() as conn:
        conn.execute(statement).fetchall()
    with db.read() as conn:
        conn.execute(statement).fetchall()


def test_moving_the_log_into_the_file_by_hand_is_still_allowed(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
    conn = connect(db.path)
    try:
        assert conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[0] == 0
        assert conn.execute("PRAGMA wal_checkpoint").fetchone()[0] == 0
    finally:
        conn.close()


# --- The files -------------------------------------------------------------------------


def test_the_database_file_and_its_log_are_for_their_owner_only(tmp_path: Path) -> None:
    """The file holds PIN hashes: only its owner may read it, whatever the machine's default."""
    assert FILE_MODE == 0o600
    path = tmp_path / "test.db"
    previous = os.umask(0)  # the most permissive default: any restriction is then the layer's
    try:
        with Database(path) as database:
            with database.write() as conn:
                conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT")
            with database.read() as conn:
                conn.execute("SELECT count(*) FROM item").fetchone()
            files = sorted(file.name for file in tmp_path.iterdir())
            assert files == ["test.db", "test.db-shm", "test.db-wal"]
            for name in files:
                assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600, name
        # Opening it again changes nothing.
        with Database(path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        os.umask(previous)


# --- Writing ---------------------------------------------------------------------------


def test_a_write_block_commits(db: Database) -> None:
    with db.write() as conn:
        assert conn.in_transaction
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
    assert count_items(db) == 1
    # It is really in the file: a separate Database sees it.
    with Database(db.path) as second:
        assert count_items(second) == 1


def test_a_write_block_is_an_immediate_transaction(db: Database, short_wait: int) -> None:
    """The write lock is taken at BEGIN, before the first statement: another writer is refused."""
    other = connect(db.path)
    try:
        with db.write():
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")  # free again after the block
        other.execute("ROLLBACK")
    finally:
        other.close()


def test_an_exception_in_a_write_block_leaves_nothing_behind(db: Database) -> None:
    with pytest.raises(RuntimeError, match="made-up failure"), db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
        conn.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT")
        raise RuntimeError("made-up failure")
    assert count_items(db) == 0
    with db.read() as conn:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master")]
    assert tables == ["item"]
    # The writer is free and in working order afterwards.
    with db.write() as conn:
        assert conn.in_transaction
        conn.execute("INSERT INTO item (body) VALUES (x'02')")
    assert count_items(db) == 1


def test_a_failing_statement_rolls_the_whole_block_back(db: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
        conn.execute("INSERT INTO item (body) VALUES (NULL)")
    assert count_items(db) == 0


def test_two_threads_writing_at_once_both_succeed_one_after_the_other(db: Database) -> None:
    threads_count, rounds = 4, 10
    inside = 0
    most_inside = 0
    failures: list[BaseException] = []
    start = threading.Barrier(threads_count)

    def work() -> None:
        nonlocal inside, most_inside
        try:
            start.wait(timeout=10)
            for _ in range(rounds):
                with db.write() as conn:
                    inside += 1
                    most_inside = max(most_inside, inside)
                    # Read, wait, write: without the one-writer rule two threads would
                    # read the same count and one insert would be lost or refused.
                    count = conn.execute("SELECT count(*) FROM item").fetchone()[0]
                    time.sleep(0.001)
                    conn.execute("INSERT INTO item (id, body) VALUES (?, x'00')", (count + 1,))
                    inside -= 1
        except BaseException as exc:  # reported by the assertion below
            failures.append(exc)

    threads = [threading.Thread(target=work) for _ in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert failures == []
    assert most_inside == 1
    assert count_items(db) == threads_count * rounds


def test_two_databases_on_one_file_take_turns_to_write(db: Database) -> None:
    """The busy timeout makes a second writer wait instead of failing."""
    holding = threading.Event()
    failures: list[BaseException] = []

    def slow_write() -> None:
        try:
            with db.write() as conn:
                conn.execute("INSERT INTO item (body) VALUES (x'01')")
                holding.set()
                time.sleep(0.2)
        except BaseException as exc:
            failures.append(exc)

    with Database(db.path) as second:
        thread = threading.Thread(target=slow_write)
        thread.start()
        assert holding.wait(timeout=10)
        with second.write() as conn:  # waits for the first to commit
            conn.execute("INSERT INTO item (body) VALUES (x'02')")
        thread.join(timeout=10)
    assert failures == []
    assert count_items(db) == 2


def test_a_block_that_ends_the_transaction_itself_is_an_error(db: Database) -> None:
    with pytest.raises(sqlite3.OperationalError, match="no transaction is active"):
        with db.write() as conn:
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
            conn.execute("COMMIT")  # what a block must never do
    # The writer is free and in working order afterwards.
    with db.write() as conn:
        assert conn.in_transaction
        conn.execute("INSERT INTO item (body) VALUES (x'02')")
    assert count_items(db) == 2


def test_a_writer_that_cannot_get_the_file_in_time_fails_and_can_try_again(
    quick_db: Database,
) -> None:
    db = quick_db
    with Database(db.path) as second:
        with second.write():
            with pytest.raises(sqlite3.OperationalError, match="locked"), db.write():
                pass  # never reached
        with db.write() as conn:
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
    assert count_items(db) == 1


def test_an_interruption_inside_a_write_block_rolls_it_back(db: Database) -> None:
    """Not only ordinary errors: Ctrl-C or a cancelled task must leave nothing half done either."""
    with pytest.raises(KeyboardInterrupt), db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
        raise KeyboardInterrupt
    assert count_items(db) == 0
    with db.write() as conn:
        assert conn.in_transaction
        conn.execute("INSERT INTO item (body) VALUES (x'02')")
    assert count_items(db) == 1


def test_asking_for_the_writer_inside_a_write_block_is_refused_not_left_hanging(
    tmp_path: Path,
) -> None:
    """One thread, inside a write block, opens another, truncates or closes: each would wait
    for itself for ever. The steps run in a thread of their own, so that this test fails
    rather than hangs if one of them does wait."""
    done: list[str] = []

    def steps() -> None:
        database = Database(tmp_path / "test.db")
        with database.write() as conn:
            conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, body BLOB NOT NULL) STRICT")
            for name, call in (
                ("write", lambda: database.write().__enter__()),
                ("migration", lambda: database.write_for_migration().__enter__()),
                ("truncate", database.truncate_log),
                ("close", database.close),
            ):
                try:
                    call()
                except NestedWrite:
                    done.append(f"{name} refused")
            conn.execute("INSERT INTO item (body) VALUES (x'01')")  # the block carries on
        done.append(f"{count_items(database)} row committed")
        database.close()
        done.append("closed")

    thread = threading.Thread(target=steps, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert done == [
        "write refused",
        "migration refused",
        "truncate refused",
        "close refused",
        "1 row committed",
        "closed",
    ]


# --- Reading ---------------------------------------------------------------------------


def test_a_write_inside_a_read_block_fails(db: Database) -> None:
    with db.read() as conn:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM item")
    assert count_items(db) == 0


def test_a_read_runs_alongside_a_write_and_sees_only_what_is_committed(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
        assert count_items(db) == 0  # does not wait for the writer, and does not see its work
    assert count_items(db) == 1


def test_a_read_block_sees_one_moment_in_time(db: Database) -> None:
    with db.read() as reader:
        assert reader.execute("SELECT count(*) FROM item").fetchone()[0] == 0
        with db.write() as conn:
            conn.execute("INSERT INTO item (body) VALUES (x'01')")
        assert reader.execute("SELECT count(*) FROM item").fetchone()[0] == 0
    assert count_items(db) == 1


def test_a_read_block_closes_its_connection(db: Database) -> None:
    with db.read() as conn:
        pass
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")
    with pytest.raises(RuntimeError), db.read() as conn:
        raise RuntimeError("made-up failure")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")


def test_reads_and_writes_work_from_worker_threads(db: Database) -> None:
    """The app calls the layer through asyncio.to_thread, so never from the thread that made it."""
    failures: list[BaseException] = []

    def work(number: int) -> None:
        try:
            with db.write() as conn:
                conn.execute("INSERT INTO item (id, body) VALUES (?, x'00')", (number,))
            with db.read() as conn:
                found = conn.execute("SELECT 1 FROM item WHERE id = ?", (number,)).fetchone()
            assert found is not None
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=work, args=(number,)) for number in range(1, 9)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert failures == []
    assert count_items(db) == 8


async def test_the_layer_works_through_asyncio_to_thread(db: Database) -> None:
    def add() -> None:
        with db.write() as conn:
            conn.execute("INSERT INTO item (body) VALUES (x'01')")

    await asyncio.gather(*(asyncio.to_thread(add) for _ in range(5)))
    assert await asyncio.to_thread(count_items, db) == 5


# --- Closing ---------------------------------------------------------------------------


def test_a_closed_database_refuses_use_and_close_may_be_called_twice(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.db")
    with database.write() as conn:
        conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT")
    database.close()
    database.close()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")
    with pytest.raises(DatabaseClosed), database.write():
        pass
    with pytest.raises(DatabaseClosed), database.read():
        pass
    with pytest.raises(DatabaseClosed):
        database.truncate_log()


def test_leaving_the_with_block_closes_the_database(tmp_path: Path) -> None:
    with Database(tmp_path / "test.db") as database:
        assert database.path == tmp_path / "test.db"
    with pytest.raises(DatabaseClosed), database.read():
        pass


# --- Deletion: nothing lingers in the file or in the write-ahead log -------------------


@pytest.mark.parametrize(
    "body",
    [MARKER, MARKER * 2000],
    ids=["a short value", "a value spread over many pages"],
)
def test_after_a_deletion_the_bytes_are_in_neither_the_file_nor_the_log(
    db: Database, body: bytes
) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (body,))
    # First show that the test can see the bytes at all: they are in the log now.
    assert MARKER in content(log_file(db.path))

    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM item WHERE id = 1")

    assert log_file(db.path).stat().st_size == 0
    assert MARKER not in content(log_file(db.path))
    assert MARKER not in content(db.path)
    assert not db.truncation_owed


@pytest.mark.parametrize(
    "body",
    [MARKER, MARKER * 2000],
    ids=["a short value", "a value spread over many pages"],
)
def test_bytes_already_in_the_database_file_are_overwritten_by_a_deletion(
    db: Database, body: bytes
) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (body,))
        conn.execute("INSERT INTO item (id, body) VALUES (2, x'00')")
    assert db.truncate_log()  # moves the rows out of the log into the database file
    assert MARKER in content(db.path)
    assert MARKER not in content(log_file(db.path))

    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM item WHERE id = 1")

    assert MARKER not in content(db.path)
    assert MARKER not in content(log_file(db.path))
    assert count_items(db) == 1  # the other row is untouched


def test_without_the_truncation_the_log_still_holds_the_deleted_bytes(db: Database) -> None:
    """The control for the tests above: it shows what ``erasing=True`` is for."""
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
    with db.write() as conn:  # a deletion that forgets to say so
        conn.execute("DELETE FROM item WHERE id = 1")
    assert count_items(db) == 0
    assert MARKER in content(log_file(db.path))
    # Truncating by hand then removes them.
    assert db.truncate_log()
    assert MARKER not in content(log_file(db.path))
    assert MARKER not in content(db.path)


def test_without_secure_delete_the_file_still_holds_the_deleted_bytes(db: Database) -> None:
    """The second control: it shows that the secure-delete setting is what clears the file."""
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
        conn.execute("INSERT INTO item (id, body) VALUES (2, x'00')")
    assert db.truncate_log()
    assert db.truncate_log()  # nothing to do the second time, and still fine
    db._writer.set_authorizer(None)  # what nothing in the app does: lift the refusals ...
    db._writer.execute("PRAGMA secure_delete = OFF")  # ... and switch the setting off
    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM item WHERE id = 1")
    assert count_items(db) == 1
    assert MARKER in content(db.path)


def test_a_rolled_back_erasing_block_erases_nothing(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
    with pytest.raises(RuntimeError), db.write(erasing=True) as conn:
        conn.execute("DELETE FROM item WHERE id = 1")
        raise RuntimeError("made-up failure")
    assert count_items(db) == 1


def test_a_truncation_held_up_by_a_read_is_owed_and_done_after_a_later_write(
    quick_db: Database, short_wait: int
) -> None:
    db = quick_db
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
    with capture() as records, db.read() as reader:
        assert reader.execute("SELECT count(*) FROM item").fetchone()[0] == 1
        started = time.monotonic()
        with db.write(erasing=True) as conn:
            conn.execute("DELETE FROM item WHERE id = 1")
        first_attempt = time.monotonic() - started
        # The deletion stands and the truncation is owed. The first attempt waited for
        # the read, for the length of the busy timeout.
        assert count_items(db) == 0
        assert db.truncation_owed
        assert first_attempt >= short_wait / 1000 * 0.9
        assert MARKER in content(log_file(db.path))

        # Later writes try again but never wait: five of them take less than one wait
        # (if each waited, they would take five times the busy timeout).
        started = time.monotonic()
        for _ in range(5):
            with db.write() as conn:
                conn.execute("INSERT INTO item (body) VALUES (x'00')")
        assert time.monotonic() - started < short_wait / 1000
        assert db.truncation_owed
        with db.write() as conn:  # and the busy timeout is back in force afterwards
            assert settings_of(conn)["busy_timeout"] == short_wait
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                conn.execute("PRAGMA busy_timeout = 0")
    # The log says so once, without any text, not once for every retry.
    assert [(r["level"], r["event"], r["fields"]) for r in records] == [
        ("warning", "wal_truncation_deferred", {})
    ]
    # The read has ended. The next write of any kind settles what is owed.
    with db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'00')")
    assert not db.truncation_owed
    assert log_file(db.path).stat().st_size == 0
    assert MARKER not in content(db.path)


def test_opening_the_database_truncates_a_log_left_by_a_process_that_died(
    tmp_path: Path, db: Database
) -> None:
    """What is owed is only remembered in memory, so every start settles it."""
    with db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
    with db.write() as conn:  # deleted, but the app "dies" before any truncation
        conn.execute("DELETE FROM item WHERE id = 1")
    # The files as the dead process left them: the database and its log.
    left_behind = tmp_path / "left-behind"
    left_behind.mkdir()
    shutil.copy(db.path, left_behind / "test.db")
    shutil.copy(log_file(db.path), left_behind / "test.db-wal")
    assert MARKER in content(left_behind / "test.db-wal")

    with Database(left_behind / "test.db") as reopened:
        assert not reopened.truncation_owed
        assert log_file(reopened.path).stat().st_size == 0
        assert MARKER not in content(reopened.path)
        assert count_items(reopened) == 0


def test_opening_while_a_read_is_in_progress_leaves_the_truncation_owed(
    quick_db: Database,
) -> None:
    with quick_db.write() as conn:
        conn.execute("INSERT INTO item (id, body) VALUES (1, ?)", (MARKER,))
    with quick_db.read() as reader:
        reader.execute("SELECT count(*) FROM item").fetchone()
        with quick_db.write() as conn:
            conn.execute("DELETE FROM item WHERE id = 1")
        with capture() as records, Database(quick_db.path) as second:
            assert second.truncation_owed
        assert [r["event"] for r in records] == ["wal_truncation_deferred"]


CHANGES_THAT_ERASE = {
    "text replaced": "UPDATE memo SET note = x'00' WHERE id = 1",
    "text cleared": "UPDATE memo SET note = NULL WHERE id = 1",
    "row deleted": "DELETE FROM memo WHERE id = 1",
}


def database_file_holding_the_marker(db: Database) -> None:
    """Put a row with the marker into the database file itself, not only into the log."""
    with db.write() as conn:
        conn.execute("CREATE TABLE memo (id INTEGER PRIMARY KEY, note BLOB) STRICT")
        conn.execute("INSERT INTO memo (id, note) VALUES (1, ?), (2, x'00')", (MARKER,))
    assert db.truncate_log()
    assert MARKER in content(db.path)
    assert MARKER not in content(log_file(db.path))


@pytest.mark.parametrize("change", CHANGES_THAT_ERASE)
def test_replaced_or_cleared_text_is_erased_like_deleted_text(db: Database, change: str) -> None:
    """``erasing=True`` is for every change that does away with stored text, not only DELETE."""
    database_file_holding_the_marker(db)
    with db.write(erasing=True) as conn:
        conn.execute(CHANGES_THAT_ERASE[change])
    assert MARKER not in content(db.path)
    assert MARKER not in content(log_file(db.path))
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM memo").fetchone()[0] in (1, 2)


@pytest.mark.parametrize("change", CHANGES_THAT_ERASE)
def test_without_erasing_the_old_text_stays_in_the_database_file(db: Database, change: str) -> None:
    """The control for the test above: the same change under a plain write block."""
    database_file_holding_the_marker(db)
    with db.write() as conn:
        conn.execute(CHANGES_THAT_ERASE[change])
    assert MARKER in content(db.path)
    assert db.truncate_log()
    assert MARKER not in content(db.path)


def test_a_query_left_half_read_on_the_writer_defers_the_truncation(db: Database) -> None:
    with db.write() as conn:
        conn.executemany("INSERT INTO item (body) VALUES (?)", [(MARKER,)] * 10)
    with db.write(erasing=True) as conn:
        conn.execute("DELETE FROM item WHERE id = 1")
        half_read = conn.execute("SELECT id FROM item")
        half_read.fetchone()
    assert db.truncation_owed
    half_read.close()
    assert db.truncate_log()
    assert not db.truncation_owed


# --- The read-only opener for the search tool (5.4) ------------------------------------


def test_the_read_only_opener_reads_while_the_database_is_open_and_cannot_write(
    db: Database,
) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO item (body) VALUES (x'01')")
    conn = open_readonly(db.path)
    try:
        assert conn.execute("SELECT count(*) FROM item").fetchone()[0] == 1
        # It keeps up with the app's later writes.
        with db.write() as writer:
            writer.execute("INSERT INTO item (body) VALUES (x'02')")
        assert conn.execute("SELECT count(*) FROM item").fetchone()[0] == 2
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO item (body) VALUES (x'03')")
        # The refusal cannot be switched off ...
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("PRAGMA query_only = OFF")
        # ... and if it could, the file itself is opened read-only.
        conn.set_authorizer(None)
        conn.execute("PRAGMA query_only = OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO item (body) VALUES (x'03')")
    finally:
        conn.close()
    assert count_items(db) == 2


def test_the_read_only_opener_works_after_the_app_has_closed_the_database(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with Database(path) as database, database.write() as conn:
        conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT")
        conn.execute("INSERT INTO item (id) VALUES (7)")
    conn = open_readonly(path)
    try:
        assert conn.execute("SELECT id FROM item").fetchall() == [(7,)]
    finally:
        conn.close()


def test_the_read_only_opener_does_not_create_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        open_readonly(path)
    assert list(tmp_path.iterdir()) == []


def test_the_read_only_opener_refuses_a_file_that_is_not_in_write_ahead_log_mode(
    tmp_path: Path,
) -> None:
    path = tmp_path / "other.db"
    other = sqlite3.connect(path, autocommit=True)  # not through the layer: a foreign file
    other.execute("CREATE TABLE item (id INTEGER PRIMARY KEY)")
    other.close()
    with pytest.raises(SettingNotApplied, match="journal_mode"):
        open_readonly(path)


def test_a_path_with_unusual_characters_is_opened_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "odd name #1 ?mode=memory 100%.db"
    with Database(path) as database:
        with database.write() as conn:
            conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT")
        assert path.exists()
        conn = open_readonly(path)
        conn.close()
