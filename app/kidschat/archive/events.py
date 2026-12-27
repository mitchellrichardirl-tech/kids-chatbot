"""Guardrail events and their matches (ARCHITECTURE.md 5.3 ``guardrail_event``,
``event_match``, ``rule_stat``; 6.3, 6.8).

BACKLOG.md M2-08 writes the first events: the urgent event of the crisis check (6.4). M2-11
(handling and flag precedence; events and event matches) extends this module for every
other layer, rather than replacing it.

An event records that a guardrail fired, in which category, at which flag level and by which
layer, and which rules were behind it: never the words (5.3; decision 52). It is written in
the same transaction as the message it is about (``write_event`` takes the caller's
connection), so a message is never stored without the event that it raised, nor an event
without its message.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from kidschat.archive.schema import RECORDED_FLAG_LEVELS, Direction, FlagLevel, Handling, Layer
from kidschat.guardrails.matches import count_matches

__all__ = ["EventMatch", "NewEvent", "write_event"]


@dataclass(frozen=True)
class EventMatch:
    """One rule or safety-model result behind an event (``event_match``)."""

    category: str | None
    rule_id: str
    source: str = "fixed_rule"  # or "safety_model"


@dataclass(frozen=True)
class NewEvent:
    """An event about to be written; the message it is about is given to ``write_event``."""

    direction: Direction
    handling: Handling
    flag: FlagLevel
    layer: Layer
    policy_stamp: str
    matches: Sequence[EventMatch]


def write_event(
    conn: sqlite3.Connection,
    conversation_id: str,
    message_id: str,
    event: NewEvent,
    now: int,
) -> int:
    """Write an event, its matches and the rules' match counts, in the caller's transaction.

    Returns the event's identifier. A flag level of "none" is not an event (5.3): asking for
    one is a mistake in the caller.
    """
    if event.flag not in RECORDED_FLAG_LEVELS:
        raise ValueError("flag level 'none' is not recorded as an event")
    event_id = conn.execute(
        "INSERT INTO guardrail_event (conversation_id, message_id, direction, handling, "
        "flag_level, layer, policy_stamp, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "RETURNING id",
        (
            conversation_id,
            message_id,
            event.direction.value,
            event.handling.value,
            event.flag.value,
            event.layer.value,
            event.policy_stamp,
            now,
        ),
    ).fetchone()[0]
    conn.executemany(
        "INSERT INTO event_match (event_id, category, source, rule_id) VALUES (?, ?, ?, ?)",
        [(event_id, m.category, m.source, m.rule_id) for m in event.matches],
    )
    count_matches(conn, (m.rule_id for m in event.matches if m.source == "fixed_rule"))
    return int(event_id)
