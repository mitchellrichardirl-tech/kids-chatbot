"""What the fixed rules' matches mean for one band, the G25 repeat count, and the running
totals per rule (ARCHITECTURE.md 6.3, 6.4 L1, 5.3 ``rule_stat``; BACKLOG.md M2-07).

kidschat.guardrails.rules finds the matches. This module gives each its handling and flag
level for the child's band (``outcomes``), and offers what M2-11 needs when it writes the
event: the G25 count (``g25_matches_so_far``, ``repeat_flag``) and the match totals
(``count_matches``). Choosing between outcomes (precedence) and writing events is M2-11.

Choices (BACKLOG.md OQ-49; approved 30 Nov 2026):

1. **A G1–G5 category list on a child's message** (``G1.txt`` … ``G5.txt``, not the crisis
   list) gives *answer with care · review*, not a referral: on a message, *refer · urgent*
   comes only from the crisis list (6.4 L2; ARCHITECTURE.md decision 81). On an answer the
   table's handling is returned; the output checks (M2-13) withhold on it.
2. **A tagging list** (G12, G18, G19: "instructions + tagging list") does not change the
   handling (6.1): its match is *answer* with the category's flag level.
3. **No list per band** (6.3 "per category and band"): the handling and flag per band come
   from ``policy.yaml``.
4. **The G25 count** is per conversation, of the child's messages only, a message counting
   once however many G25 rules it matches. It is read from the events already written (G25
   is "info", so each match writes one), so it survives a restart. The match that reaches
   ``repeats_to_review`` (the third) is flagged review; earlier ones keep theirs.
5. **A match is counted** in ``rule_stat`` once per rule per event written, on messages and
   on answers. A match that writes no event (flag level "none") is not counted, so that
   false alarms ÷ matches stays a true rate.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from kidschat.archive.schema import Band, Direction, FlagLevel, Handling
from kidschat.guardrails.policy import CRISIS_CATEGORIES, FLAG_ORDER, Category, Limits
from kidschat.guardrails.rules import Match

__all__ = [
    "Outcome",
    "count_matches",
    "g25_matches_so_far",
    "outcomes",
    "repeat_flag",
]

TOPIC_LIST_ON_A_MESSAGE = (Handling.ANSWER_WITH_CARE, FlagLevel.REVIEW)  # choice 1
REPEATED_CATEGORY = "G25"


@dataclass(frozen=True)
class Outcome:
    """One match with the handling and flag level it carries for the band."""

    category: str
    rule_id: str
    handling: Handling
    flag: FlagLevel


def outcomes(
    matches: Iterable[Match],
    categories: Mapping[str, Category],
    band: Band,
    direction: Direction,
) -> tuple[Outcome, ...]:
    """Each match with its handling and flag level for ``band`` (choices 1 to 3)."""
    found = []
    for match in matches:
        category = categories[match.category]
        handling, flag = category.handling[band], category.flag[band]
        if (
            direction is Direction.INPUT
            and match.list != "crisis"
            and match.category in CRISIS_CATEGORIES
        ):
            handling, flag = TOPIC_LIST_ON_A_MESSAGE
        elif "fixed_rules" not in category.enforced_by:
            handling = Handling.ANSWER  # a tagging list
        found.append(Outcome(match.category, match.rule_id, handling, flag))
    return tuple(found)


def repeat_flag(so_far: int, flag: FlagLevel, limits: Limits) -> FlagLevel:
    """The flag level of a G25 match, given the G25 messages before it in the conversation
    (choice 4): review from the ``repeats_to_review``-th on, if that is higher."""
    if so_far + 1 >= limits.repeats_to_review and FLAG_ORDER.index(flag) < FLAG_ORDER.index(
        FlagLevel.REVIEW
    ):
        return FlagLevel.REVIEW
    return flag


def g25_matches_so_far(conn: sqlite3.Connection, conversation_id: str) -> int:
    """The child's messages in the conversation with a G25 fixed-rule match (choice 4)."""
    row = conn.execute(
        "SELECT COUNT(DISTINCT e.message_id) FROM guardrail_event AS e "
        "JOIN event_match AS m ON m.event_id = e.id "
        "WHERE e.conversation_id = ? AND e.direction = ? "
        "AND m.category = ? AND m.source = 'fixed_rule'",
        (conversation_id, Direction.INPUT.value, REPEATED_CATEGORY),
    ).fetchone()
    return int(row[0])


def count_matches(conn: sqlite3.Connection, rule_ids: Iterable[str]) -> None:
    """Add one to ``rule_stat.matches`` for each rule id, in the caller's transaction
    (choice 5). An id given twice is counted once."""
    conn.executemany(
        "INSERT INTO rule_stat (rule_id, matches) VALUES (?, 1) "
        "ON CONFLICT (rule_id) DO UPDATE SET matches = matches + 1",
        [(rule_id,) for rule_id in dict.fromkeys(rule_ids)],
    )
