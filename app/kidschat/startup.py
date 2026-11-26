"""What the app does at start, before it listens (ARCHITECTURE.md 5.1).

The database is opened, brought to the current layout by the migrations, and handed
back open. Answers that were still being written when the app last stopped are marked
failed (4.8); so this is for the app's own start only, never for a tool that runs beside
a running app. When a migration was applied, one entry goes into the parent-action log
(5.3 lists "migrations" among the actions recorded there). A start that finds the
database already at the current layout writes nothing.

Not here yet: the backup snapshot taken before a migration (5.1) arrives with the
backups (M1-15), through the ``before_migrate`` hook of ``migrate()``.
"""

from __future__ import annotations

from pathlib import Path

from kidschat.archive import action_log
from kidschat.archive.action_log import ParentAction
from kidschat.archive.conversations import Conversations
from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate

DATABASE_FILE = "chat.db"
"""The database's file name in the data folder (5.9)."""

FOLDER_MODE = 0o700
"""A data folder made here can be entered by the app's own user only."""


def open_archive(data_folder: Path | str) -> Database:
    """Open the database in ``data_folder`` at the current layout, and return it open.

    The folder is made if it is missing; one that exists is left as it is. The caller
    closes the database (it is a context manager).

    Raises what ``migrate()`` raises (a ``MigrationError``) when the database cannot be
    brought to the current layout; the database is closed again before the error leaves.

    The log entry is written after the migrations, in a transaction of its own: the
    first migration is what creates the log. If the app were stopped between the two,
    the migrations would stay applied without their entry; the technical log still has
    a "migration_applied" line for each.
    """
    folder = Path(data_folder)
    folder.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
    db = Database(folder / DATABASE_FILE)
    try:
        outcome = migrate(db)
        if outcome.applied:
            with db.write() as conn:
                action_log.record(
                    conn,
                    ParentAction.MIGRATION,
                    target="database",
                    detail=f"layout version {outcome.from_version} to {outcome.to_version}",
                )
        Conversations(db).mark_pending_failed()
    except BaseException:
        db.close()
        raise
    return db
