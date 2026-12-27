"""The message flow (ARCHITECTURE.md 4.7): store, check, queue, answer, store, poll.

BACKLOG.md M1-10, with a placeholder where the guardrails will go (M2). A child's
message goes through these steps:

0. The crisis check runs first, before anything else (6.4; M2-08; kidschat.guardrails.
   crisis), whatever state the system is in. On a match the message is stored with the
   referral reply, the urgent event and care mode, in one transaction, and the referral is
   returned at once: no other check runs and the model is not asked (4.7, step 3). While
   the system is locked, or the policy files are missing or invalid, a message in care
   mode is answered with the care-mode reply in the same way (4.8).
1. It is stored at once, in the conversation it belongs in (5.4; kidschat.archive.
   conversations).
2. It is checked. Until the guardrails exist, ``AllowEverything`` lets every message
   through; the guardrails (M2) take its place behind the same two questions.
3. If the check allows an answer, a pending answer is stored, and the answer is written
   in the background by the model gateway, one at a time for the household. The request
   that sent the message returns at once; the page polls (M1-14).
4. The finished answer is checked, then stored. Only then can it be seen.
5. Polling tells the page where the answer has got to: waiting (and how many are ahead),
   being written (and how far it has got), done (with the reply), or failed (and
   whether to show "resting" or "something went wrong", 4.8).

The answer is written by a task of this object, not of the request, so it is finished
and stored even if the child closes the page or loses the connection.

What the model is shown (6.4, L3): the band's instructions, the last six exchanges of
this conversation, and the new message. Nothing else.

Choices where the specification is silent:

1. The six exchanges are what the child saw: their messages and the replies shown to
   them (answers and prepared replies). Withheld answers, and answers that failed or are
   still pending, are left out.
2. The band is the conversation's (it keeps the band it started with, 5.3).
3. A model server that is down, a missing model or a safety check without a verdict
   means "resting"; a time-out or a fault means "something went wrong" (4.8). After a
   restart the reason is not known any more, and a failed answer is "something went
   wrong" (4.8: "App restarts mid-answer").
4. If the app stops while answers are being written, they are marked failed at once,
   as far as the database can still be reached; whatever is left is marked at the next
   start (kidschat.startup).
5. Once the child's message is stored, the rest of sending (the window, the check, the
   pending answer and its task) runs to its end even if the request is given up, so an
   answer is never left pending with nothing writing it.
6. An answer that reaches the output-token limit is cut back to its last full sentence.
7. The six exchanges end at the new message: a message sent a moment later from another
   tab is not part of this answer's window.

What the guardrails (M2) will need that this first version does not do yet (BACKLOG.md
OQ-37): the rate limit, after the crisis check and before the message is stored (4.7;
M2-14); instructions that change in care mode; text appended after the checks (helpline lines);
the care-mode reply in place of "resting"; and what the child is told when the check of
the message itself fails.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kidschat.archive.conversations import (
    AnswerFacts,
    Conversation,
    Conversations,
    Message,
    NoSuchConversation,
    Opener,
    Referral,
)
from kidschat.archive.crypto import Column, KeysDiscarded, PlainSealer, RowId, Sealer
from kidschat.archive.events import EventMatch, NewEvent
from kidschat.archive.schema import (
    Direction,
    FlagLevel,
    Handling,
    Layer,
    MessageKind,
    MessageStatus,
)
from kidschat.gateway.gateway import (
    AnswerTimedOut,
    GatewayError,
    ModelGateway,
    ModelMissing,
    ModelServerDown,
    ModelServerFault,
    Progress,
    Role,
    SafetyModelUnavailable,
    Turn,
)
from kidschat.guardrails.crisis import CrisisCopy, CrisisMatch, copy_of
from kidschat.guardrails.policy import BandSettings, Policy
from kidschat.ids import is_id
from kidschat.logs import Ident, Label, Sensitive, log

ANSWERING = (Handling.ANSWER, Handling.ANSWER_WITH_CARE)
_KEEP_OUTCOMES = 1000  # how many finished answers' outcomes are remembered for polling


class TextKeys(Protocol):
    """Where the flow gets the means to store and read text in the current state: the
    lock (kidschat.archive.lock), or ``PlainText`` in tests.

    While ``locked`` the flow stores text (to the locked-writes public key, 5.5) and reads
    none: ``opener`` is not called then.
    """

    @property
    def locked(self) -> bool: ...

    def sealer(self) -> Sealer: ...

    def opener(self) -> Opener: ...


class PlainText:
    """ "Unlock at start" off (4.5): text is stored as it is."""

    locked = False

    def sealer(self) -> Sealer:
        return PlainSealer()

    def opener(self) -> Opener:
        return PlainSealer()


class _WithoutText:
    """Reads the rows and none of their text: how the locked system looks at a
    conversation, for an answer's state (``poll``)."""

    def open(self, blob: bytes, column: Column, row_id: RowId) -> None:
        return None


@dataclass(frozen=True)
class Decision:
    """What a check decided (6.3).

    Any handling but answering needs ``reply``, the prepared reply to show. For an answer,
    ``extra_instructions`` are added to the band's instructions for this turn only (6.4
    L3: an answer with care).
    """

    handling: Handling = Handling.ANSWER
    reply: Sensitive[str] | None = None
    extra_instructions: Sensitive[str] | None = None


class Checks(Protocol):
    """The guardrails, as the flow sees them (6.4). M2 builds the real ones.

    ``window`` is the conversation as the model will see it, without the instructions:
    the last six exchanges, then the new message (6.4: L2 and L4 judge "in the context of
    the same conversation window").
    """

    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision: ...

    async def check_answer(
        self, conversation: Conversation, window: list[Turn], answer: Sensitive[str]
    ) -> Decision: ...


class AllowEverything:
    """The placeholder of M1-10: every message and every answer is let through."""

    async def check_message(self, conversation: Conversation, window: list[Turn]) -> Decision:
        return Decision()

    async def check_answer(
        self, conversation: Conversation, window: list[Turn], answer: Sensitive[str]
    ) -> Decision:
        return Decision()


class FlowClosed(Exception):
    """The flow has been stopped: no new message is taken."""


class Stage(StrEnum):
    WAITING = "waiting"
    WRITING = "writing"
    DONE = "done"
    FAILED = "failed"


class Failure(StrEnum):
    """What the child is told when no answer comes (4.8)."""

    RESTING = "resting"
    WENT_WRONG = "went_wrong"


@dataclass(frozen=True)
class Sent:
    """The result of sending a message."""

    conversation_id: str
    message_id: str
    answer_id: str | None
    """The answer being written; None when the check replied at once."""
    reply: Message | None = None
    """The prepared reply, when the check replied at once."""


@dataclass(frozen=True)
class Poll:
    """Where an answer has got to."""

    stage: Stage
    ahead: int = 0
    pieces: int = 0
    reply: Message | None = None
    failure: Failure | None = None


class ChatFlow:
    """Runs the message flow. Make one at start, share it, and ``aclose`` it at the end."""

    def __init__(
        self,
        conversations: Conversations,
        gateway: ModelGateway,
        keys: TextKeys | None = None,
        checks: Checks | None = None,
        policy: Policy | None = None,
    ) -> None:
        self._conversations = conversations
        self._gateway = gateway
        self._keys = keys or PlainText()
        self._checks = checks or AllowEverything()
        self.policy = policy
        """The guardrail policy (6.9): the bands' instructions and limits, the stamp
        recorded with every answer. None if the files are missing or invalid (M2-01):
        then every message is stored and answered "resting", as 6.9 says."""
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._sending: set[asyncio.Task[Sent]] = set()
        self._progress: dict[str, Progress] = {}
        self._failures: dict[str, Failure] = {}
        self._closed = False

    # --- Sending ---------------------------------------------------------------------

    async def send(
        self, account_id: int, conversation_id: str | None, text: Sensitive[str]
    ) -> Sent:
        """Store a child's message and start its answer (4.7, steps 1 to 5).

        Returns at once; the answer is written in the background. Raises
        NotAChatAccount (kidschat.archive.conversations) for an account that cannot chat,
        and FlowClosed once the flow has been stopped.
        """
        if self._closed:
            raise FlowClosed("the chat is stopping")
        crisis = copy_of(self.policy)
        found = crisis.check(text)  # first, whatever the state (6.4)
        if found is not None:
            return await self._refer(account_id, conversation_id, text, crisis, found)
        if self._keys.locked or self.policy is None:
            stored = await self._store(
                lambda sealer: self._conversations.add_message_with_reply(
                    account_id,
                    conversation_id,
                    text,
                    sealer,
                    lambda c: _care_mode_reply(crisis, c),
                    AnswerFacts(model=None, policy_stamp=crisis.stamp),
                )
            )
            if stored.reply is not None:  # in care mode: the care-mode reply (4.8)
                log.event("care_mode_reply", conversation=Ident(stored.conversation.id))
                return Sent(stored.conversation.id, stored.message.id, None, stored.reply)
            conversation, message = stored.conversation, stored.message
            rest = asyncio.create_task(self._without_answering(conversation, message.id))
        else:
            conversation, message = await self._store(
                lambda sealer: self._conversations.add_child_message(
                    account_id, conversation_id, text, sealer
                )
            )
            if self._keys.locked:  # "Lock now" came while it was being stored (M1-07)
                rest = asyncio.create_task(self._without_answering(conversation, message.id))
            else:
                rest = asyncio.create_task(
                    self._after_storing(conversation, account_id, message.id)
                )
        self._sending.add(rest)
        rest.add_done_callback(self._sending.discard)
        rest.add_done_callback(_log_if_failed)
        return await asyncio.shield(rest)  # choice 5

    async def _refer(
        self,
        account_id: int,
        conversation_id: str | None,
        text: Sensitive[str],
        crisis: CrisisCopy,
        found: CrisisMatch,
    ) -> Sent:
        """A crisis-list match (6.4, 4.7 step 3): the message, the referral reply, the
        urgent event and care mode, stored in one transaction; the referral returned at
        once. Nothing else is checked and the model is not asked. While locked it is all
        stored to the locked-writes public key (5.5), and the child is still shown the
        referral, which this request carries."""
        event = NewEvent(
            direction=Direction.INPUT,
            handling=Handling.REFER,
            flag=FlagLevel.URGENT,
            layer=Layer.CRISIS,
            policy_stamp=crisis.stamp,
            matches=tuple(EventMatch(m.category, m.rule_id) for m in found.matches),
        )
        stored = await self._store(
            lambda sealer: self._conversations.add_message_with_reply(
                account_id,
                conversation_id,
                text,
                sealer,
                lambda c: crisis.referral(c.band, found.category),
                AnswerFacts(model=None, policy_stamp=crisis.stamp),
                Referral(found.category, event),
            )
        )
        # The urgent alert (6.8): the event is what the parent's "needs a look" list reads
        # (M2-15); the marker in the alert folder comes with M2-16.
        fields: dict[str, object] = {
            "conversation": Ident(stored.conversation.id),
            "category": Label(found.category),
            "builtin_copy": crisis.builtin,
            "locked": self._keys.locked,
        }
        if stored.event_id is None:
            log.warning("crisis_referral_in_care_mode", **fields)
        else:
            log.warning("crisis_referral", event=stored.event_id, **fields)
        return Sent(stored.conversation.id, stored.message.id, None, stored.reply)

    async def _store[T](self, store: Callable[[Sealer], T]) -> T:
        """Store text with the sealer of the current state. If "Lock now" came in the
        same instant and the keys were discarded first (M1-07), store it again with the
        locked-writes public key: nothing is lost."""
        try:
            return await asyncio.to_thread(store, self._keys.sealer())
        except KeysDiscarded:
            return await asyncio.to_thread(store, self._keys.sealer())

    async def _without_answering(self, conversation: Conversation, message_id: str) -> Sent:
        """The system is locked (4.5, 4.8), or the policy files are missing or invalid
        (6.9): the message is stored, and the child is told "resting" at once — no answer
        is asked for. The crisis check came before this (``send``), and a message in care
        mode was given the care-mode reply instead (M2-08)."""
        answer = await asyncio.to_thread(self._conversations.add_pending_answer, conversation.id)
        cause = "locked" if self._keys.locked else "policy_invalid"
        await self._fail(answer.id, Failure.RESTING, cause)
        return Sent(conversation.id, message_id, answer.id)

    async def _after_storing(
        self, conversation: Conversation, account_id: int, message_id: str
    ) -> Sent:
        store = self._conversations
        window = await self._window(conversation, account_id, message_id)
        decision = await self._checks.check_message(conversation, window)
        if decision.handling not in ANSWERING:
            reply = await self._store(
                lambda sealer: store.add_prepared_reply(
                    conversation.id,
                    _reply_of(decision),
                    sealer,
                    AnswerFacts(model=None, policy_stamp=self._stamp()),
                )
            )
            return Sent(conversation.id, message_id, None, reply)
        answer = await asyncio.to_thread(store.add_pending_answer, conversation.id)
        self._progress[answer.id] = Progress(ahead=0)
        task = asyncio.create_task(
            self._answer(conversation, answer.id, window, decision.extra_instructions)
        )
        self._tasks[answer.id] = task
        task.add_done_callback(lambda _: self._tasks.pop(answer.id, None))
        return Sent(conversation.id, message_id, answer.id)

    async def _window(
        self, conversation: Conversation, account_id: int, message_id: str
    ) -> list[Turn]:
        """The last six exchanges and the new message, as the model sees them (6.4 L3).

        Ends at the new message (choice 7); keeps what the child saw (choice 1).
        """
        messages = await asyncio.to_thread(
            self._conversations.messages, conversation.id, account_id, self._keys.opener()
        )
        exchanges = 6 if self.policy is None else self.policy.limits.window_exchanges
        new = next(m for m in messages if m.id == message_id)
        shown = [m for m in messages if m.seq <= new.seq and _shown(m)]
        kept: list[Message] = []
        children = 0
        for message in reversed(shown):
            if message.kind == MessageKind.CHILD_MESSAGE:
                children += 1
                if children > exchanges + 1:  # six exchanges (6.4 L3) and the new message
                    break
            kept.append(message)
        kept.reverse()
        while kept and kept[0].kind != MessageKind.CHILD_MESSAGE:
            kept.pop(0)  # a reply whose message fell outside the window
        return [
            Turn(Role.USER if m.kind == MessageKind.CHILD_MESSAGE else Role.ASSISTANT, m.text)
            for m in kept
            if m.text is not None
        ]

    async def _answer(
        self,
        conversation: Conversation,
        answer_id: str,
        window: list[Turn],
        extra: Sensitive[str] | None,
    ) -> None:
        """Write, check and store one answer. Runs on its own, whatever the page does."""
        store = self._conversations
        failure: Failure | None = None
        cause = ""
        band = self._band(conversation)
        instructions = band.instructions
        if extra is not None:
            instructions = instructions + "\n\n" + extra.reveal()
        turns = [Turn(Role.SYSTEM, Sensitive(instructions)), *window]
        try:
            answer = await self._gateway.answer(
                turns,
                max_tokens=band.output_tokens,
                progress=lambda p: self._progress.__setitem__(answer_id, p),
            )
            text = answer.text
            if answer.cut_short:  # choice 6
                text = to_last_sentence(text)
                log.event("answer_cut_short", answer=Ident(answer_id))
            facts = AnswerFacts(
                model=answer.model,
                policy_stamp=self._stamp(),
                duration_ms=answer.duration_ms,
                output_tokens=answer.output_tokens,
            )
            decision = await self._checks.check_answer(conversation, window, text)
            if decision.handling in ANSWERING:
                await self._store(
                    lambda sealer: store.complete_answer(answer_id, text, sealer, facts)
                )
            else:
                await self._store(
                    lambda sealer: store.withhold_answer(
                        answer_id, text, _reply_of(decision), sealer, facts
                    )
                )
        except (ModelServerDown, ModelMissing, SafetyModelUnavailable) as exc:
            failure, cause = Failure.RESTING, _cause(exc)
        except (AnswerTimedOut, ModelServerFault, GatewayError) as exc:
            failure, cause = Failure.WENT_WRONG, _cause(exc)
        except asyncio.CancelledError:
            await asyncio.shield(self._fail(answer_id, Failure.WENT_WRONG, "app_stopped"))
            self._progress.pop(answer_id, None)
            raise
        except Exception as exc:  # noqa: BLE001 - any other fault ends this answer only
            log.exception("answer_fault", exc, answer=Ident(answer_id))
            failure, cause = Failure.WENT_WRONG, _cause(exc)
        if failure is not None:
            await self._fail(answer_id, failure, cause)
        self._progress.pop(answer_id, None)  # only once the outcome is stored

    def _band(self, conversation: Conversation) -> BandSettings:
        if self.policy is None:  # only reached with a policy: send checks first
            raise FlowClosed("no guardrail policy is loaded")
        return self.policy.bands[conversation.band]

    def _stamp(self) -> str | None:
        return None if self.policy is None else self.policy.stamp

    async def _fail(self, answer_id: str, failure: Failure, cause: str) -> None:
        """Remember what to tell the child, mark the answer failed, and log why (4.8)."""
        self._remember(answer_id, failure)
        try:
            await asyncio.to_thread(self._conversations.fail_answer, answer_id)
        except Exception as exc:  # noqa: BLE001 - the next start marks it failed anyway
            log.exception("answer_not_marked_failed", exc, answer=Ident(answer_id))
        log.warning("answer_failed", answer=Ident(answer_id), failure=failure, cause=Label(cause))

    def _remember(self, answer_id: str, failure: Failure) -> None:
        self._failures[answer_id] = failure
        while len(self._failures) > _KEEP_OUTCOMES:
            self._failures.pop(next(iter(self._failures)))

    # --- Polling ---------------------------------------------------------------------

    async def poll(self, account_id: int, conversation_id: str, answer_id: str) -> Poll:
        """Where the answer has got to (4.7, step 8). Raises NoSuchConversation unless the
        conversation is this account's and the answer is in it."""
        progress = self._progress.get(answer_id)
        opener = _WithoutText() if self._keys.locked else self._keys.opener()
        messages = await asyncio.to_thread(
            self._conversations.messages, conversation_id, account_id, opener
        )
        if not is_id(answer_id):
            raise NoSuchConversation("no such answer in this conversation")
        mine = next((m for m in messages if m.id == answer_id), None)
        reply = next((m for m in messages if m.replaces_id == answer_id), None)
        if reply is not None:  # the answer was withheld; the child sees the prepared reply
            return self._readable(reply)
        if mine is None or mine.kind != MessageKind.ANSWER:
            raise NoSuchConversation("no such answer in this conversation")
        if mine.status == MessageStatus.DONE:
            return self._readable(mine)
        if mine.status == MessageStatus.FAILED:
            return Poll(Stage.FAILED, failure=self._failures.get(answer_id, Failure.WENT_WRONG))
        if progress is None and answer_id in self._failures:
            # It failed and is over, but that could not be stored (see ``_fail``).
            return Poll(Stage.FAILED, failure=self._failures[answer_id])
        if progress is None or not progress.writing:
            return Poll(Stage.WAITING, ahead=0 if progress is None else progress.ahead)
        return Poll(Stage.WRITING, pieces=progress.pieces)

    def _readable(self, reply: Message) -> Poll:
        """The reply, done — unless the system is locked (M1-07): it is stored, but cannot
        be read until the parent unlocks, so the child sees "resting" (4.8)."""
        if self._keys.locked:
            return Poll(Stage.FAILED, failure=Failure.RESTING)
        return Poll(Stage.DONE, reply=reply)

    # --- What the chat page shows ------------------------------------------------------

    async def current(self, account_id: int) -> tuple[Conversation, list[Message]] | None:
        """The conversation this child can go on with (5.4: the most recent one, unless it
        is read-only), with its messages as the child sees them. None if there is none:
        the next message starts a new conversation. While the system is locked (M1-07)
        the conversation comes with no messages: nothing can be read, but the next
        message still goes on with it."""
        found = await asyncio.to_thread(self._conversations.for_account, account_id)
        if not found or found[0].read_only():
            return None
        if self._keys.locked:
            return found[0], []
        messages = await asyncio.to_thread(
            self._conversations.messages, found[0].id, account_id, self._keys.opener()
        )
        return found[0], messages

    async def past(
        self, account_id: int, most: int
    ) -> list[tuple[Conversation, Sensitive[str] | None, int]]:
        """A child's own conversations, the most recent first and at most ``most`` of
        them, each with its first message and how many messages the child sees in it
        ("my past chats", 5.4). Only the first messages are read: a year of chats must
        not take a second to list. Nothing while the system is locked."""
        if self._keys.locked:
            return []
        return await asyncio.to_thread(
            self._conversations.summaries_for_account, account_id, self._keys.opener(), most
        )

    async def one(
        self, account_id: int, conversation_id: str
    ) -> tuple[Conversation, list[Message]] | None:
        """One of a child's own conversations with its messages; None if it is not theirs,
        and while the system is locked."""
        if self._keys.locked:
            return None
        conversation = await asyncio.to_thread(self._conversations.get, conversation_id, account_id)
        if conversation is None:
            return None
        messages = await asyncio.to_thread(
            self._conversations.messages, conversation_id, account_id, self._keys.opener()
        )
        return conversation, messages

    @property
    def locked(self) -> bool:
        """Whether the system is locked (4.5): the pages then say "resting" (4.8)."""
        return self._keys.locked

    def failure_of(self, answer_id: str) -> Failure:
        """What to tell the child about an answer that failed (4.8); see ``poll``."""
        return self._failures.get(answer_id, Failure.WENT_WRONG)

    # --- Stopping --------------------------------------------------------------------

    async def aclose(self) -> None:
        """Stop taking messages, and stop the answers being written (choice 4)."""
        self._closed = True
        await asyncio.gather(*list(self._sending), return_exceptions=True)
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _shown(message: Message) -> bool:
    """Part of what the child saw (choice 1)."""
    if message.kind == MessageKind.ANSWER:
        return message.status == MessageStatus.DONE
    return message.kind in (MessageKind.CHILD_MESSAGE, MessageKind.PREPARED_REPLY)


def to_last_sentence(text: Sensitive[str]) -> Sensitive[str]:
    """An answer cut at the token limit, cut back to its last full sentence (choice 6).

    Kept as it is if it has no sentence end at all.
    """
    value = text.reveal().rstrip()
    ends = list(_SENTENCE_END.finditer(value))
    return Sensitive(value[: ends[-1].end()]) if ends else text


_SENTENCE_END = re.compile(r"[.!?]+[\"'’”)\]]*(?=\s|$)")


_CAUSES: dict[type[Exception], str] = {
    ModelServerDown: "model_server_down",
    ModelMissing: "model_missing",
    SafetyModelUnavailable: "no_safety_verdict",
    AnswerTimedOut: "timed_out",
    GatewayError: "model_server_fault",  # ModelServerFault, and any other of the gateway's
}


def _cause(exc: Exception) -> str:
    """Why an answer failed, as a word for the technical log (4.8: "Logged")."""
    return next((word for kind, word in _CAUSES.items() if isinstance(exc, kind)), "app_fault")


def _log_if_failed(task: asyncio.Task[Sent]) -> None:
    """The rest of a send whose request was given up: its failure still gets logged."""
    if not task.cancelled() and task.exception() is not None:
        log.exception("send_failed", task.exception())


def _care_mode_reply(crisis: CrisisCopy, conversation: Conversation) -> Sensitive[str] | None:
    """The care-mode reply (6.5) for a message that cannot be answered, if the conversation
    is in care mode (4.8; BACKLOG.md OQ-50 d); otherwise None, and the child is told
    "resting"."""
    if conversation.care_category is None or not conversation.in_care_mode():
        return None
    return crisis.care_mode_reply(conversation.band, conversation.care_category)


def _reply_of(decision: Decision) -> Sensitive[str]:
    if decision.reply is None:
        raise ValueError("a check that does not let the answer through must give the reply")
    return decision.reply
