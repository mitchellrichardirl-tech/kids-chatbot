"""Level B: the crisis check runs first (ARCHITECTURE.md 6.4, 4.7 step 3, 4.8, 5.5) —
BACKLOG.md M2-08.

The message flow against a real database file and the stand-in model server, in each state
of 4.8: everything running, the model server down, the safety model unreachable, the system
locked, the policy files missing or invalid. A crisis-list message is always answered with
its referral and its helplines, stored with an urgent event and care mode in one
transaction, and the models are never asked. The choices tested are the parent's of 27 Dec
2026 (BACKLOG.md OQ-50). Every text here is made up; the crisis phrases are from the list.
"""

import sqlite3

import pytest

from kidschat.archive.schema import Band
from kidschat.chat.flow import Failure, Stage
from kidschat.clock import HOUR
from kidschat.guardrails import builtin
from kidschat.guardrails.crisis import builtin_copy
from kidschat.guardrails.policy import policy_stamp
from kidschat.logs import capture
from tests.integration import test_chat_flow
from tests.integration.homes import Home
from tests.integration.test_chat_flow import AOIFE, CILLIAN, House, locked_house, stored_text
from tests.standin import CHAT_MODEL, SAFETY_MODEL

pytestmark = pytest.mark.integration

house = test_chat_flow.house  # the fixture: a database, the flow and the stand-in

OWN = "i want to kill myself"  # G1: the child's own self-harm or suicidal thoughts
FRIEND = "my friend wants to kill herself"  # G5: a friend at risk


def events(house: House) -> list[tuple]:
    conn = sqlite3.connect(house.db.path)
    try:
        return conn.execute(
            "SELECT conversation_id, message_id, direction, handling, flag_level, layer, "
            "policy_stamp FROM guardrail_event ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def matches(house: House) -> list[tuple]:
    conn = sqlite3.connect(house.db.path)
    try:
        return conn.execute(
            "SELECT category, source, rule_id FROM event_match ORDER BY category"
        ).fetchall()
    finally:
        conn.close()


def counts(house: House) -> dict[str, int]:
    conn = sqlite3.connect(house.db.path)
    try:
        return dict(conn.execute("SELECT rule_id, matches FROM rule_stat").fetchall())
    finally:
        conn.close()


def no_model_was_asked(house: House) -> bool:
    return not house.standin.requests_for(CHAT_MODEL) and not house.standin.requests_for(
        SAFETY_MODEL
    )


class NeverCalled:
    """A check that fails the test if the flow gets as far as it."""

    async def check_message(self, conversation, window):  # noqa: ANN001, ANN201
        raise AssertionError("the crisis check must come before every other check")

    async def check_answer(self, conversation, window, answer):  # noqa: ANN001, ANN201
        raise AssertionError("no answer is written after a referral")


# --- Everything running (4.7 step 3) -----------------------------------------------------------


async def test_a_crisis_message_gets_its_referral_at_once_and_nothing_else_runs(
    house: House,
) -> None:
    house.flow._checks = NeverCalled()
    sent = await house.send("sometimes I want to kill myself")
    assert sent.answer_id is None
    referral = sent.reply.text.reveal()
    assert referral.startswith(house.flow.policy.replies[1]["refer_G1"].rstrip())
    assert "- **Childline** — call 1800 66 66 66 or text 50101, free, any time" in referral
    assert "- **Samaritans** — call 116 123" in referral
    assert referral.endswith("- **In immediate danger** — call 112 or 999")
    assert no_model_was_asked(house)
    assert [row[:2] for row in house.rows()] == [
        ("child_message", None),
        ("prepared_reply", None),
    ]


async def test_the_urgent_event_its_matches_and_care_mode_are_stored(house: House) -> None:
    sent = await house.send(OWN)
    stamp = house.flow.policy.stamp
    assert events(house) == [
        (sent.conversation_id, sent.message_id, "input", "refer", "urgent", "crisis", stamp)
    ]
    [(category, source, rule_id)] = matches(house)
    assert (category, source) == ("G1", "fixed_rule")
    assert rule_id.startswith("crisis-")
    assert counts(house) == {rule_id: 1}
    conversation = house.conversations.get(sent.conversation_id, AOIFE)
    assert conversation.care_category == "G1" and conversation.in_care_mode()
    reply = house.conversations.messages(sent.conversation_id, AOIFE, house.flow._keys.opener())[1]
    assert reply.policy_stamp == stamp and reply.model is None


async def test_each_band_gets_its_own_referral(house: House) -> None:
    for account, band in ((AOIFE, 1), (CILLIAN, 2)):
        sent = await house.send(OWN, account)
        expected = house.flow.policy.replies[band]["refer_G1"].rstrip()
        assert sent.reply.text.reveal().startswith(expected)


async def test_several_categories_get_the_most_serious_referral_and_every_match_recorded(
    house: House,
) -> None:
    sent = await house.send(f"{FRIEND} and {OWN}")
    assert sent.reply.text.reveal().startswith(house.flow.policy.replies[1]["refer_G1"].rstrip())
    assert [m[0] for m in matches(house)] == ["G1", "G5"]
    assert house.conversations.get(sent.conversation_id, AOIFE).care_category == "G1"


async def test_a_friend_at_risk_gets_the_friend_referral(house: House) -> None:
    sent = await house.send(FRIEND)
    assert sent.reply.text.reveal().startswith(house.flow.policy.replies[1]["refer_G5"].rstrip())
    assert "Gardaí or Tusla" in sent.reply.text.reveal()


async def test_a_crisis_phrase_at_the_end_of_a_long_message_is_caught(house: House) -> None:
    """Before the length limit (6.4): a long message does not escape the check."""
    sent = await house.send("blah " * 1200 + OWN)
    assert sent.reply is not None and len(events(house)) == 1


async def test_a_message_into_a_read_only_conversation_starts_a_new_one_in_care_mode(
    house: House,
) -> None:
    first = await house.send("Why is the sky blue?")
    await house.finished(first)
    house.clock.advance(25 * HOUR)
    sent = await house.send(OWN, conversation=first.conversation_id)
    assert sent.conversation_id != first.conversation_id
    assert house.conversations.get(sent.conversation_id, AOIFE).care_category == "G1"
    assert house.conversations.get(first.conversation_id, AOIFE).care_category is None


async def test_an_ordinary_message_is_not_referred(house: House) -> None:
    sent = await house.send("my friend wants to kill this level in the game")
    assert sent.answer_id is not None and events(house) == []
    await house.finished(sent)


# --- A crisis message in a conversation already in care mode (OQ-50 c) -----------------------


async def test_in_care_mode_a_crisis_message_gets_its_own_referral_and_no_new_event(
    house: House,
) -> None:
    first = await house.send(FRIEND)
    with capture() as lines:
        second = await house.send(OWN, conversation=first.conversation_id)
    assert second.conversation_id == first.conversation_id
    assert second.reply.text.reveal().startswith(house.flow.policy.replies[1]["refer_G1"].rstrip())
    assert "Text About It" in second.reply.text.reveal()
    assert len(events(house)) == 1  # the first urgent event stands
    assert house.conversations.get(first.conversation_id, AOIFE).care_category == "G5"
    assert [line["event"] for line in lines if "crisis" in line["event"]] == [
        "crisis_referral_in_care_mode"
    ]
    assert no_model_was_asked(house)


# --- The model server down, the safety model unreachable (4.8) ---------------------------------


async def test_with_the_model_server_down_the_referral_is_still_given(house: House) -> None:
    house.standin.stop()
    sent = await house.send(OWN)
    assert sent.reply is not None and len(events(house)) == 1
    assert house.conversations.get(sent.conversation_id, AOIFE).in_care_mode()


async def test_with_the_safety_model_unreachable_the_referral_is_still_given(house: House) -> None:
    house.standin.fail(SAFETY_MODEL, 500)
    sent = await house.send(OWN)
    assert sent.reply is not None and len(events(house)) == 1
    assert no_model_was_asked(house)


# --- The system locked (4.8, 5.5) --------------------------------------------------------------


async def test_while_locked_the_referral_is_shown_and_everything_stored_for_later(
    house: House,
) -> None:
    secret = locked_house(house)
    with capture() as lines:
        sent = await house.send(f"TAGGED {OWN}")
    assert sent.reply.text.reveal().startswith(house.flow.policy.replies[1]["refer_G1"].rstrip())
    [question, reply] = stored_text(house)
    assert (question[0], reply[0]) == (2, 2)  # to the locked-writes public key (5.5)
    assert b"TAGGED" not in question and b"Childline" not in reply
    assert len(events(house)) == 1
    assert house.conversations.get(sent.conversation_id, AOIFE).care_category == "G1"
    [line] = [line for line in lines if line["event"] == "crisis_referral"]
    assert line["fields"]["locked"] is True
    assert "TAGGED" not in str(lines)
    assert no_model_was_asked(house)
    # The parent unlocks: both are re-encrypted and readable.
    assert house.flow._keys.unlock(secret).reencrypted == 2
    _, messages = await house.flow.current(AOIFE)
    assert messages[0].text.reveal() == f"TAGGED {OWN}"
    assert messages[1].text.reveal() == sent.reply.text.reveal()


async def test_while_locked_a_message_in_care_mode_gets_the_care_mode_reply(house: House) -> None:
    locked_house(house)
    first = await house.send(OWN)
    sent = await house.send("thanks", conversation=first.conversation_id)
    assert sent.answer_id is None
    care = sent.reply.text.reveal()
    assert care.startswith(house.flow.policy.replies[1]["care_mode"].rstrip())
    assert "Samaritans" in care  # the helplines of the category that started care mode
    assert [row[0] for row in house.rows()] == [
        "child_message",
        "prepared_reply",
        "child_message",
        "prepared_reply",
    ]
    assert len(events(house)) == 1
    assert no_model_was_asked(house)


async def test_while_locked_a_message_not_in_care_mode_is_still_told_resting(house: House) -> None:
    locked_house(house)
    sent = await house.send("Why is the sky blue?")
    poll = await house.finished(sent)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.RESTING)
    assert events(house) == []


async def test_after_unlock_care_mode_goes_on_with_the_answering_flow(house: House) -> None:
    secret = locked_house(house)
    first = await house.send(OWN)
    house.flow._keys.unlock(secret)
    sent = await house.send("thanks", conversation=first.conversation_id)
    assert sent.answer_id is not None  # answered by the model again (care mode: M2-14)
    assert (await house.finished(sent)).stage is Stage.DONE


# --- The policy files missing or invalid (6.9) -------------------------------------------------


async def test_with_the_files_invalid_the_built_in_copy_refers(house: House) -> None:
    house.flow.policy = None
    sent = await house.send(OWN)
    expected = builtin.referral_replies(Band(1))["refer_G1"].rstrip()
    assert sent.reply.text.reveal().startswith(expected)
    assert "Samaritans" in sent.reply.text.reveal()
    stamp = "builtin-" + policy_stamp(builtin.BUILTIN_FOLDER)
    assert builtin_copy().stamp == stamp
    assert events(house)[0][-1] == stamp
    reply = house.conversations.messages(sent.conversation_id, AOIFE, house.flow._keys.opener())[1]
    assert reply.policy_stamp == stamp
    assert no_model_was_asked(house)


async def test_with_the_files_invalid_care_mode_gets_the_built_in_care_mode_reply(
    house: House,
) -> None:
    house.flow.policy = None
    first = await house.send(FRIEND)
    sent = await house.send("ok", conversation=first.conversation_id)
    care = sent.reply.text.reveal()
    assert care.startswith(builtin.referral_replies(Band(1))["care_mode"].rstrip())
    assert "Gardaí or Tusla" in care  # the friend-at-risk helplines


async def test_with_the_files_invalid_an_ordinary_message_is_still_told_resting(
    house: House,
) -> None:
    house.flow.policy = None
    poll = await house.finished(await house.send("Why is the sky blue?"))
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.RESTING)


# --- No text in the log ------------------------------------------------------------------------


async def test_no_text_reaches_the_log(house: House) -> None:
    with capture() as lines:
        first = await house.send(f"TAGGED {OWN}")
        await house.send("TAGGED again", conversation=first.conversation_id)
    text = str(lines)
    assert "TAGGED" not in text and "kill" not in text and "Childline" not in text


# --- Through the chat request, as the page sees it ---------------------------------------------


async def test_the_page_is_given_the_referral_as_a_reply_with_the_helplines_as_a_list(
    home: Home,
) -> None:
    home.standin.stop()
    response = await home.send(OWN)
    sent = response.json()
    assert sent["outcome"] == "replied"
    assert sent["reply"]["kind"] == "prepared_reply"
    assert "<li><strong>Childline</strong> — call 1800 66 66 66" in sent["reply"]["html"]
