"""Level A: what the app does at start, before it listens (ARCHITECTURE.md 5.1).

M1-05: starting on an empty data folder creates the database at the current layout with
one entry in the parent-action log; starting again changes nothing.
"""

import shutil
import sqlite3
import stat
from functools import partial
from pathlib import Path

import pytest

from kidschat import startup
from kidschat.archive.db import DatabaseClosed
from kidschat.archive.migrations import (
    SQL_FOLDER,
    MigrationFailedError,
    current_version,
    list_migrations,
    migrate,
)
from kidschat.logs import capture
from kidschat.startup import DATABASE_FILE, open_archive

pytestmark = pytest.mark.unit

NEWEST = len(list_migrations())


def log_entries(folder: Path) -> list[tuple[str, str, str]]:
    """The parent-action log of the database in ``folder``, read with a plain connection."""
    conn = sqlite3.connect(folder / DATABASE_FILE)
    try:
        return conn.execute(
            "SELECT action, target, detail FROM parent_action_log ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_an_empty_data_folder_gets_a_database_at_the_current_layout(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    with open_archive(folder) as db:
        assert db.path == folder / DATABASE_FILE
        assert current_version(db) == NEWEST
    assert log_entries(folder) == [("migration", "database", f"layout version 0 to {NEWEST}")]


def test_the_folder_and_the_file_are_for_the_apps_user_only(tmp_path: Path) -> None:
    folder = tmp_path / "deeper" / "data"
    open_archive(folder).close()
    assert mode_of(folder) == 0o700
    assert mode_of(folder / DATABASE_FILE) == 0o600


def test_a_folder_that_exists_is_left_as_it_is(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o750)
    open_archive(folder).close()
    assert mode_of(folder) == 0o750


def test_starting_again_changes_nothing(tmp_path: Path) -> None:
    open_archive(tmp_path).close()
    before = (tmp_path / DATABASE_FILE).read_bytes()
    with capture() as records:
        with open_archive(tmp_path) as db:
            assert current_version(db) == NEWEST
    assert log_entries(tmp_path) == [("migration", "database", f"layout version 0 to {NEWEST}")]
    assert (tmp_path / DATABASE_FILE).read_bytes() == before
    assert records == []


def test_the_database_comes_back_open_and_usable(tmp_path: Path) -> None:
    with open_archive(tmp_path) as db:
        with db.write() as conn:
            conn.execute("INSERT INTO setting (key, value, updated_at) VALUES ('k', 'v', 1)")
        with db.read() as conn:
            assert conn.execute("SELECT value FROM setting").fetchall() == [("v",)]


def test_a_later_migration_gets_its_own_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newer release arrives with one more migration: one more entry, for that step."""
    data, newer = tmp_path / "data", tmp_path / "sql"
    open_archive(data).close()
    shutil.copytree(SQL_FOLDER, newer)
    (newer / f"{NEWEST + 1:04d}_made_up.sql").write_text(
        "CREATE TABLE made_up (id INTEGER PRIMARY KEY) STRICT;", encoding="utf-8"
    )
    monkeypatch.setattr(startup, "migrate", partial(migrate, folder=newer))
    with open_archive(data) as db:
        assert current_version(db) == NEWEST + 1
    assert log_entries(data) == [
        ("migration", "database", f"layout version 0 to {NEWEST}"),
        ("migration", "database", f"layout version {NEWEST} to {NEWEST + 1}"),
    ]


def test_a_failed_migration_stops_the_start_and_closes_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, broken = tmp_path / "data", tmp_path / "sql"
    open_archive(data).close()
    shutil.copytree(SQL_FOLDER, broken)
    (broken / f"{NEWEST + 1:04d}_broken.sql").write_text("CREATE TABLE;", encoding="utf-8")
    opened = []

    def migrate_and_remember(db: object) -> object:
        opened.append(db)
        return migrate(db, folder=broken)

    monkeypatch.setattr(startup, "migrate", migrate_and_remember)
    with pytest.raises(MigrationFailedError):
        open_archive(data)
    with pytest.raises(DatabaseClosed), opened[0].write():
        pass
    # Nothing was applied, so nothing was added to the log.
    assert log_entries(data) == [("migration", "database", f"layout version 0 to {NEWEST}")]
