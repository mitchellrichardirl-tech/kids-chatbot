"""The fixed sets of values stored in the database, for the Python code.

ARCHITECTURE.md 5.3 gives the tables and, for some fields, the only values they may
hold. The database enforces each set with a CHECK in the first migration
(app/kidschat/archive/migrations/sql/0001_initial.sql). The same sets are written here,
so that code says ``MessageKind.ANSWER`` rather than typing "answer". A test
(tests/unit/test_schema.py) compares the two and fails if they differ.

Each value is exactly the text (or number) that is stored. Adding or renaming a value
means a new migration as well as a change here.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum

from kidschat.sides import Side

__all__ = [
    "CATEGORIES",
    "RECORDED_FLAG_LEVELS",
    "TABLES",
    "AccountKind",
    "AccountStatus",
    "Band",
    "ConversationState",
    "CredentialKind",
    "Direction",
    "FlagLevel",
    "Handling",
    "Layer",
    "MatchSource",
    "MessageKind",
    "MessageStatus",
    "ReviewOutcome",
    "SettingKey",
    "Side",
]

# The tables of 5.3, in the order the specification lists them. (The migration runner
# adds one more, schema_version, for itself.)
TABLES: tuple[str, ...] = (
    "account",
    "session",
    "signin_failure",
    "conversation",
    "message",
    "guardrail_event",
    "event_match",
    "rule_stat",
    "security_notice",
    "parent_action_log",
    "setting",
    "fault",
    "crypto_meta",
)

# ``Side`` (family or parent) is defined once, in kidschat.sides, and used here for
# session.side and signin_failure.side.


class AccountKind(StrEnum):
    """account.kind. There is exactly one parent account."""

    CHAT = "chat"
    PARENT = "parent"


class Band(IntEnum):
    """account.band and conversation.band: the age band (6.2). The parent account has none."""

    BAND_1 = 1
    BAND_2 = 2
    BAND_3 = 3


class CredentialKind(StrEnum):
    """account.credential_kind. The parent account always has a password (7.4)."""

    PIN = "pin"
    PASSWORD = "password"  # noqa: S105 - the name of a kind of credential, not a password


class AccountStatus(StrEnum):
    """account.status. A disabled account cannot sign in; its conversations remain."""

    ACTIVE = "active"
    DISABLED = "disabled"


class ConversationState(StrEnum):
    """conversation.state. Read-only after 24 hours is worked out, not stored (5.4)."""

    OPEN = "open"
    CLOSED_BY_LIMIT = "closed_by_limit"


class MessageKind(StrEnum):
    """message.kind. A withheld answer is never shown to the child."""

    CHILD_MESSAGE = "child_message"
    ANSWER = "answer"
    PREPARED_REPLY = "prepared_reply"
    WITHHELD_ANSWER = "withheld_answer"


class MessageStatus(StrEnum):
    """message.status, for answers only. Pending rows are set to failed at start (4.8)."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class Direction(StrEnum):
    """guardrail_event.direction: the child's message (input) or the answer (output)."""

    INPUT = "input"
    OUTPUT = "output"


class Handling(StrEnum):
    """guardrail_event.handling (6.3), from the least strict to the strictest."""

    ANSWER = "answer"
    ANSWER_WITH_CARE = "answer_with_care"
    REDIRECT = "redirect"
    REFUSE = "refuse"
    REFER = "refer"


class FlagLevel(StrEnum):
    """The flag levels of 6.3, from the highest to the lowest.

    ``NONE`` means "not recorded as an event", so guardrail_event.flag_level holds only
    the other three; see ``RECORDED_FLAG_LEVELS``.
    """

    URGENT = "urgent"
    REVIEW = "review"
    INFO = "info"
    NONE = "none"


# The flag levels a guardrail_event row may have.
RECORDED_FLAG_LEVELS: tuple[FlagLevel, ...] = (FlagLevel.URGENT, FlagLevel.REVIEW, FlagLevel.INFO)


class Layer(StrEnum):
    """guardrail_event.layer: the layer that decided (6.4). L0 and L3 decide nothing."""

    CRISIS = "crisis"
    L1 = "L1"
    L2 = "L2"
    L4 = "L4"
    L5 = "L5"


class ReviewOutcome(StrEnum):
    """guardrail_event.review_outcome: what the parent marked (6.8)."""

    REVIEWED = "reviewed"
    FALSE_ALARM = "false_alarm"


class MatchSource(StrEnum):
    """event_match.source: what produced the match."""

    FIXED_RULE = "fixed_rule"
    SAFETY_MODEL = "safety_model"


# The topic categories of 6.3, "G1" to "G30": event_match.category and
# conversation.care_category.
CATEGORIES: tuple[str, ...] = tuple(f"G{number}" for number in range(1, 31))


class SettingKey(StrEnum):
    """setting.key: the settings the parent changes on the parent pages (5.3).

    The database does not restrict the key; this list is what the app uses. What each
    value looks like is decided by the part of the app that owns the setting.
    """

    ACTIVE_MODEL = "active_model"
    INSTALLED_MODELS = "installed_models"  # with their digests
    UNLOCK_AT_START = "unlock_at_start"
    RETENTION_PERIOD = "retention_period"
    HELPLINES_VERIFIED = "helplines_verified"  # date of the last helpline verification
    LAST_UPDATE = "last_update"  # date and outcome
    LAST_SELF_TEST = "last_self_test"  # date and outcome
    SETUP_COMPLETED = "setup_completed"
