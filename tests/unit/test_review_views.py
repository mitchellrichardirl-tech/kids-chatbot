"""Level A: what the parent's pages for reading show (kidschat.pages.review; M1-16a).

The words for a conversation's state, a guardrail verdict and each kind of message,
worked out from made-up records. No database, no web.
"""

from kidschat.archive.conversations import (
    READ_ONLY_AFTER_MS,
    Conversation,
    Match,
    Message,
    ParentSummary,
    Verdict,
)
from kidschat.archive.schema import (
    Band,
    ConversationState,
    Direction,
    FlagLevel,
    Handling,
    Layer,
    MatchSource,
    MessageKind,
    MessageStatus,
)
from kidschat.logs import Sensitive
from kidschat.pages.review import (
    FAILED,
    PENDING,
    UNREADABLE,
    match_words,
    message_view,
    state_words,
    summary_view,
    verdict_line,
)

T = 1_800_000_000_000
NAMES = {"G6": "Sexual content of any kind"}


def conversation(**changes: object) -> Conversation:
    values: dict = {
        "id": "a" * 32,
        "account_id": 2,
        "band": Band.BAND_2,
        "started_at": T,
        "last_message_at": T,
        "state": ConversationState.OPEN,
        "refusal_count": 0,
        "care_category": None,
        "care_started_at": None,
    }
    return Conversation(**(values | changes))


def message(kind: MessageKind, text: str | None = "words", **changes: object) -> Message:
    values: dict = {
        "id": "b" * 32,
        "conversation_id": "a" * 32,
        "seq": 0,
        "kind": kind,
        "text": None if text is None else Sensitive(text),
        "status": None,
        "replaces_id": None,
        "created_at": T,
        "model": None,
        "policy_stamp": None,
        "duration_ms": None,
        "output_tokens": None,
    }
    return Message(**(values | changes))


# --- The state of a conversation (5.4) ----------------------------------------------------------


def test_an_open_conversation_says_until_when() -> None:
    assert state_words(conversation(), T + 1).startswith("Open until ")


def test_at_24_hours_it_is_read_only() -> None:
    assert state_words(conversation(), T + READ_ONLY_AFTER_MS - 1).startswith("Open")
    assert state_words(conversation(), T + READ_ONLY_AFTER_MS).startswith("Read-only")


def test_closed_by_the_limit_says_so_even_within_the_24_hours() -> None:
    closed = conversation(state=ConversationState.CLOSED_BY_LIMIT)
    assert state_words(closed, T + 1) == "Closed by the refusal limit"


# --- A guardrail verdict (6.8) ------------------------------------------------------------------


def test_a_verdict_names_the_layer_handling_flag_and_matches() -> None:
    verdict = Verdict(
        Direction.OUTPUT,
        Handling.REDIRECT,
        FlagLevel.REVIEW,
        Layer.L4,
        (
            Match("G6", MatchSource.SAFETY_MODEL, "S12"),
            Match(None, MatchSource.FIXED_RULE, "out-3"),
        ),
    )
    assert verdict_line(verdict, NAMES) == (
        "Check of the answer on the answer · redirect · review · "
        "G6 Sexual content of any kind (safety model S12) · rule out-3"
    )


def test_a_category_without_a_name_is_shown_by_its_code() -> None:
    """The policy files are faulty, so no names were loaded."""
    assert match_words(Match("G6", MatchSource.FIXED_RULE, "G6-001"), {}) == "G6 (rule G6-001)"
    assert match_words(Match(None, MatchSource.SAFETY_MODEL, "S1"), {}) == "safety model S1"


def test_every_layer_and_handling_has_words() -> None:
    for layer in Layer:
        for handling in Handling:
            line = verdict_line(Verdict(Direction.INPUT, handling, FlagLevel.URGENT, layer, ()), {})
            assert "the child's message" in line and handling.value.replace("_", " ") in line


# --- Each kind of message -----------------------------------------------------------------------


def test_the_childs_message_is_as_typed_and_never_formatted() -> None:
    item = message_view(message(MessageKind.CHILD_MESSAGE, " **hi** \n"), [], {}, "Aoife")
    assert (item["kind"], item["label"], item["text"], item["html"]) == (
        "child",
        "Aoife",
        "**hi**",
        None,
    )


def test_an_answer_is_formatted_with_its_model_and_time() -> None:
    done = message(
        MessageKind.ANSWER,
        "**yes**",
        status=MessageStatus.DONE,
        model="m:1b",
        duration_ms=2500,
    )
    item = message_view(done, [], {}, "Aoife")
    assert (item["html"], item["facts"], item["note"]) == (
        "<p><strong>yes</strong></p>",
        "m:1b · 2.5 s",
        None,
    )


def test_pending_and_failed_answers_have_words_and_no_text() -> None:
    pending = message(MessageKind.ANSWER, None, status=MessageStatus.PENDING)
    failed = message(MessageKind.ANSWER, None, status=MessageStatus.FAILED)
    assert message_view(pending, [], {}, "A")["note"] == PENDING
    assert message_view(failed, [], {}, "A")["note"] == FAILED


def test_a_text_that_could_not_be_read_is_said() -> None:
    for kind in (
        MessageKind.CHILD_MESSAGE,
        MessageKind.PREPARED_REPLY,
        MessageKind.WITHHELD_ANSWER,
    ):
        assert message_view(message(kind, None), [], {}, "A")["note"] == UNREADABLE
    done = message(MessageKind.ANSWER, None, status=MessageStatus.DONE)
    assert message_view(done, [], {}, "A")["note"] == UNREADABLE


def test_a_withheld_answer_is_marked_never_shown_and_has_a_reason_or_says_none() -> None:
    withheld = message(MessageKind.WITHHELD_ANSWER, "stopped")
    item = message_view(withheld, [], {}, "Cillian")
    assert item["label"] == "Withheld: never shown to Cillian"
    assert item["verdicts"] == ["No reason recorded."]


def test_a_prepared_reply_in_place_of_a_withheld_answer_says_so() -> None:
    reply = message(MessageKind.PREPARED_REPLY, "Let's talk", replaces_id="c" * 32)
    assert message_view(reply, [], {}, "Aoife")["label"] == (
        "Prepared reply, shown to Aoife instead of the withheld answer above"
    )
    alone = message(MessageKind.PREPARED_REPLY, "Let's talk")
    assert message_view(alone, [], {}, "Aoife")["label"] == "Prepared reply"


# --- The list -----------------------------------------------------------------------------------


def test_the_first_words_are_cut_at_80_characters() -> None:
    summary = ParentSummary(conversation(), 4, 1, Sensitive("x" * 100))
    shown = summary_view(summary, None)
    assert shown["first_words"] == "x" * 79 + "…"
    assert shown["person"]["name"] == "(unknown)"


def test_while_locked_there_are_no_first_words() -> None:
    assert summary_view(ParentSummary(conversation(), 2, 0, None), None)["first_words"] is None
