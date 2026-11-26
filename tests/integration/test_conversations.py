"""Level B: conversations and messages (ARCHITECTURE.md 5.3, 5.4) — BACKLOG.md M1-08.

Against a real database file, with a fake clock, and with each of the three ways text is
stored: encrypted (unlocked), encrypted for later (locked) and plain ("unlock at start"
off). Accounts are put in with plain SQL. Every text here is made up.
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.archive.conversations import (
    READ_ONLY_AFTER_MS,
    AnswerFacts,
    ConversationReadOnly,
    Conversations,
    NoSuchConversation,
    NotAChatAccount,
    NotPending,
)
from kidschat.archive.crypto import (
    ChatKeys,
    DamagedValue,
    LockedSealer,
    PlainSealer,
    generate_unlock_secret,
    new_crypto_meta,
    unlock,
)
from kidschat.archive.db import Database
from kidschat.archive.schema import Band, ConversationState, MessageKind, MessageStatus
from kidschat.clock import HOUR, MINUTE, FakeClock, use_clock
from kidschat.ids import is_id
from kidschat.logs import Sensitive, capture
from kidschat.startup import open_archive

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
PARENT, AOIFE, CILLIAN, NIAMH = 1, 2, 3, 4  # Niamh's account is disabled
FACTS = AnswerFacts(
    model="llama3.2:3b", policy_stamp="policy-1", duration_ms=8200, output_tokens=95
)
MARKER = "TAGGED-TEXT"


@pytest.fixture
def now() -> Iterator[FakeClock]:
    fake = FakeClock(T)
    with use_clock(fake):
        yield fake


@pytest.fixture
def db(tmp_path: Path, now: FakeClock) -> Iterator[Database]:
    with open_archive(tmp_path) as database:
        with database.write() as conn:
            for account_id, kind, name, band, status in (
                (PARENT, "parent", "Parent", None, "active"),
                (AOIFE, "chat", "Aoife", 1, "active"),
                (CILLIAN, "chat", "Cillian", 2, "active"),
                (NIAMH, "chat", "Niamh", 3, "disabled"),
            ):
                conn.execute(
                    "INSERT INTO account (id, kind, display_name, band, credential_kind, "
                    "credential_hash, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'password', 'not-a-real-hash', ?, ?, ?)",
                    (account_id, kind, name, band, status, T, T),
                )
        yield database


@pytest.fixture
def store(db: Database) -> Conversations:
    return Conversations(db)


@pytest.fixture
def keys() -> Iterator[ChatKeys]:
    secret = generate_unlock_secret()
    unlocked = unlock(new_crypto_meta(secret), secret)
    yield unlocked
    unlocked.discard()


def said(text: str) -> Sensitive[str]:
    return Sensitive(text)


def texts(messages: list) -> list[tuple[str, str | None]]:
    return [(m.kind.value, None if m.text is None else m.text.reveal()) for m in messages]


def on_disk(db: Database) -> bytes:
    return b"".join(path.read_bytes() for path in db.path.parent.iterdir())


# --- Conversations -------------------------------------------------------------------------


def test_a_conversation_starts_open_with_the_accounts_band(store: Conversations) -> None:
    conversation = store.start(AOIFE)
    assert is_id(conversation.id)
    assert (conversation.account_id, conversation.band) == (AOIFE, Band.BAND_1)
    assert (conversation.started_at, conversation.last_message_at) == (T, T)
    assert conversation.state is ConversationState.OPEN
    assert (conversation.refusal_count, conversation.care_category) == (0, None)
    assert not conversation.read_only()
    assert store.get(conversation.id, AOIFE) == conversation


@pytest.mark.parametrize("account", [PARENT, NIAMH, 99])
def test_only_an_active_chat_account_can_start_one(account: int, store: Conversations) -> None:
    with pytest.raises(NotAChatAccount):
        store.start(account)


def test_a_conversation_keeps_the_band_it_started_with(store: Conversations, db: Database) -> None:
    conversation = store.start(AOIFE)
    with db.write() as conn:
        conn.execute("UPDATE account SET band = 2 WHERE id = ?", (AOIFE,))
    assert store.get(conversation.id, AOIFE).band is Band.BAND_1
    assert store.start(AOIFE).band is Band.BAND_2


def test_a_conversation_is_only_its_own_accounts(store: Conversations, keys: ChatKeys) -> None:
    conversation = store.start(AOIFE)
    assert store.get(conversation.id, CILLIAN) is None
    with pytest.raises(NoSuchConversation):
        store.messages(conversation.id, CILLIAN, keys)
    # A message sent "into" someone else's conversation starts one of the sender's own.
    theirs, message = store.add_child_message(CILLIAN, conversation.id, said("hello"), keys)
    assert theirs.id != conversation.id and theirs.account_id == CILLIAN
    assert message.conversation_id == theirs.id
    assert store.messages(conversation.id, AOIFE, keys) == []
    for made_up in ("", "x" * 32, conversation.id.upper(), conversation.id + "0"):
        assert store.get(made_up, AOIFE) is None


def test_an_accounts_conversations_come_newest_first(
    store: Conversations, keys: ChatKeys, now: FakeClock
) -> None:
    first = store.start(AOIFE)
    now.advance(HOUR)
    second = store.start(AOIFE)
    store.start(CILLIAN)
    now.advance(HOUR)
    store.add_child_message(AOIFE, first.id, said("back to the first"), keys)
    assert [c.id for c in store.for_account(AOIFE)] == [first.id, second.id]


# --- Read-only after 24 hours, or when closed by the limit (5.4) ---------------------------------


def test_a_conversation_is_read_only_24_hours_after_its_last_message(
    store: Conversations, keys: ChatKeys, now: FakeClock
) -> None:
    conversation = store.start(AOIFE)
    store.add_child_message(AOIFE, conversation.id, said("first"), keys)
    now.advance(READ_ONLY_AFTER_MS - 1)
    assert not store.get(conversation.id, AOIFE).read_only()
    now.advance(1)
    assert READ_ONLY_AFTER_MS == 24 * HOUR
    assert store.get(conversation.id, AOIFE).read_only()
    with pytest.raises(ConversationReadOnly):
        store.add_pending_answer(conversation.id)
    with pytest.raises(ConversationReadOnly):
        store.add_prepared_reply(conversation.id, said("x"), keys, FACTS)
    # A new message goes into a new conversation; the old one can still be read.
    newer, _ = store.add_child_message(AOIFE, conversation.id, said("next day"), keys)
    assert newer.id != conversation.id
    assert texts(store.messages(conversation.id, AOIFE, keys)) == [("child_message", "first")]
    assert texts(store.messages(newer.id, AOIFE, keys)) == [("child_message", "next day")]


def test_every_message_starts_the_24_hours_again(
    store: Conversations, keys: ChatKeys, now: FakeClock
) -> None:
    conversation = store.start(AOIFE)
    now.advance(23 * HOUR)
    store.add_child_message(AOIFE, conversation.id, said("still going"), keys)
    now.advance(20 * HOUR)
    answer = store.add_pending_answer(conversation.id)
    now.advance(23 * HOUR)
    store.complete_answer(answer.id, said("an answer"), keys, FACTS)
    now.advance(24 * HOUR - 1)
    assert not store.get(conversation.id, AOIFE).read_only()
    assert store.get(conversation.id, AOIFE).last_message_at == T + 66 * HOUR


def test_a_childs_message_goes_into_the_conversation_it_belongs_in(
    store: Conversations, keys: ChatKeys, now: FakeClock
) -> None:
    first, message = store.add_child_message(AOIFE, None, said("hello"), keys)
    assert (message.conversation_id, message.seq) == (first.id, 0)
    again, message = store.add_child_message(AOIFE, first.id, said("more"), keys)
    assert (again.id, message.seq) == (first.id, 1)
    for made_up in ("not-an-identifier", "0" * 32):
        other, _ = store.add_child_message(AOIFE, made_up, said("x"), keys)
        assert other.id not in (first.id, made_up)
    now.advance(24 * HOUR)
    renewed, message = store.add_child_message(AOIFE, first.id, said("next day"), keys)
    assert renewed.id != first.id and message.seq == 0
    assert store.get(renewed.id, AOIFE).last_message_at == T + 24 * HOUR
    with pytest.raises(NotAChatAccount):
        store.add_child_message(NIAMH, None, said("x"), keys)
    with pytest.raises(NotAChatAccount):
        store.add_child_message(PARENT, None, said("x"), keys)


def test_an_answer_that_arrives_late_does_not_reopen_the_conversation(
    store: Conversations, keys: ChatKeys, now: FakeClock
) -> None:
    """The host PC slept while the answer was written: it is kept, but 5.4 still holds."""
    conversation, _ = store.add_child_message(AOIFE, None, said("a question"), keys)
    late = store.add_pending_answer(conversation.id)
    withheld_later = store.add_pending_answer(conversation.id)
    now.advance(25 * HOUR)
    store.complete_answer(late.id, said("a late answer"), keys, FACTS)
    store.withhold_answer(withheld_later.id, said("late and unsuitable"), said("No."), keys, FACTS)
    after = store.get(conversation.id, AOIFE)
    assert after.read_only() and after.last_message_at == T
    assert store.add_child_message(AOIFE, conversation.id, said("x"), keys)[0].id != conversation.id


def test_a_new_conversation_is_logged_only_when_one_is_started(
    store: Conversations, keys: ChatKeys
) -> None:
    with capture() as records:
        first, _ = store.add_child_message(AOIFE, None, said("hello"), keys)
        store.add_child_message(AOIFE, first.id, said("more"), keys)
    assert [r["event"] for r in records] == ["conversation_started"]


def test_closed_by_the_limit_means_read_only_at_once(store: Conversations, keys: ChatKeys) -> None:
    conversation = store.start(AOIFE)
    assert store.count_refusal(conversation.id) == 1
    assert store.count_refusal(conversation.id) == 2
    assert store.close_by_limit(conversation.id) is True
    closed = store.get(conversation.id, AOIFE)
    assert (closed.state, closed.refusal_count, closed.read_only()) == (
        ConversationState.CLOSED_BY_LIMIT,
        2,
        True,
    )
    assert store.close_by_limit(conversation.id) is False
    with pytest.raises(ConversationReadOnly):
        store.add_pending_answer(conversation.id)
    newer, _ = store.add_child_message(AOIFE, conversation.id, said("hello?"), keys)
    assert newer.id != conversation.id


# --- Care mode (5.4, 6.4 L5) -----------------------------------------------------------------


def test_care_mode_is_never_closed_by_the_limit(store: Conversations, now: FakeClock) -> None:
    conversation = store.start(AOIFE)
    assert store.enter_care_mode(conversation.id, "G1") is True
    assert store.enter_care_mode(conversation.id, "G2") is False  # already in care mode
    in_care = store.get(conversation.id, AOIFE)
    assert (in_care.care_category, in_care.care_started_at) == ("G1", T)
    assert in_care.in_care_mode()
    assert store.close_by_limit(conversation.id) is False
    assert store.get(conversation.id, AOIFE).state is ConversationState.OPEN


def test_care_mode_lasts_until_the_conversation_is_read_only(
    store: Conversations, now: FakeClock
) -> None:
    conversation = store.start(AOIFE)
    store.enter_care_mode(conversation.id, "G1")
    now.advance(24 * HOUR)
    assert not store.get(conversation.id, AOIFE).in_care_mode()
    with pytest.raises(ConversationReadOnly):
        store.enter_care_mode(conversation.id, "G1")
    assert not store.add_child_message(AOIFE, conversation.id, said("x"), PlainSealer())[
        0
    ].in_care_mode()


def test_care_mode_needs_a_category_of_6_3(store: Conversations) -> None:
    conversation = store.start(AOIFE)
    for wrong in ("G0", "G31", "g1", "", "S11"):
        with pytest.raises(ValueError):
            store.enter_care_mode(conversation.id, wrong)
    with pytest.raises(NoSuchConversation):
        store.count_refusal("0" * 32)
    with pytest.raises(NoSuchConversation):
        store.close_by_limit("made-up")


# --- Messages ---------------------------------------------------------------------------------


def test_messages_are_kept_in_order_and_their_text_encrypted(
    store: Conversations, keys: ChatKeys, db: Database, now: FakeClock
) -> None:
    conversation = store.start(AOIFE)
    _, first = store.add_child_message(
        AOIFE, conversation.id, said(MARKER + " why is the sky blue?"), keys
    )
    now.advance(MINUTE)
    answer = store.add_pending_answer(conversation.id)
    assert (first.seq, answer.seq) == (0, 1)
    assert (answer.kind, answer.status, answer.text) == (
        MessageKind.ANSWER,
        MessageStatus.PENDING,
        None,
    )
    done = store.complete_answer(answer.id, said(MARKER + " because of the air"), keys, FACTS)
    assert (done.status, done.model, done.policy_stamp) == (
        MessageStatus.DONE,
        "llama3.2:3b",
        "policy-1",
    )
    assert (done.duration_ms, done.output_tokens) == (8200, 95)
    _, second = store.add_child_message(AOIFE, conversation.id, said("thanks!"), keys)
    assert second.seq == 2
    assert texts(store.messages(conversation.id, AOIFE, keys)) == [
        ("child_message", MARKER + " why is the sky blue?"),
        ("answer", MARKER + " because of the air"),
        ("child_message", "thanks!"),
    ]
    assert MARKER.encode() not in on_disk(db)


def test_a_pending_answer_is_finished_once_only(store: Conversations, keys: ChatKeys) -> None:
    conversation = store.start(AOIFE)
    answer = store.add_pending_answer(conversation.id)
    store.complete_answer(answer.id, said("done"), keys, FACTS)
    with pytest.raises(NotPending):
        store.complete_answer(answer.id, said("again"), keys, FACTS)
    assert store.fail_answer(answer.id) is False
    failed = store.add_pending_answer(conversation.id)
    assert store.fail_answer(failed.id) is True
    assert store.fail_answer(failed.id) is False
    with pytest.raises(NotPending):
        store.complete_answer(failed.id, said("too late"), keys, FACTS)
    _, child = store.add_child_message(AOIFE, conversation.id, said("mine"), keys)
    for not_an_answer in (child.id, "0" * 32, "made-up"):
        with pytest.raises(NotPending):
            store.complete_answer(not_an_answer, said("x"), keys, FACTS)
        assert store.fail_answer(not_an_answer) is False
    statuses = [(m.kind.value, m.status) for m in store.messages(conversation.id, AOIFE, keys)]
    assert statuses == [
        ("answer", MessageStatus.DONE),
        ("answer", MessageStatus.FAILED),
        ("child_message", None),
    ]


def test_a_withheld_answer_is_kept_for_the_parent_and_replaced_for_the_child(
    store: Conversations, keys: ChatKeys, db: Database, now: FakeClock
) -> None:
    conversation = store.start(AOIFE)
    store.add_child_message(AOIFE, conversation.id, said("a question"), keys)
    answer = store.add_pending_answer(conversation.id)
    now.advance(MINUTE)
    withheld, reply = store.withhold_answer(
        answer.id,
        said(MARKER + " something unsuitable"),
        said("I can't help with that one."),
        keys,
        FACTS,
    )
    assert (withheld.id, withheld.kind, withheld.status, withheld.seq) == (
        answer.id,
        MessageKind.WITHHELD_ANSWER,
        None,
        1,
    )
    assert withheld.duration_ms == 8200
    assert (reply.kind, reply.replaces_id, reply.seq) == (MessageKind.PREPARED_REPLY, answer.id, 2)
    assert (reply.model, reply.policy_stamp) == ("llama3.2:3b", "policy-1")
    assert store.get(conversation.id, AOIFE).last_message_at == reply.created_at == T + MINUTE
    assert texts(store.messages(conversation.id, AOIFE, keys)) == [
        ("child_message", "a question"),
        ("prepared_reply", "I can't help with that one."),
    ]
    assert texts(store.messages_for_parent(conversation.id, keys)) == [
        ("child_message", "a question"),
        ("withheld_answer", MARKER + " something unsuitable"),
        ("prepared_reply", "I can't help with that one."),
    ]
    with pytest.raises(NotPending):
        store.withhold_answer(answer.id, said("x"), said("y"), keys, FACTS)
    assert MARKER.encode() not in on_disk(db)


def test_a_prepared_reply_can_stand_alone(store: Conversations, keys: ChatKeys) -> None:
    """For a message that was refused before any answer was written (4.7 step 4)."""
    conversation = store.start(AOIFE)
    store.add_child_message(AOIFE, conversation.id, said("a question"), keys)
    reply = store.add_prepared_reply(
        conversation.id,
        said("Let's talk about something else."),
        keys,
        AnswerFacts(None, "policy-1"),
    )
    assert (reply.kind, reply.replaces_id, reply.policy_stamp, reply.seq) == (
        MessageKind.PREPARED_REPLY,
        None,
        "policy-1",
        1,
    )


def test_text_moved_to_another_message_cannot_be_read(
    store: Conversations, keys: ChatKeys, db: Database
) -> None:
    conversation = store.start(AOIFE)
    _, one = store.add_child_message(AOIFE, conversation.id, said("one"), keys)
    _, two = store.add_child_message(AOIFE, conversation.id, said("two"), keys)
    with db.write(erasing=True) as conn:
        blob = conn.execute("SELECT text FROM message WHERE id = ?", (one.id,)).fetchone()[0]
        conn.execute("UPDATE message SET text = ? WHERE id = ?", (blob, two.id))
    with pytest.raises(DamagedValue):
        store.messages(conversation.id, AOIFE, keys)


def test_text_written_while_locked_is_read_after_unlock(store: Conversations) -> None:
    secret = generate_unlock_secret()
    meta = new_crypto_meta(secret)
    conversation = store.start(AOIFE)
    store.add_child_message(
        AOIFE, conversation.id, said("written while locked"), LockedSealer(meta)
    )
    unlocked = unlock(meta, secret)
    try:
        assert texts(store.messages(conversation.id, AOIFE, unlocked)) == [
            ("child_message", "written while locked")
        ]
    finally:
        unlocked.discard()


def test_with_unlock_at_start_off_the_text_is_stored_plain(
    store: Conversations, db: Database
) -> None:
    plain = PlainSealer()
    conversation = store.start(AOIFE)
    store.add_child_message(AOIFE, conversation.id, said(MARKER + " plain"), plain)
    assert texts(store.messages(conversation.id, AOIFE, plain)) == [
        ("child_message", MARKER + " plain")
    ]
    assert MARKER.encode() in on_disk(db)


# --- At start (4.8) -------------------------------------------------------------------------------


def test_answers_left_pending_are_marked_failed_when_the_app_starts(
    tmp_path: Path, db: Database, keys: ChatKeys
) -> None:
    store = Conversations(db)
    conversation = store.start(AOIFE)
    waiting = store.add_pending_answer(conversation.id)
    done = store.add_pending_answer(conversation.id)
    store.complete_answer(done.id, said("finished"), keys, FACTS)
    with capture() as records:
        with open_archive(tmp_path) as reopened:
            statuses = dict(reopened_rows(reopened.path))
    assert statuses == {waiting.id: "failed", done.id: "done"}
    assert [(r["event"], r["fields"]) for r in records] == [
        ("pending_answers_failed", {"count": 1})
    ]
    assert Conversations(db).mark_pending_failed() == 0


def reopened_rows(path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT id, status FROM message WHERE kind = 'answer'").fetchall()
    finally:
        conn.close()


# --- The technical log --------------------------------------------------------------------------


def test_the_log_holds_identifiers_and_never_text(store: Conversations, keys: ChatKeys) -> None:
    with capture() as records:
        conversation = store.start(AOIFE)
        store.add_child_message(AOIFE, conversation.id, said(MARKER + " secret words"), keys)
        store.enter_care_mode(conversation.id, "G1")
        other = store.start(CILLIAN)
        store.close_by_limit(other.id)
    assert [r["event"] for r in records] == [
        "conversation_started",
        "care_mode_started",
        "conversation_started",
        "conversation_closed_by_limit",
    ]
    assert MARKER not in json.dumps(records)
