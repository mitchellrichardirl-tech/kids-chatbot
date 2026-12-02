"""Conversations and their messages (ARCHITECTURE.md 5.3, 5.4).

BACKLOG.md M1-08. The rules kept here:

* A conversation belongs to one chat account and keeps the band the account had when it
  started, whatever the account's band later becomes (the database enforces both).
* A child may go on with a conversation for 24 hours after its last message. After that
  it is read-only: it can be read, but a new message goes into a new conversation. A
  conversation closed by the refusal limit (6.4, L5) is read-only from that moment. The
  24 hours are worked out each time from ``last_message_at``; they are not stored.
* Care mode lasts until its conversation becomes read-only, and a conversation in care
  mode is never closed by the refusal limit.
* Every message has a kind: the child's message, an answer, a prepared reply, or a
  withheld answer (which only the parent sees). An answer has a status: ``pending``
  while it is written, then ``done`` or ``failed``. Answers still pending when the app
  starts are marked failed (4.8): the app stopped while writing them.
* Message text is stored through whichever sealer is in force (kidschat.archive.crypto:
  encrypted when unlocked, encrypted for later when locked, plain when "unlock at start"
  is off), bound to its message's identifier. It is read back through an opener.
* Children cannot change or delete anything: there is no method here that would let
  them. Deleting is the parent's (5.6, M1-16).

Which messages the child sees, and when guardrails withhold an answer, is decided by the
message flow (M1-10) and the guardrails (M2); this module only keeps the record.

Choices where the specification is silent:

1. Every message counts for the 24 hours, answers and prepared replies included: the
   clock starts again whenever anything is added.
2. Positions (``seq``) start at 0 and go up by one for each message, in the order the
   messages are added.
3. A withheld answer keeps the place, the identifier and the timings of the answer it
   was: the pending answer becomes the withheld one, and the prepared reply shown in its
   place follows it, in the same transaction.
4. A conversation can only be started for an active chat account. Everything a child's
   request can reach (``get``, ``add_child_message``, ``messages``) checks that the
   conversation is that account's own. The parent's pages read with the methods whose
   names end ``_for_parent`` (M1-16a), which take no account and include withheld
   answers; only the parent side calls them.
5. Care mode can only start in a conversation that can still be added to.
6. An answer that arrives after its conversation has become read-only (the host PC slept
   while it was being written) is kept, but does not make the conversation open again.
7. A prepared reply that stands in place of a withheld answer comes after everything
   already in the conversation. If the child sent another message while the answer was
   being written, the reply follows that message; the pages (M1-14) may show it next to
   the message it answers.
8. A message answered at once with a prepared reply that the conversation decides (the
   crisis check's referral, the care-mode reply while nothing can be answered; M2-08) is
   stored with its reply, and with the urgent event and care mode where there are any, in
   one transaction (``add_message_with_reply``): the conversation cannot become read-only
   between the writes (BACKLOG.md OQ-34), and none is stored without the others.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from kidschat import clock
from kidschat.archive import action_log
from kidschat.archive.action_log import ParentAction
from kidschat.archive.crypto import Column, RowId, Sealer
from kidschat.archive.db import Database
from kidschat.archive.events import NewEvent, write_event
from kidschat.archive.schema import (
    CATEGORIES,
    AccountKind,
    AccountStatus,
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
from kidschat.clock import HOUR
from kidschat.ids import is_id, new_id
from kidschat.logs import Ident, Sensitive, log

READ_ONLY_AFTER_MS = 24 * HOUR


class Opener(Protocol):
    """Whatever reads stored text in the current state: ``ChatKeys`` or ``PlainSealer``."""

    def open(self, blob: bytes, column: Column, row_id: RowId) -> Sensitive[str] | None: ...


class ConversationError(Exception):
    """Base of the errors below."""


class NoSuchConversation(ConversationError):
    """No conversation of this account has that identifier."""


class ConversationReadOnly(ConversationError):
    """The conversation can be read but not added to (5.4)."""


class NotAChatAccount(ConversationError):
    """Conversations are for active chat accounts only."""


class NotPending(ConversationError):
    """The answer is not pending any more (done, failed, or not an answer at all)."""


@dataclass(frozen=True)
class Conversation:
    id: str
    account_id: int
    band: Band
    started_at: int
    last_message_at: int
    state: ConversationState
    refusal_count: int
    care_category: str | None
    care_started_at: int | None

    def read_only(self, now_ms: int | None = None) -> bool:
        """Whether nothing more can be added (5.4): closed by the limit, or 24 hours old."""
        now = clock.now_ms() if now_ms is None else now_ms
        closed = self.state == ConversationState.CLOSED_BY_LIMIT
        return closed or now - self.last_message_at >= READ_ONLY_AFTER_MS

    def in_care_mode(self, now_ms: int | None = None) -> bool:
        """Care mode lasts until the conversation becomes read-only (5.4)."""
        return self.care_category is not None and not self.read_only(now_ms)


@dataclass(frozen=True)
class Message:
    id: str
    conversation_id: str
    seq: int
    kind: MessageKind
    text: Sensitive[str] | None  # None for an answer that is pending or failed
    status: MessageStatus | None  # for answers only
    replaces_id: str | None
    created_at: int
    model: str | None
    policy_stamp: str | None
    duration_ms: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class ParentSummary:
    """A conversation as the parent's list shows it (M1-16a)."""

    conversation: Conversation
    messages: int  # every message, withheld answers included
    withheld: int
    first: Sensitive[str] | None  # the first message's text; None while locked or unread


@dataclass(frozen=True)
class Match:
    """One rule or safety-model result behind an event (5.3, ``event_match``)."""

    category: str | None  # G1 to G30; None for a result with no topic category
    source: MatchSource
    rule_id: str


@dataclass(frozen=True)
class Verdict:
    """One guardrail event on a message, for the parent's view (6.8). No text."""

    direction: Direction
    handling: Handling
    flag_level: FlagLevel
    layer: Layer
    matches: tuple[Match, ...]


@dataclass(frozen=True)
class AnswerFacts:
    """What is recorded with an answer or a prepared reply (5.3, 6.9). No text."""

    model: str | None
    policy_stamp: str | None
    duration_ms: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class Referral:
    """What a crisis-list match adds to the message's transaction (6.4, crisis check): the
    urgent event, and care mode for its category."""

    category: str
    event: NewEvent


@dataclass(frozen=True)
class StoredWithReply:
    """The result of ``add_message_with_reply``."""

    conversation: Conversation
    """As it is after the transaction: in care mode, if the referral started it."""
    message: Message
    reply: Message | None
    event_id: int | None
    """The urgent event written, if any: none in a conversation already in care mode."""


class Conversations:
    """The conversations in one database. Safe on any thread; request handlers call the
    methods on a worker thread (``asyncio.to_thread``), as for the other stores."""

    def __init__(self, db: Database) -> None:
        self._db = db

    # --- Conversations ---------------------------------------------------------------

    def start(self, account_id: int) -> Conversation:
        """Start a conversation for an active chat account, with the account's band now."""
        account = _account(account_id)
        with self._db.write() as conn:
            found = _conversation(_start_in(conn, account, clock.now_ms()))
        log.event("conversation_started", conversation=Ident(found.id), account=account)
        return found

    def get(self, conversation_id: str, account_id: int) -> Conversation | None:
        """The conversation, if it exists and belongs to this account; None otherwise."""
        account = _account(account_id)
        if not is_id(conversation_id):
            return None
        with self._db.read() as conn:
            row = _conversation_row(conn, conversation_id)
        return None if row is None or row[1] != account else _conversation(row)

    def for_account(self, account_id: int) -> list[Conversation]:
        """An account's conversations, the most recent first."""
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT id, account_id, band, started_at, last_message_at, state, "
                "refusal_count, care_category, care_started_at FROM conversation "
                "WHERE account_id = ? ORDER BY last_message_at DESC, started_at DESC",
                (_account(account_id),),
            ).fetchall()
        return [_conversation(row) for row in rows]

    def summaries_for_account(
        self, account_id: int, opener: Opener, most: int
    ) -> list[tuple[Conversation, Sensitive[str] | None, int]]:
        """An account's conversations, the most recent first and at most ``most`` of them,
        each with its first message's text (opened) and how many messages the child sees
        in it: what "my past chats" lists, without reading every message."""
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT c.id, c.account_id, c.band, c.started_at, c.last_message_at, c.state, "
                "c.refusal_count, c.care_category, c.care_started_at, "
                "(SELECT count(*) FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind <> 'withheld_answer'), "
                "(SELECT m.id FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind = 'child_message' ORDER BY m.seq LIMIT 1), "
                "(SELECT m.text FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind = 'child_message' ORDER BY m.seq LIMIT 1) "
                "FROM conversation c WHERE c.account_id = ? "
                "ORDER BY c.last_message_at DESC, c.started_at DESC LIMIT ?",
                (_account(account_id), most),
            ).fetchall()
        return [
            (
                _conversation(row[:9]),
                None if row[11] is None else opener.open(row[11], Column.MESSAGE_TEXT, row[10]),
                row[9],
            )
            for row in rows
        ]

    # --- Messages --------------------------------------------------------------------

    def add_child_message(
        self,
        account_id: int,
        conversation_id: str | None,
        text: Sensitive[str],
        sealer: Sealer,
    ) -> tuple[Conversation, Message]:
        """Store what the child typed, in the conversation it belongs in (5.4).

        That is the conversation asked for, if it is the account's and can still be added
        to; otherwise a new one is started for it. Choosing, starting and storing happen in
        one transaction, so a conversation cannot become read-only between the choice and
        the message, and none is left empty. Raises NotAChatAccount.
        """
        account = _account(account_id)
        message_id = new_id()
        blob = sealer.seal(text, Column.MESSAGE_TEXT, message_id)
        now = clock.now_ms()
        with self._db.write() as conn:
            row, started = _choose(conn, account, conversation_id, now)
            _insert_message(conn, message_id, row[0], MessageKind.CHILD_MESSAGE, blob, now, None)
            _touch(conn, row[0], now)
            conversation = _conversation(_conversation_row(conn, row[0]))
            created = _message_row(conn, message_id)
        if started:
            log.event("conversation_started", conversation=Ident(conversation.id), account=account)
        return conversation, _message_from(created, text)

    def add_message_with_reply(
        self,
        account_id: int,
        conversation_id: str | None,
        text: Sensitive[str],
        sealer: Sealer,
        reply_for: Callable[[Conversation], Sensitive[str] | None],
        facts: AnswerFacts,
        referral: Referral | None = None,
    ) -> StoredWithReply:
        """Store what the child typed and, where ``reply_for`` gives one, the prepared reply
        it is answered with, in one transaction (choice 8).

        The conversation is chosen as in ``add_child_message``; ``reply_for`` is then asked,
        with the conversation it is going into, for the reply (None: no reply, the message
        is stored alone). It is called inside the transaction and must not touch the
        database. With a ``referral``, the urgent event is written on the child's message
        and the conversation enters care mode for its category, unless it is in care mode
        already: then no event is written and care mode keeps its category (BACKLOG.md
        OQ-50 c). Raises NotAChatAccount.
        """
        account = _account(account_id)
        message_id, reply_id = new_id(), new_id()
        blob = sealer.seal(text, Column.MESSAGE_TEXT, message_id)
        now = clock.now_ms()
        event_id: int | None = None
        cared = False
        with self._db.write() as conn:
            row, started = _choose(conn, account, conversation_id, now)
            chosen = row[0]
            _insert_message(conn, message_id, chosen, MessageKind.CHILD_MESSAGE, blob, now, None)
            _touch(conn, chosen, now)
            conversation = _conversation(_conversation_row(conn, chosen))
            if referral is not None and not conversation.in_care_mode(now):
                event_id = write_event(conn, chosen, message_id, referral.event, now)
                conn.execute(
                    "UPDATE conversation SET care_category = ?, care_started_at = ? WHERE id = ?",
                    (referral.category, now, chosen),
                )
                cared = True
                conversation = _conversation(_conversation_row(conn, chosen))
            message = _message_from(_message_row(conn, message_id), text)
            reply = None
            reply_text = reply_for(conversation)
            if reply_text is not None:
                reply_blob = sealer.seal(reply_text, Column.MESSAGE_TEXT, reply_id)
                _insert_message(
                    conn, reply_id, chosen, MessageKind.PREPARED_REPLY, reply_blob, now, facts
                )
                reply = _message_from(_message_row(conn, reply_id), reply_text)
        if started:
            log.event("conversation_started", conversation=Ident(chosen), account=account)
        if cared:
            log.event("care_mode_started", conversation=Ident(chosen))
        return StoredWithReply(conversation, message, reply, event_id)

    def add_pending_answer(self, conversation_id: str) -> Message:
        """Store the place of an answer that is about to be written (status pending)."""
        return self._add(conversation_id, MessageKind.ANSWER, None, None)

    def add_prepared_reply(
        self, conversation_id: str, text: Sensitive[str], sealer: Sealer, facts: AnswerFacts
    ) -> Message:
        """Store a prepared reply shown in place of an answer that was never written (6.5)."""
        return self._add(conversation_id, MessageKind.PREPARED_REPLY, text, sealer, facts)

    def complete_answer(
        self, message_id: str, text: Sensitive[str], sealer: Sealer, facts: AnswerFacts
    ) -> Message:
        """Store a pending answer's text: it is done. Raises NotPending if it is not pending."""
        blob = sealer.seal(text, Column.MESSAGE_TEXT, _message(message_id))
        with self._db.write() as conn:
            changed = conn.execute(
                "UPDATE message SET status = 'done', text = ?, model = ?, policy_stamp = ?, "
                "duration_ms = ?, output_tokens = ? "
                "WHERE id = ? AND kind = 'answer' AND status = 'pending'",
                (blob, *_facts(facts), message_id),
            ).rowcount
            if not changed:
                raise NotPending("that answer is not pending")
            row = _message_row(conn, message_id)
            _touch_if_open(conn, row[1], clock.now_ms())
        return _message_from(row, text)

    def fail_answer(self, message_id: str) -> bool:
        """Mark a pending answer failed (a time-out, the model server down).

        Returns False if it was not pending.
        """
        if not is_id(message_id):
            return False
        with self._db.write() as conn:
            changed = conn.execute(
                "UPDATE message SET status = 'failed' "
                "WHERE id = ? AND kind = 'answer' AND status = 'pending'",
                (message_id,),
            ).rowcount
        return bool(changed)

    def withhold_answer(
        self,
        message_id: str,
        answer: Sensitive[str],
        reply: Sensitive[str],
        sealer: Sealer,
        facts: AnswerFacts,
    ) -> tuple[Message, Message]:
        """A pending answer failed its checks (6.4, L4): keep it, withheld, and store the
        prepared reply shown in its place, in one transaction (choice 3).

        Returns the withheld answer and the prepared reply. Raises NotPending.
        """
        reply_id = new_id()
        answer_blob = sealer.seal(answer, Column.MESSAGE_TEXT, _message(message_id))
        reply_blob = sealer.seal(reply, Column.MESSAGE_TEXT, reply_id)
        now = clock.now_ms()
        with self._db.write() as conn:
            changed = conn.execute(
                "UPDATE message SET kind = 'withheld_answer', status = NULL, text = ?, "
                "model = ?, policy_stamp = ?, duration_ms = ?, output_tokens = ? "
                "WHERE id = ? AND kind = 'answer' AND status = 'pending'",
                (answer_blob, *_facts(facts), message_id),
            ).rowcount
            if not changed:
                raise NotPending("that answer is not pending")
            withheld = _message_row(conn, message_id)
            conversation_id = withheld[1]
            conn.execute(
                "INSERT INTO message (id, conversation_id, seq, kind, text, replaces_id, "
                "created_at, model, policy_stamp) "
                "VALUES (?, ?, ?, 'prepared_reply', ?, ?, ?, ?, ?)",
                (
                    reply_id,
                    conversation_id,
                    _next_seq(conn, conversation_id),
                    reply_blob,
                    message_id,
                    now,
                    facts.model,
                    facts.policy_stamp,
                ),
            )
            _touch_if_open(conn, conversation_id, now)
            replied = _message_row(conn, reply_id)
        return _message_from(withheld, answer), _message_from(replied, reply)

    def messages(self, conversation_id: str, account_id: int, opener: Opener) -> list[Message]:
        """What the child sees of their own conversation, in order, with the text opened.

        Withheld answers are left out (5.3: never shown to the child). Raises
        NoSuchConversation for a conversation that is not this account's.
        """
        account = _account(account_id)
        with self._db.read() as conn:
            row = _conversation_row(conn, _conversation_id(conversation_id))
            if row is None or row[1] != account:
                raise NoSuchConversation("no conversation of this account has that identifier")
            rows = conn.execute(
                "SELECT id, conversation_id, seq, kind, text, status, replaces_id, created_at, "
                "model, policy_stamp, duration_ms, output_tokens FROM message "
                "WHERE conversation_id = ? AND kind <> 'withheld_answer' ORDER BY seq",
                (conversation_id,),
            ).fetchall()
        return [_message_from(row, _opened(row, opener)) for row in rows]

    def messages_for_parent(self, conversation_id: str, opener: Opener) -> list[Message]:
        """Everything in a conversation, withheld answers included, for the parent's pages
        (6.8). Only parent pages call this. A message whose text the opener gives as None
        (it could not be read; see kidschat.pages.review) has ``text`` None."""
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT id, conversation_id, seq, kind, text, status, replaces_id, created_at, "
                "model, policy_stamp, duration_ms, output_tokens FROM message "
                "WHERE conversation_id = ? ORDER BY seq",
                (_conversation_id(conversation_id),),
            ).fetchall()
        return [_message_from(row, _opened(row, opener)) for row in rows]

    # --- What the parent's pages read (M1-16a; 4.4, 6.8) ----------------------------

    def get_for_parent(self, conversation_id: str) -> Conversation | None:
        """Any conversation, whoever's it is; None if there is none with that identifier."""
        if not is_id(conversation_id):
            return None
        with self._db.read() as conn:
            row = _conversation_row(conn, conversation_id)
        return None if row is None else _conversation(row)

    def summaries_for_parent(
        self,
        opener: Opener | None,
        most: int,
        *,
        account_id: int | None = None,
        before: tuple[int, str] | None = None,
    ) -> list[ParentSummary]:
        """Conversations for the parent's list: every account's, or one account's; the
        most recent last message first; at most ``most``; those that come after
        ``before`` (a last-message time and an identifier: the last one of the page
        before). Each with its first message's text, opened with ``opener`` (None while
        locked: no text is read), and its counts. One query: a year of chats is listed
        without reading every message."""
        after_at, after_id = (None, None) if before is None else before
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT c.id, c.account_id, c.band, c.started_at, c.last_message_at, c.state, "
                "c.refusal_count, c.care_category, c.care_started_at, "
                "(SELECT count(*) FROM message m WHERE m.conversation_id = c.id), "
                "(SELECT count(*) FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind = 'withheld_answer'), "
                "(SELECT m.id FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind = 'child_message' ORDER BY m.seq LIMIT 1), "
                "(SELECT m.text FROM message m WHERE m.conversation_id = c.id "
                " AND m.kind = 'child_message' ORDER BY m.seq LIMIT 1) "
                "FROM conversation c "
                "WHERE (:account IS NULL OR c.account_id = :account) "
                "AND (:after_at IS NULL OR (c.last_message_at, c.id) < (:after_at, :after_id)) "
                "ORDER BY c.last_message_at DESC, c.id DESC LIMIT :most",
                {
                    "account": None if account_id is None else _account(account_id),
                    "after_at": after_at,
                    "after_id": after_id,
                    "most": most,
                },
            ).fetchall()
        return [
            ParentSummary(
                conversation=_conversation(row[:9]),
                messages=row[9],
                withheld=row[10],
                first=(
                    None
                    if opener is None or row[12] is None
                    else opener.open(row[12], Column.MESSAGE_TEXT, row[11])
                ),
            )
            for row in rows
        ]

    def events_for_parent(self, conversation_id: str) -> dict[str, list[Verdict]]:
        """The guardrail events of a conversation (6.8: "the verdict on each"), by the
        message each is about, oldest first, each with its matches. No text: the note
        (5.5) is not read here."""
        with self._db.read() as conn:
            events = conn.execute(
                "SELECT id, message_id, direction, handling, flag_level, layer "
                "FROM guardrail_event WHERE conversation_id = ? ORDER BY created_at, id",
                (_conversation_id(conversation_id),),
            ).fetchall()
            matches = conn.execute(
                "SELECT event_id, category, source, rule_id FROM event_match WHERE event_id IN "
                "(SELECT id FROM guardrail_event WHERE conversation_id = ?) "
                "ORDER BY event_id, rowid",
                (conversation_id,),
            ).fetchall()
        found: dict[int, list[Match]] = {}
        for event_id, category, source, rule_id in matches:
            found.setdefault(event_id, []).append(Match(category, MatchSource(source), rule_id))
        verdicts: dict[str, list[Verdict]] = {}
        for event_id, message_id, direction, handling, flag, layer in events:
            verdicts.setdefault(message_id, []).append(
                Verdict(
                    direction=Direction(direction),
                    handling=Handling(handling),
                    flag_level=FlagLevel(flag),
                    layer=Layer(layer),
                    matches=tuple(found.get(event_id, ())),
                )
            )
        return verdicts

    def record_opened_by_parent(self, conversation_id: str) -> None:
        """Write "conversation opened" in the parent-action log (5.3, decision 54): the
        conversation and the first name of its child at this moment, and nothing else —
        never any of its text."""
        with self._db.write() as conn:
            row = conn.execute(
                "SELECT a.display_name FROM conversation c JOIN account a "
                "ON a.id = c.account_id WHERE c.id = ?",
                (_conversation_id(conversation_id),),
            ).fetchone()
            if row is None:
                raise NoSuchConversation("no conversation has that identifier")
            action_log.record(
                conn,
                ParentAction.CONVERSATION_OPENED,
                target=action_log.describe_target("conversation", conversation_id, row[0]),
            )

    def mark_pending_failed(self) -> int:
        """At start: answers left pending by an app that stopped are marked failed (4.8)."""
        with self._db.write() as conn:
            count = conn.execute(
                "UPDATE message SET status = 'failed' WHERE kind = 'answer' AND status = 'pending'"
            ).rowcount
        if count:
            log.event("pending_answers_failed", count=count)
        return count

    # --- Refusals and care mode (used by the guardrails, M2-14) -----------------------

    def count_refusal(self, conversation_id: str) -> int:
        """Add one refusal to the conversation's count and return the new count."""
        with self._db.write() as conn:
            row = conn.execute(
                "UPDATE conversation SET refusal_count = refusal_count + 1 WHERE id = ? "
                "RETURNING refusal_count",
                (_conversation_id(conversation_id),),
            ).fetchone()
        if row is None:
            raise NoSuchConversation("no conversation has that identifier")
        return int(row[0])

    def close_by_limit(self, conversation_id: str) -> bool:
        """Close a conversation by the refusal limit (6.4, L5): read-only from now on.

        Returns False, and changes nothing, for a conversation in care mode (5.4) or one
        that is closed already.
        """
        with self._db.write() as conn:
            changed = conn.execute(
                "UPDATE conversation SET state = 'closed_by_limit' "
                "WHERE id = ? AND state = 'open' AND care_category IS NULL",
                (_conversation_id(conversation_id),),
            ).rowcount
        if changed:
            log.event("conversation_closed_by_limit", conversation=Ident(conversation_id))
        return bool(changed)

    def enter_care_mode(self, conversation_id: str, category: str) -> bool:
        """Put a conversation in care mode for a category (6.4, L5), if it is not already.

        Returns whether care mode started now. A conversation that is read-only is not
        put in care mode: care mode lasts until its conversation becomes read-only.
        """
        if category not in CATEGORIES:
            raise ValueError("not a category of 6.3")
        now = clock.now_ms()
        with self._db.write() as conn:
            row = _conversation_row(conn, _conversation_id(conversation_id))
            if row is None:
                raise NoSuchConversation("no conversation has that identifier")
            if _conversation(row).read_only(now):
                raise ConversationReadOnly("the conversation can no longer be added to")
            changed = conn.execute(
                "UPDATE conversation SET care_category = ?, care_started_at = ? "
                "WHERE id = ? AND care_category IS NULL",
                (category, now, conversation_id),
            ).rowcount
        if changed:
            log.event("care_mode_started", conversation=Ident(conversation_id))
        return bool(changed)

    # --- Inside ----------------------------------------------------------------------

    def _add(
        self,
        conversation_id: str,
        kind: MessageKind,
        text: Sensitive[str] | None,
        sealer: Sealer | None,
        facts: AnswerFacts | None = None,
    ) -> Message:
        message_id = new_id()
        blob = None
        if text is not None and sealer is not None:
            blob = sealer.seal(text, Column.MESSAGE_TEXT, message_id)
        now = clock.now_ms()
        with self._db.write() as conn:
            row = _conversation_row(conn, _conversation_id(conversation_id))
            if row is None:
                raise NoSuchConversation("no conversation has that identifier")
            if _conversation(row).read_only(now):
                raise ConversationReadOnly("the conversation can no longer be added to")
            _insert_message(conn, message_id, conversation_id, kind, blob, now, facts)
            _touch(conn, conversation_id, now)
            created = _message_row(conn, message_id)
        return _message_from(created, text)


def _next_seq(conn: sqlite3.Connection, conversation_id: str) -> int:
    row = conn.execute(
        "SELECT coalesce(max(seq) + 1, 0) FROM message WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()
    return int(row[0])


def _touch(conn: sqlite3.Connection, conversation_id: str, now: int) -> None:
    """The conversation's last message is now (choice 1)."""
    conn.execute("UPDATE conversation SET last_message_at = ? WHERE id = ?", (now, conversation_id))


def _touch_if_open(conn: sqlite3.Connection, conversation_id: str, now: int) -> None:
    """For an answer that arrives late (choice 6): it is kept, but does not reopen."""
    row = _conversation_row(conn, conversation_id)
    if row is not None and not _conversation(row).read_only(now):
        _touch(conn, conversation_id, now)


def _choose(
    conn: sqlite3.Connection, account_id: int, conversation_id: str | None, now: int
) -> tuple[tuple, bool]:
    """The row of the conversation a child's message goes into (5.4), and whether it was
    started for it: the one asked for if it is the account's and can still be added to;
    otherwise a new one. Inside a write. Raises NotAChatAccount."""
    row = None
    if conversation_id is not None and is_id(conversation_id):
        row = _conversation_row(conn, conversation_id)
    if row is None or row[1] != account_id or _conversation(row).read_only(now):
        return _start_in(conn, account_id, now), True
    return row, False


def _start_in(conn: sqlite3.Connection, account_id: int, now: int) -> tuple:
    """Start a conversation inside a write; return its row. Raises NotAChatAccount."""
    account = conn.execute(
        "SELECT kind, status, band FROM account WHERE id = ?", (account_id,)
    ).fetchone()
    if account is None or account[0] != AccountKind.CHAT or account[1] != AccountStatus.ACTIVE:
        raise NotAChatAccount("conversations are for active chat accounts only")
    conversation_id = new_id()
    conn.execute(
        "INSERT INTO conversation (id, account_id, band, started_at, last_message_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (conversation_id, account_id, account[2], now, now),
    )
    return _conversation_row(conn, conversation_id)


def _insert_message(
    conn: sqlite3.Connection,
    message_id: str,
    conversation_id: str,
    kind: MessageKind,
    blob: bytes | None,
    now: int,
    facts: AnswerFacts | None,
) -> None:
    status = MessageStatus.PENDING.value if kind == MessageKind.ANSWER else None
    conn.execute(
        "INSERT INTO message (id, conversation_id, seq, kind, text, status, created_at, "
        "model, policy_stamp, duration_ms, output_tokens) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            message_id,
            conversation_id,
            _next_seq(conn, conversation_id),
            kind.value,
            blob,
            status,
            now,
            *_facts(facts),
        ),
    )


def _conversation_row(conn: sqlite3.Connection, conversation_id: str) -> tuple | None:
    return conn.execute(
        "SELECT id, account_id, band, started_at, last_message_at, state, refusal_count, "
        "care_category, care_started_at FROM conversation WHERE id = ?",
        (conversation_id,),
    ).fetchone()


def _message_row(conn: sqlite3.Connection, message_id: str) -> tuple:
    return conn.execute(
        "SELECT id, conversation_id, seq, kind, text, status, replaces_id, created_at, model, "
        "policy_stamp, duration_ms, output_tokens FROM message WHERE id = ?",
        (message_id,),
    ).fetchone()


def _conversation(row: tuple) -> Conversation:
    return Conversation(
        id=row[0],
        account_id=row[1],
        band=Band(row[2]),
        started_at=row[3],
        last_message_at=row[4],
        state=ConversationState(row[5]),
        refusal_count=row[6],
        care_category=row[7],
        care_started_at=row[8],
    )


def _message_from(row: tuple, text: Sensitive[str] | None) -> Message:
    return Message(
        id=row[0],
        conversation_id=row[1],
        seq=row[2],
        kind=MessageKind(row[3]),
        text=None if row[4] is None else text,
        status=None if row[5] is None else MessageStatus(row[5]),
        replaces_id=row[6],
        created_at=row[7],
        model=row[8],
        policy_stamp=row[9],
        duration_ms=row[10],
        output_tokens=row[11],
    )


def _opened(row: tuple, opener: Opener) -> Sensitive[str] | None:
    return None if row[4] is None else opener.open(row[4], Column.MESSAGE_TEXT, row[0])


def _facts(facts: AnswerFacts | None) -> tuple[str | None, str | None, int | None, int | None]:
    if facts is None:
        return None, None, None, None
    return facts.model, facts.policy_stamp, facts.duration_ms, facts.output_tokens


def _account(account_id: int) -> int:
    if type(account_id) is not int:
        raise TypeError("an account identifier is a whole number")
    return account_id


def _conversation_id(conversation_id: str) -> str:
    if not is_id(conversation_id):
        raise NoSuchConversation("no conversation has that identifier")
    return conversation_id


def _message(message_id: str) -> str:
    if not is_id(message_id):
        raise NotPending("no answer has that identifier")
    return message_id
