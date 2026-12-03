"""Reading the settings the parent changes in use (ARCHITECTURE.md 4.4, "Settings"; 5.3).

They are kept in the ``setting`` table, one row each; the keys are listed in
kidschat.archive.schema. What a value looks like is decided by the part of the app that
owns the setting. ``write_setting`` sets one and records the change in the
parent-action log (5.3, "settings"). It is used by the try-out's set-up command
(kidschat.setup.tryout) until set-up (M1-18) and the settings page (M1-16c) exist.
"""

from __future__ import annotations

from kidschat import clock
from kidschat.archive import action_log
from kidschat.archive.action_log import ParentAction
from kidschat.archive.db import Database
from kidschat.archive.schema import SettingKey


def read_setting(db: Database, key: SettingKey) -> str | None:
    """The value of one setting; None if it has never been set."""
    with db.read() as conn:
        row = conn.execute("SELECT value FROM setting WHERE key = ?", (key.value,)).fetchone()
    return None if row is None else row[0]


def write_setting(db: Database, key: SettingKey, value: str) -> None:
    """Set one setting, and record it in the parent-action log, in one transaction.

    The value is recorded in the log too: settings hold no secrets and no chat text
    (4.4). Nothing is written if the value is the same as before.
    """
    if not isinstance(value, str):
        raise TypeError("a setting's value is plain text")
    with db.write() as conn:
        row = conn.execute("SELECT value FROM setting WHERE key = ?", (key.value,)).fetchone()
        if row is not None and row[0] == value:
            return
        conn.execute(
            "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key.value, value, clock.now_ms()),
        )
        action_log.record(
            conn, ParentAction.SETTING_CHANGE, target=f"setting {key.value}", detail=value
        )
