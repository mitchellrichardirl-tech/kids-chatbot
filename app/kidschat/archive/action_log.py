"""The parent-action log: one row for each action taken through the parent account.

ARCHITECTURE.md 5.3 (``parent_action_log``: id, at, action, target, detail) and 7.12:
the log records every action taken through the parent account, with its time. The
database refuses every update and delete of its rows (migration 0001), and it is kept for
as long as the system exists (5.6), including the first name of a deleted account.

* ``target`` is plain text: the kind of thing, its identifier, and its name at the time
  (for example "chat account 3, Aoife"), with no link to other tables, so that it
  outlives what it names. ``describe_target()`` writes it in that form.
* ``detail`` is a short plain description of what was done (for example "band 1 to 2").
  It never holds chat text, and never a PIN, password, hash or other secret: a
  ``Sensitive`` value is refused outright.

``record()`` takes the caller's connection, so that the entry is written inside the same
write transaction as the change it describes: both are kept, or neither.
"""

from __future__ import annotations

import sqlite3
from enum import StrEnum

from kidschat import clock
from kidschat.logs import Sensitive


class ParentAction(StrEnum):
    """The actions 5.3 lists, as stored in parent_action_log.action.

    ``UNLOCK`` and ``LOCK`` are the system's lock state (4.5, "Unlock" and "Lock now").
    Lifting an account's sign-in lock is an ``ACCOUNT_CHANGE``.
    """

    SIGN_IN = "sign_in"
    FAILED_SIGN_IN = "failed_sign_in"
    UNLOCK = "unlock"
    LOCK = "lock"
    CONVERSATION_OPENED = "conversation_opened"
    SEARCH_TOOL_SESSION = "search_tool_session"
    REVIEW_MARK = "review_mark"
    NOTE_ADDED = "note_added"  # the fact only, never the note's text
    ACCOUNT_CHANGE = "account_change"
    RESET = "reset"
    SESSIONS_ENDED = "sessions_ended"
    SETTING_CHANGE = "setting_change"
    EXPORT = "export"
    DELETION = "deletion"
    GUARDRAIL_POLICY_CHANGE = "guardrail_policy_change"
    RESTORE = "restore"
    KEY_ROTATION = "key_rotation"
    MIGRATION = "migration"


def describe_target(kind: str, identifier: int | str, name: str | None = None) -> str:
    """Return a target as 5.3 describes it: the kind of thing, its identifier, its name.

    For example ``describe_target("chat account", 3, "Aoife")`` gives "chat account 3,
    Aoife". The name is the one it has now, and is kept as it is when it later changes.
    """
    described = f"{kind} {identifier}"
    return described if name is None else f"{described}, {name}"


def record(
    conn: sqlite3.Connection,
    action: ParentAction,
    *,
    target: str | None = None,
    detail: str | None = None,
) -> int:
    """Add one entry, at the current time, inside the caller's write transaction.

    Returns the new entry's identifier. Raises TypeError for an action that is not a
    ``ParentAction``, or for a target or detail that is not plain text (in particular a
    ``Sensitive`` value, which must never be stored here).
    """
    if not isinstance(action, ParentAction):
        raise TypeError("the action must be a ParentAction")
    for field, value in (("target", target), ("detail", detail)):
        if isinstance(value, Sensitive) or not (value is None or isinstance(value, str)):
            raise TypeError(f"the {field} of a parent-action log entry must be plain text")
    row = conn.execute(
        "INSERT INTO parent_action_log (at, action, target, detail) VALUES (?, ?, ?, ?) "
        "RETURNING id",
        (clock.now_ms(), action.value, target, detail),
    ).fetchone()
    return int(row[0])
