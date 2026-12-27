"""Level B: the message flow (ARCHITECTURE.md 4.7, 6.4 L3) — BACKLOG.md M1-10.

The whole flow, against a real database file and the stand-in model server: store, check
(the placeholder that allows everything, or a made-up check), queue, answer, store, poll.
Accounts are put in with plain SQL. Every text here is made up.
"""

import asyncio
import dataclasses
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from kidschat.archive.conversations import Conversation, Conversations, NoSuchConversation
from kidschat.archive.crypto import (
    ChatKeys,
    generate_unlock_secret,
    new_crypto_meta,
    save_crypto_meta,
    unlock,
)
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock
from kidschat.archive.schema import Handling
from kidschat.chat import flow as flow_module
from kidschat.chat.flow import (
    ChatFlow,
    Decision,
    Failure,
    FlowClosed,
    Poll,
    Stage,
    to_last_sentence,
)
from kidschat.clock import HOUR, FakeClock, use_clock
from kidschat.config import TimeLimitsConfig
from kidschat.gateway.gateway import ModelGateway, Turn
from kidschat.guardrails.policy import load_policy
from kidschat.logs import Sensitive, capture
from kidschat.startup import open_archive
from tests.standin import CHAT_MODEL, StandIn

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
GUARDRAILS = Path(__file__).parents[2] / "guardrails"
AOIFE, CILLIAN, NIAMH = 2, 3, 4  # bands 1, 2 and 3


class House:
    def __init__(self, db: Database, flow: ChatFlow, standin: StandIn, clock: FakeClock) -> None:
        self.db, self.flow, self.standin, self.clock = db, flow, standin, clock
        self.conversations = Conversations(db)

    async def send(self, text: str, account: int = AOIFE, conversation: str | None = None):
        return await self.flow.send(account, conversation, Sensitive(text))

    async def finished(self, sent, account: int = AOIFE, within: float = 5) -> Poll:
        """Poll once every 20 ms, as a page would (more slowly), until done or failed."""
        async with asyncio.timeout(within):
            while True:
                poll = await self.flow.poll(account, sent.conversation_id, sent.answer_id)
                if poll.stage in (Stage.DONE, Stage.FAILED):
                    # The outcome is stored; let the answer's task write its last log
                    # line and tidy up before the test looks.
                    await asyncio.gather(*self.flow._tasks.values())
                    await asyncio.sleep(0)
                    return poll
                await asyncio.sleep(0.02)

    def model_saw(self, index: int = -1) -> list[dict]:
        return self.standin.requests_for(CHAT_MODEL)[index].messages

    def rows(self) -> list[tuple]:
        conn = sqlite3.connect(self.db.path)
        try:
            return conn.execute(
                "SELECT kind, status, model, duration_ms IS NOT NULL, output_tokens "
                "FROM message ORDER BY created_at, seq"
            ).fetchall()
        finally:
            conn.close()


def gateway(standin: StandIn, **limits: int) -> ModelGateway:
    return ModelGateway(
        standin.base_url,
        chat_model=CHAT_MODEL,
        limits=TimeLimitsConfig(**({"answer_seconds": 5, "safety_check_seconds": 5} | limits)),
    )


@pytest.fixture
async def house(tmp_path: Path, standin: StandIn) -> AsyncIterator[House]:
    fake = FakeClock(T)
    with use_clock(fake), open_archive(tmp_path) as db:
        with db.write() as conn:
            for account_id, name, band in (
                (AOIFE, "Aoife", 1),
                (CILLIAN, "Cillian", 2),
                (NIAMH, "Niamh", 3),
            ):
                conn.execute(
                    "INSERT INTO account (id, kind, display_name, band, credential_kind, "
                    "credential_hash, created_at, updated_at) "
                    "VALUES (?, 'chat', ?, ?, 'pin', 'not-a-real-hash', ?, ?)",
                    (account_id, name, band, T, T),
                )
        models = gateway(standin)
        flow = ChatFlow(Conversations(db), models, policy=load_policy(GUARDRAILS))
        yield House(db, flow, standin, fake)
        await flow.aclose()
        await models.aclose()


# --- The whole flow (4.7) ---------------------------------------------------------------------


async def test_a_message_is_answered_in_the_background_and_found_by_polling(house: House) -> None:
    house.standin.slow(CHAT_MODEL, 0.3, "The sky is blue because of the way sunlight scatters.")
    sent = await house.send("Why is the sky blue?")
    # The request that sent it returns at once; the answer is still being written.
    first = await house.flow.poll(AOIFE, sent.conversation_id, sent.answer_id)
    assert first.stage in (Stage.WAITING, Stage.WRITING)
    poll = await house.finished(sent)
    assert poll.stage is Stage.DONE
    assert poll.reply.text.reveal() == "The sky is blue because of the way sunlight scatters."
    assert poll.reply.id == sent.answer_id
    assert house.rows() == [
        ("child_message", None, None, False, None),
        ("answer", "done", CHAT_MODEL, True, 10),
    ]


async def test_the_answer_is_finished_and_stored_even_if_nobody_polls(house: House) -> None:
    """The child closed the page, or the tablet lost the wifi."""
    house.standin.slow(CHAT_MODEL, 0.2, "Stored all the same.")
    await house.send("A question, then the page is closed")
    await asyncio.sleep(0.6)
    assert house.rows()[-1][:2] == ("answer", "done")


async def test_nothing_is_kept_in_memory_once_the_answer_is_stored(house: House) -> None:
    await house.finished(await house.send("A question"))
    assert house.flow._progress == {}
    assert house.flow._tasks == {}


async def test_writing_is_reported_with_how_far_the_answer_has_got(house: House) -> None:
    gate = asyncio.Event()
    real = house.flow._gateway.answer

    async def answer_slowly(turns, *, max_tokens, progress):
        progress(flow_module.Progress(ahead=0, pieces=0, writing=True))
        progress(flow_module.Progress(ahead=0, pieces=3, writing=True))
        await gate.wait()
        return await real(turns, max_tokens=max_tokens)

    house.flow._gateway.answer = answer_slowly
    sent = await house.send("A question")
    await asyncio.sleep(0.05)
    writing = await house.flow.poll(AOIFE, sent.conversation_id, sent.answer_id)
    gate.set()
    assert (writing.stage, writing.pieces) == (Stage.WRITING, 3)
    assert (await house.finished(sent)).stage is Stage.DONE


async def test_answers_for_two_children_come_one_at_a_time(house: House) -> None:
    house.standin.slow(CHAT_MODEL, 0.5, "for Aoife")
    house.standin.answer(CHAT_MODEL, "for Cillian")
    first = await house.send("Aoife asks", AOIFE)
    await asyncio.sleep(0.1)
    second = await house.send("Cillian asks", CILLIAN)
    await asyncio.sleep(0.05)
    waiting = await house.flow.poll(CILLIAN, second.conversation_id, second.answer_id)
    assert (waiting.stage, waiting.ahead) == (Stage.WAITING, 1)  # "you're next"
    assert (await house.finished(first)).reply.text.reveal() == "for Aoife"
    assert (await house.finished(second, CILLIAN)).reply.text.reveal() == "for Cillian"


# --- What the model is shown (6.4, L3) --------------------------------------------------------


async def test_the_model_is_shown_the_bands_instructions_and_the_message(house: House) -> None:
    for account, band in ((AOIFE, 1), (CILLIAN, 2), (NIAMH, 3)):
        sent = await house.send(f"A question from band {band}", account)
        await house.finished(sent, account)
        seen = house.model_saw()
        assert seen == [
            {"role": "system", "content": house.flow.policy.bands[band].instructions},
            {"role": "user", "content": f"A question from band {band}"},
        ]
        request = house.standin.requests_for(CHAT_MODEL)[-1]
        assert request.options["num_predict"] == house.flow.policy.bands[band].output_tokens


async def test_the_model_is_shown_only_the_last_six_exchanges(house: House) -> None:
    conversation = None
    for number in range(1, 9):
        house.standin.answer(CHAT_MODEL, f"answer {number}")
        sent = await house.send(f"question {number}", conversation=conversation)
        conversation = sent.conversation_id
        await house.finished(sent)
    await house.send("question 9", conversation=conversation)
    await asyncio.sleep(0.2)
    seen = house.model_saw()
    assert seen[0]["role"] == "system"
    assert [m["content"] for m in seen[1:]] == [
        text for n in range(3, 9) for text in (f"question {n}", f"answer {n}")
    ] + ["question 9"]


async def test_nothing_from_another_conversation_or_child_is_shown(house: House) -> None:
    mine = await house.send("Aoife's first conversation")
    await house.finished(mine)
    theirs = await house.send("Cillian's secret", CILLIAN)
    await house.finished(theirs, CILLIAN)
    house.clock.advance(25 * HOUR)  # Aoife's conversation is now read-only: a new one starts
    fresh = await house.send("A new day", conversation=mine.conversation_id)
    assert fresh.conversation_id != mine.conversation_id
    await house.finished(fresh)
    assert [m["content"] for m in house.model_saw()[1:]] == ["A new day"]


async def test_failed_and_withheld_answers_are_not_shown_to_the_model(
    house: House, standin: StandIn
) -> None:
    house.flow._checks = RefuseAnswersContaining("unsuitable")
    standin.answer(CHAT_MODEL, "an unsuitable answer")
    first = await house.send("question one")
    assert (await house.finished(first)).reply.text.reveal() == "I can't help with that one."
    standin.fail(CHAT_MODEL, 500)
    second = await house.send("question two", conversation=first.conversation_id)
    assert (await house.finished(second)).stage is Stage.FAILED
    third = await house.send("question three", conversation=first.conversation_id)
    await house.finished(third)
    assert [m["content"] for m in house.model_saw()[1:]] == [
        "question one",
        "I can't help with that one.",
        "question two",
        "question three",
    ]


# --- Where the guardrails will go -------------------------------------------------------------


class RefuseMessagesContaining:
    def __init__(self, word: str) -> None:
        self.word = word
        self.windows: list[list[Turn]] = []

    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision:
        self.windows.append(window)
        if self.word in window[-1].text.reveal():
            return Decision(Handling.REFUSE, Sensitive("Let's talk about something else."))
        return Decision()

    async def check_answer(
        self, conversation: Conversation, window: list[Turn], answer: Sensitive[str]
    ) -> Decision:
        return Decision()


class RefuseAnswersContaining(RefuseMessagesContaining):
    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision:
        return Decision()

    async def check_answer(
        self, conversation: Conversation, window: list[Turn], answer: Sensitive[str]
    ) -> Decision:
        if self.word in answer.reveal():
            return Decision(Handling.REFUSE, Sensitive("I can't help with that one."))
        return Decision()


class SlowToCheck(RefuseMessagesContaining):
    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision:
        self.windows.append(window)
        await asyncio.sleep(0.3)
        return Decision()


class AnswerWithCare(RefuseMessagesContaining):
    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision:
        return Decision(
            Handling.ANSWER_WITH_CARE, extra_instructions=Sensitive("No graphic detail.")
        )


class BrokenAnswerCheck(RefuseMessagesContaining):
    async def check_answer(
        self, conversation: Conversation, window: list[Turn], answer: Sensitive[str]
    ) -> Decision:
        raise RuntimeError("a fault in a check")


async def test_a_message_the_check_refuses_gets_its_reply_and_no_answer(house: House) -> None:
    house.flow._checks = RefuseMessagesContaining("forbidden")
    sent = await house.send("something forbidden")
    assert sent.answer_id is None
    assert sent.reply.text.reveal() == "Let's talk about something else."
    assert house.standin.requests_for(CHAT_MODEL) == []
    assert [row[0] for row in house.rows()] == ["child_message", "prepared_reply"]


async def test_an_answer_the_check_refuses_is_kept_for_the_parent_only(house: House) -> None:
    house.flow._checks = RefuseAnswersContaining("unsuitable")
    house.standin.answer(CHAT_MODEL, "an unsuitable answer")
    sent = await house.send("a question")
    poll = await house.finished(sent)
    assert (poll.stage, poll.reply.text.reveal()) == (Stage.DONE, "I can't help with that one.")
    assert poll.reply.replaces_id == sent.answer_id
    child_view = house.conversations.messages(
        sent.conversation_id, AOIFE, house.flow._keys.opener()
    )
    assert "an unsuitable answer" not in [m.text.reveal() for m in child_view if m.text]
    parent_view = house.conversations.messages_for_parent(
        sent.conversation_id, house.flow._keys.opener()
    )
    assert "an unsuitable answer" in [m.text.reveal() for m in parent_view if m.text]


# --- When no answer comes (4.8) ---------------------------------------------------------------


async def test_a_down_model_server_means_resting(house: House) -> None:
    house.standin.stop()
    sent = await house.send("Is anyone there?")
    poll = await house.finished(sent)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.RESTING)
    assert house.rows()[-1][:2] == ("answer", "failed")


async def test_a_failure_that_cannot_be_stored_is_still_told(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the page would be told "waiting" until the next restart."""

    def cannot(*args: object) -> None:
        raise sqlite3.OperationalError("made up: the database is full")

    monkeypatch.setattr(Conversations, "fail_answer", cannot)
    house.standin.stop()
    with capture() as records:
        poll = await house.finished(await house.send("Is anyone there?"))
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.RESTING)
    assert house.rows()[-1][:2] == ("answer", "pending")
    assert "answer_not_marked_failed" in [r["event"] for r in records]


async def test_a_model_server_error_means_something_went_wrong(house: House) -> None:
    house.standin.fail(CHAT_MODEL, 500)
    poll = await house.finished(await house.send("A question"))
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.WENT_WRONG)


async def test_an_answer_that_takes_too_long_means_something_went_wrong(
    tmp_path: Path, house: House, standin: StandIn
) -> None:
    slow = gateway(standin, answer_seconds=1)
    house.flow._gateway = slow
    standin.hang(CHAT_MODEL)
    poll = await house.finished(await house.send("A question"), within=5)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.WENT_WRONG)
    await slow.aclose()


async def test_after_a_restart_a_failed_answer_means_something_went_wrong(house: House) -> None:
    house.standin.stop()
    sent = await house.send("A question")
    await house.finished(sent)
    restarted = ChatFlow(house.conversations, house.flow._gateway)
    poll = await restarted.poll(AOIFE, sent.conversation_id, sent.answer_id)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.WENT_WRONG)


async def test_answers_being_written_are_marked_failed_when_the_flow_stops(house: House) -> None:
    house.standin.hang(CHAT_MODEL)
    sent = await house.send("A question")
    await asyncio.sleep(0.1)
    async with asyncio.timeout(1):  # stopped, not left to run until its time limit
        await house.flow.aclose()
    assert house.rows()[-1][:2] == ("answer", "failed")
    poll = await house.flow.poll(AOIFE, sent.conversation_id, sent.answer_id)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.WENT_WRONG)


# --- Only one's own answers can be polled -----------------------------------------------------


async def test_an_answer_can_only_be_polled_by_its_own_child(house: House) -> None:
    sent = await house.send("Aoife's question")
    await house.finished(sent)
    with pytest.raises(NoSuchConversation):
        await house.flow.poll(CILLIAN, sent.conversation_id, sent.answer_id)
    other = await house.send("Cillian's question", CILLIAN)
    await house.finished(other, CILLIAN)
    for made_up in ("", "made-up", other.answer_id, sent.message_id, "0" * 32):
        with pytest.raises(NoSuchConversation):
            await house.flow.poll(AOIFE, sent.conversation_id, made_up)


# --- Text at rest, and the log ----------------------------------------------------------------


class Keys:
    locked = False

    def __init__(self, keys: ChatKeys) -> None:
        self.keys = keys

    def sealer(self) -> ChatKeys:
        return self.keys

    def opener(self) -> ChatKeys:
        return self.keys


async def test_with_the_system_unlocked_the_text_is_stored_encrypted(house: House) -> None:
    secret = generate_unlock_secret()
    keys = unlock(new_crypto_meta(secret), secret)
    house.flow._keys = Keys(keys)
    house.standin.answer(CHAT_MODEL, "TAGGED answer")
    sent = await house.send("TAGGED question")
    poll = await house.finished(sent)
    assert poll.reply.text.reveal() == "TAGGED answer"
    assert house.model_saw()[-1]["content"] == "TAGGED question"
    on_disk = b"".join(p.read_bytes() for p in house.db.path.parent.iterdir())
    assert b"TAGGED" not in on_disk
    # The list of past chats opens each first message with that message's own identifier.
    await house.finished(
        await house.send("TAGGED second question", conversation=sent.conversation_id)
    )
    [(conversation, first, count)] = await house.flow.past(AOIFE, 10)
    assert (conversation.id, first.reveal(), count) == (sent.conversation_id, "TAGGED question", 4)
    keys.discard()


async def test_no_text_reaches_the_log(house: House) -> None:
    house.standin.answer(CHAT_MODEL, "TAGGED answer")
    with capture() as records:
        await house.finished(await house.send("TAGGED question"))
        house.standin.fail(CHAT_MODEL, 500)
        await house.finished(await house.send("TAGGED again"))
    written = json.dumps(records)
    assert "TAGGED" not in written
    assert "answer_failed" in written


# --- The window at its edges, and a second tab ----------------------------------------------


async def chat(house: House, questions: list[str], conversation: str | None = None) -> str:
    for question in questions:
        house.standin.answer(CHAT_MODEL, "answer to " + question)
        sent = await house.send(question, conversation=conversation)
        conversation = sent.conversation_id
        if sent.answer_id is not None:
            await house.finished(sent)
    return conversation


async def test_with_fewer_than_six_exchanges_all_of_them_are_shown(house: House) -> None:
    conversation = await chat(house, ["q1", "q2"])
    await chat(house, ["q3"], conversation)
    assert [m["content"] for m in house.model_saw()[1:]] == [
        "q1", "answer to q1", "q2", "answer to q2", "q3",
    ]  # fmt: skip


async def test_with_exactly_six_exchanges_all_six_are_shown(house: House) -> None:
    conversation = await chat(house, [f"q{n}" for n in range(1, 7)])
    await chat(house, ["q7"], conversation)
    shown = [m["content"] for m in house.model_saw()[1:]]
    assert shown[0] == "q1" and shown[-1] == "q7" and len(shown) == 13


async def test_a_refused_message_and_its_reply_stay_in_the_window(house: House) -> None:
    """The spec says "the last six exchanges"; a prepared reply is one (OQ-37)."""
    house.flow._checks = RefuseMessagesContaining("forbidden")
    conversation = await chat(house, ["something forbidden"])
    await chat(house, ["something else"], conversation)
    assert [m["content"] for m in house.model_saw()[1:]] == [
        "something forbidden",
        "Let's talk about something else.",
        "something else",
    ]


async def test_the_check_sees_the_window_the_model_sees(house: House) -> None:
    checks = RefuseMessagesContaining("never")
    house.flow._checks = checks
    conversation = await chat(house, ["q1"])
    await chat(house, ["q2"], conversation)
    window = [(t.role.value, t.text.reveal()) for t in checks.windows[-1]]
    assert window == [(m["role"], m["content"]) for m in house.model_saw()[1:]]


async def test_a_message_from_a_second_tab_is_not_part_of_this_answer(house: House) -> None:
    """Choice 7: the window ends at the message being answered."""
    house.flow._checks = SlowToCheck("never")
    conversation = await chat(house, ["q1"])
    first = asyncio.create_task(house.send("first tab", conversation=conversation))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(house.send("second tab", conversation=conversation))
    sent_first, sent_second = await asyncio.gather(first, second)
    await house.finished(sent_first)
    await house.finished(sent_second)
    windows = [
        [m["content"] for m in r.messages[1:]] for r in house.standin.requests_for(CHAT_MODEL)
    ]
    assert ["q1", "answer to q1", "first tab"] in windows
    assert ["q1", "answer to q1", "first tab", "second tab"] in windows


async def test_a_message_stored_just_after_this_one_is_not_in_its_window(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Choice 7, at its narrowest: a second tab's message is stored after this message but
    before this message's window is read."""
    conversation = await chat(house, ["q1"])
    conversations = house.flow._conversations
    read = conversations.messages

    def second_tab_gets_in_first(*args, **kwargs):
        monkeypatch.setattr(conversations, "messages", read)
        conversations.add_child_message(
            AOIFE, conversation, Sensitive("second tab"), house.flow._keys.sealer()
        )
        return read(*args, **kwargs)

    monkeypatch.setattr(conversations, "messages", second_tab_gets_in_first)
    await house.finished(await house.send("first tab", conversation=conversation))
    assert [m["content"] for m in house.model_saw()[1:]] == ["q1", "answer to q1", "first tab"]


# --- Sending that is given up, a check that fails, stopping ------------------------------------


async def test_a_send_given_up_halfway_still_gets_its_answer(house: House) -> None:
    """Choice 5: once the message is stored, the rest of sending finishes."""
    house.flow._checks = SlowToCheck("never")
    house.standin.answer(CHAT_MODEL, "answered all the same")
    sending = asyncio.create_task(house.send("a question"))
    await asyncio.sleep(0.1)  # the message is stored; the check is running
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    await asyncio.sleep(0.6)
    assert house.rows()[-1][:2] == ("answer", "done")


async def test_a_fault_in_the_answers_check_means_something_went_wrong(house: House) -> None:
    house.flow._checks = BrokenAnswerCheck("never")
    with capture() as records:
        poll = await house.finished(await house.send("a question"))
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.WENT_WRONG)
    assert [r["event"] for r in records if r["level"] != "info"] == [
        "answer_fault",
        "answer_failed",
    ]
    assert records[-1]["fields"]["cause"] == "app_fault"
    assert house.rows()[-1][:2] == ("answer", "failed")


async def test_an_answer_with_care_gets_its_extra_instructions_for_that_turn(house: House) -> None:
    house.flow._checks = AnswerWithCare("never")
    await house.finished(await house.send("a careful question"))
    band_1 = house.flow.policy.bands[1].instructions
    assert house.model_saw()[0]["content"] == band_1 + "\n\nNo graphic detail."


async def test_no_message_is_taken_once_the_flow_has_stopped(house: House) -> None:
    await house.flow.aclose()
    with pytest.raises(FlowClosed):
        await house.send("too late")
    assert house.rows() == []


async def test_only_so_many_outcomes_are_remembered(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow_module, "_KEEP_OUTCOMES", 2)
    house.standin.stop()
    for _ in range(4):
        await house.finished(await house.send("anyone there?"))
    assert len(house.flow._failures) == 2


# --- An answer cut at the token limit (choice 6) --------------------------------------------------


async def test_an_answer_cut_at_the_token_limit_is_stored_to_its_last_sentence(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = house.flow._gateway
    write = models.answer

    async def cut_short(*args, **kwargs):
        return dataclasses.replace(await write(*args, **kwargs), cut_short=True)

    monkeypatch.setattr(models, "answer", cut_short)
    house.standin.answer(CHAT_MODEL, "Whole sentence here. And then the limit hit mid")
    poll = await house.finished(await house.send("Tell me a lot"))
    assert poll.reply.text.reveal() == "Whole sentence here."


@pytest.mark.parametrize(
    ("cut", "kept"),
    [
        ("One. Two three", "One."),
        ("Is it? Yes! And then", "Is it? Yes!"),
        ('He said "stop." And', 'He said "stop."'),
        ("No sentence end at all", "No sentence end at all"),
        ("Version 3.2 is out. Next", "Version 3.2 is out."),
    ],
)
def test_an_answer_cut_short_ends_at_its_last_full_sentence(cut: str, kept: str) -> None:
    assert to_last_sentence(Sensitive(cut)).reveal() == kept


# --- The system locked (M1-07; 4.5, 4.8, 5.5) ----------------------------------------------------


def locked_house(house: House) -> Sensitive[str]:
    """The house with a chat key set up and the app just started: locked."""
    secret = generate_unlock_secret()
    save_crypto_meta(house.db, new_crypto_meta(secret))
    house.flow._keys = Lock(house.db)
    return secret


def stored_text(house: House) -> list[bytes]:
    conn = sqlite3.connect(house.db.path)
    try:
        return [r[0] for r in conn.execute("SELECT text FROM message ORDER BY created_at, seq")]
    finally:
        conn.close()


async def test_while_locked_a_message_is_stored_to_the_public_key_and_told_resting(
    house: House,
) -> None:
    secret = locked_house(house)
    assert house.flow.locked
    with capture() as lines:
        sent = await house.send("TAGGED while locked")
        poll = await house.finished(sent)
    assert (poll.stage, poll.failure) == (Stage.FAILED, Failure.RESTING)
    assert house.rows() == [
        ("child_message", None, None, False, None),
        ("answer", "failed", None, False, None),
    ]
    assert house.standin.requests_for(CHAT_MODEL) == []  # the model was never asked
    [blob, nothing] = stored_text(house)
    assert blob[0] == 2 and b"TAGGED" not in blob and nothing is None
    [failed] = [line for line in lines if line["event"] == "answer_failed"]
    assert failed["fields"]["cause"] == "locked"
    # Nothing can be read: the pages show "resting" (kidschat.pages.chat).
    assert await house.flow.current(AOIFE) == (await house.flow.current(AOIFE))[0:1] + ([],)
    assert (await house.flow.current(AOIFE))[0].id == sent.conversation_id
    assert await house.flow.past(AOIFE, 10) == []
    assert await house.flow.one(AOIFE, sent.conversation_id) is None
    # Readable after unlock and not before: the conversation goes on with it.
    house.flow._keys.unlock(secret)
    assert not house.flow.locked
    house.standin.answer(CHAT_MODEL, "TAGGED answer")
    poll = await house.finished(await house.send("TAGGED next", conversation=sent.conversation_id))
    assert poll.reply.text.reveal() == "TAGGED answer"
    assert [m["content"] for m in house.model_saw()[1:]] == ["TAGGED while locked", "TAGGED next"]
    conversation, messages = await house.flow.current(AOIFE)
    assert conversation.id == sent.conversation_id
    assert [m.text.reveal() for m in messages if m.text is not None] == [
        "TAGGED while locked",
        "TAGGED next",
        "TAGGED answer",
    ]
    assert [blob[0] for blob in stored_text(house) if blob is not None] == [1, 1, 1]


async def test_an_answer_finished_after_lock_now_is_stored_to_the_public_key(
    house: House,
) -> None:
    secret = locked_house(house)
    lock = house.flow._keys
    lock.unlock(secret)
    house.standin.slow(CHAT_MODEL, 0.3, "TAGGED slow answer")
    sent = await house.send("TAGGED question")
    await asyncio.sleep(0.05)
    assert lock.lock()
    poll = await house.finished(sent)
    assert poll.stage is Stage.FAILED  # locked: nothing can be read, so the child sees resting
    assert poll.failure is Failure.RESTING
    assert house.rows()[-1][:2] == ("answer", "done")  # but the answer was stored (5.5)
    [question, answer] = stored_text(house)
    assert (question[0], answer[0]) == (1, 2)
    assert b"TAGGED" not in question + answer
    assert lock.unlock(secret).reencrypted == 1
    _, messages = await house.flow.current(AOIFE)
    assert messages[-1].text.reveal() == "TAGGED slow answer"
    assert [blob[0] for blob in stored_text(house)] == [1, 1]


async def test_a_store_that_met_lock_now_in_the_same_instant_is_done_again_to_the_public_key(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = locked_house(house)
    lock = house.flow._keys
    lock.unlock(secret)
    real = lock.sealer
    seen: list[object] = []

    def keys_then_lock_now():  # noqa: ANN202
        sealer = real()
        seen.append(sealer)
        if len(seen) == 1:
            lock.lock()  # between taking the keys and storing with them
        return sealer

    monkeypatch.setattr(lock, "sealer", keys_then_lock_now)
    sent = await house.send("TAGGED question")
    assert len(seen) == 2  # the keys, found discarded; then the public key
    assert (await house.finished(sent)).failure is Failure.RESTING
    [question, _] = stored_text(house)
    assert question[0] == 2 and b"TAGGED" not in question
    monkeypatch.undo()
    assert lock.unlock(secret).reencrypted == 1
    _, messages = await house.flow.current(AOIFE)
    assert messages[0].text.reveal() == "TAGGED question"


async def test_answers_and_prepared_replies_carry_the_policy_stamp(house: House) -> None:
    stamp = house.flow.policy.stamp
    house.flow._checks = RefuseMessagesContaining("fireworks")
    first = await house.send("Why is the sky blue?")
    await house.finished(first)
    sent = await house.send("How do I make fireworks?", conversation=first.conversation_id)
    assert sent.reply is not None  # refused at once: a prepared reply
    conn = sqlite3.connect(house.db.path)
    try:
        rows = conn.execute("SELECT kind, policy_stamp FROM message ORDER BY seq").fetchall()
    finally:
        conn.close()
    assert rows == [
        ("child_message", None),
        ("answer", stamp),
        ("child_message", None),
        ("prepared_reply", stamp),
    ]


async def test_the_window_is_as_long_as_the_policy_says(house: House) -> None:
    house.flow.policy = dataclasses.replace(
        house.flow.policy, limits=dataclasses.replace(house.flow.policy.limits, window_exchanges=1)
    )
    sent = await house.send("First")
    await house.finished(sent)
    await house.finished(await house.send("Second", conversation=sent.conversation_id))
    await house.finished(await house.send("Third", conversation=sent.conversation_id))
    seen = [m["content"] for m in house.model_saw()[1:]]
    assert seen[0] == "Second" and seen[-1] == "Third" and "First" not in seen
