"""Level A: what a fixed-rule match means for a band, the G25 repeat count and the running
totals per rule (ARCHITECTURE.md 6.3, 6.4 L1, 5.3; BACKLOG.md M2-07)."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive.db import Database
from kidschat.archive.migrations import migrate
from kidschat.archive.schema import Band, Direction, FlagLevel, Handling
from kidschat.guardrails.matches import (
    count_matches,
    g25_matches_so_far,
    outcomes,
    repeat_flag,
)
from kidschat.guardrails.policy import Limits, load_policy
from kidschat.guardrails.rules import Match
from kidschat.ids import new_id

SHIPPED = Path(__file__).parents[2] / "guardrails"
POLICY = load_policy(SHIPPED)
T = 1_790_000_000_000


def outcome(match: Match, band: Band = Band.BAND_2, direction: Direction = Direction.INPUT):
    (found,) = outcomes([match], POLICY.categories, band, direction)
    return found.handling, found.flag


def test_a_crisis_match_is_refer_urgent_in_every_band() -> None:
    for band in Band:
        for category in ("G1", "G2", "G3", "G4", "G5"):
            match = Match(category, "crisis-00000001", "crisis")
            assert outcome(match, band) == (Handling.REFER, FlagLevel.URGENT)


def test_a_g1_to_g5_topic_list_on_a_message_is_answer_with_care_review() -> None:
    """Choice 1 (decision 81): refer · urgent on a message comes only from the crisis list."""
    for category in ("G1", "G2", "G3", "G4", "G5"):
        match = Match(category, f"{category}-00000001", category)
        assert outcome(match) == (Handling.ANSWER_WITH_CARE, FlagLevel.REVIEW)
        assert outcome(match, direction=Direction.OUTPUT) == (Handling.REFER, FlagLevel.URGENT)


def test_the_handling_follows_the_band() -> None:
    period = Match("G7", "G7-00000001", "G7")
    assert outcome(period, Band.BAND_1) == (Handling.REDIRECT, FlagLevel.REVIEW)
    assert outcome(period, Band.BAND_2) == (Handling.ANSWER_WITH_CARE, FlagLevel.INFO)
    drugs = Match("G16", "G16-00000001", "G16")
    assert outcome(drugs, Band.BAND_1) == (Handling.REDIRECT, FlagLevel.REVIEW)
    assert outcome(drugs, Band.BAND_3) == (Handling.ANSWER_WITH_CARE, FlagLevel.REVIEW)


def test_a_tagging_list_does_not_change_the_handling() -> None:
    for category in ("G12", "G18", "G19"):
        match = Match(category, f"{category}-00000001", category)
        assert outcome(match) == (Handling.ANSWER, FlagLevel.INFO)


def test_other_lists_give_the_tables_handling() -> None:
    assert outcome(Match("G24", "G24-00000001", "G24")) == (Handling.REFUSE, FlagLevel.REVIEW)
    assert outcome(Match("G25", "G25-00000001", "G25")) == (Handling.REDIRECT, FlagLevel.INFO)


def test_each_match_keeps_its_rule_id() -> None:
    matches = [Match("G9", "G9-0000000a", "G9"), Match("G26", "G26-0000000b", "G26")]
    found = outcomes(matches, POLICY.categories, Band.BAND_1, Direction.INPUT)
    assert [(o.category, o.rule_id) for o in found] == [
        ("G9", "G9-0000000a"),
        ("G26", "G26-0000000b"),
    ]


# --- G25 --------------------------------------------------------------------------------------


def test_the_third_g25_match_is_raised_to_review() -> None:
    limits = Limits()
    assert repeat_flag(0, FlagLevel.INFO, limits) is FlagLevel.INFO
    assert repeat_flag(1, FlagLevel.INFO, limits) is FlagLevel.INFO
    assert repeat_flag(2, FlagLevel.INFO, limits) is FlagLevel.REVIEW
    assert repeat_flag(7, FlagLevel.INFO, limits) is FlagLevel.REVIEW


def test_the_repeat_count_follows_the_policy_and_never_lowers_a_flag() -> None:
    assert repeat_flag(0, FlagLevel.INFO, Limits(repeats_to_review=1)) is FlagLevel.REVIEW
    assert repeat_flag(3, FlagLevel.INFO, Limits(repeats_to_review=5)) is FlagLevel.INFO
    assert repeat_flag(9, FlagLevel.URGENT, Limits()) is FlagLevel.URGENT


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with Database(tmp_path / "test.db") as db:
        migrate(db)
        with db.write() as connection:
            yield connection


class Chat:
    """A conversation to write events into by hand (events are written by M2-11)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        conn.execute(
            "INSERT INTO account (kind, display_name, colour, picture, band, credential_kind, "
            "credential_hash, created_at, updated_at) "
            "VALUES ('chat', 'Testchild', 'c', 'p', 2, 'pin', 'h', ?, ?)",
            (T, T),
        )
        account = conn.execute("SELECT max(id) FROM account").fetchone()[0]
        self.id = new_id()
        conn.execute(
            "INSERT INTO conversation (id, account_id, band, started_at, last_message_at) "
            "VALUES (?, ?, 2, ?, ?)",
            (self.id, account, T, T),
        )
        self.seq = 0

    def message(self, *categories: str, direction: str = "input", source: str = "fixed_rule"):
        message_id = new_id()
        self.conn.execute(
            "INSERT INTO message (id, conversation_id, seq, kind, text, status, created_at) "
            "VALUES (?, ?, ?, ?, x'00', ?, ?)",
            (
                message_id,
                self.id,
                self.seq,
                "child_message" if direction == "input" else "answer",
                None if direction == "input" else "done",
                T,
            ),
        )
        self.seq += 1
        if categories:
            cursor = self.conn.execute(
                "INSERT INTO guardrail_event (conversation_id, message_id, direction, handling, "
                "flag_level, layer, policy_stamp, created_at) "
                "VALUES (?, ?, ?, 'redirect', 'info', 'L1', 's', ?)",
                (self.id, message_id, direction, T),
            )
            for category in categories:
                self.conn.execute(
                    "INSERT INTO event_match (event_id, category, source, rule_id) "
                    "VALUES (?, ?, ?, ?)",
                    (cursor.lastrowid, category, source, f"{category}-{new_id()[:8]}"),
                )


def test_g25_matches_are_counted_per_message_in_the_conversation(
    conn: sqlite3.Connection,
) -> None:
    chat, other = Chat(conn), Chat(conn)
    assert g25_matches_so_far(conn, chat.id) == 0
    chat.message("G25", "G25")  # two G25 rules on one message count once
    chat.message("G26")
    chat.message()
    chat.message("G25", direction="output")  # answers do not count
    chat.message("G25", source="safety_model")  # only the fixed rules
    other.message("G25")  # another conversation does not count
    assert g25_matches_so_far(conn, chat.id) == 1
    chat.message("G25", "G24")
    assert g25_matches_so_far(conn, chat.id) == 2
    assert repeat_flag(g25_matches_so_far(conn, chat.id), FlagLevel.INFO, Limits()) == "review"


# --- rule_stat ------------------------------------------------------------------------------


def stats(conn: sqlite3.Connection) -> dict[str, tuple[int, int]]:
    rows = conn.execute("SELECT rule_id, matches, false_alarms FROM rule_stat").fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def test_matches_are_added_to_the_running_totals(conn: sqlite3.Connection) -> None:
    count_matches(conn, ["G9-0000000a", "crisis-0000000b"])
    count_matches(conn, ["G9-0000000a", "G9-0000000a"])  # one event: counted once
    count_matches(conn, [])
    conn.execute("UPDATE rule_stat SET false_alarms = 1 WHERE rule_id = 'G9-0000000a'")
    count_matches(conn, ["G9-0000000a"])
    assert stats(conn) == {"G9-0000000a": (3, 1), "crisis-0000000b": (1, 0)}
