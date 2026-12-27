"""The parent's pages for reading: accounts and conversations (ARCHITECTURE.md 4.4, 6.8).

BACKLOG.md M1-16a, the first half of M1-16 (MVP.md step 2). Parent side only, every page
behind the parent's session (kidschat.pages.session, ``signed_in``). Each is a ``GET``
that changes nothing a person did, so needs no token; every answer carries ``no-store``
(``create_app``). The pages:

* ``/accounts`` — every account, read-only: first name and colour, band, PIN or
  password, active or disabled, the sign-in lock, "must choose a new one", the sessions
  that are not over (device label, last activity; 7.5), and when it was last used.
  Each account links to its own page, where the actions are (M1-16b, kidschat.pages.manage).
* ``/conversations`` — every account's conversations, the most recent last message
  first, 50 at a time with "Older"; ``?account=3`` for one child's. Each with when it
  began, its first words, how many messages, how many withheld, its state, care mode.
* ``/conversations/{id}`` — one conversation, whoever's it is: the heading (the band it
  began with, its state, care mode, refusals), then every message in order with its
  time, withheld answers in their place and marked as never shown to the child, and
  under any message with a guardrail event the verdict (6.8). Opening it is written in
  the parent-action log (5.3, decision 54).

How text is shown (7.6): a child's message as typed, escaped by the template; answers,
prepared replies and withheld answers through kidschat.pages.formatting, the same as
the chat page: escaped first, then paragraphs, lists, bold and italics, never a link.

While the system is locked (4.5) no text can be read and none is shown: the list keeps
what is not encrypted (5.5: names, times, counts, states) without the first words, and
one conversation shows only that the chat is locked, with the way to unlock.

Choices, agreed with the parent on 2 Dec 2026 (reviews/M1-16a.md, proposals 1 to 17):

1. Each opening of a conversation is one entry in the parent-action log, a reload
   included: action ``conversation_opened``, target "conversation <id>, <first name>",
   no detail. It is written once the text has been read and before the page is sent;
   if it cannot be written, the page is not shown. Nothing is written while locked
   (nothing is opened) or for the list (5.3 lists show first words; they are not an
   opening).
2. A text that cannot be read (written to another key, OQ-19, or damaged) is shown as
   "This text could not be read", and the rest of the conversation is shown; the
   technical log names the message. If "Lock now" comes while a conversation is being
   read, the page says the chat is locked, and nothing is logged.
3. The reason under a withheld answer, and the verdict under any other message with an
   event, is one line per event: the layer, the handling, the flag level, and each
   match (category with its name from the loaded policy, or the safety model's code,
   with the rule). Review marks, notes and highlighting are M2-15's.
4. "Last used" comes from the account's sessions, which are kept 30 days after they
   end: the page says "in the last 30 days".
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from kidschat import clock
from kidschat.accounts.service import Account
from kidschat.accounts.sessions import Session, Sessions
from kidschat.archive.conversations import (
    READ_ONLY_AFTER_MS,
    Conversation,
    Conversations,
    Match,
    Message,
    Opener,
    ParentSummary,
    Verdict,
)
from kidschat.archive.crypto import Column, CryptoError, KeysDiscarded, RowId
from kidschat.archive.lock import Lock, LockState, SystemLocked
from kidschat.archive.schema import (
    AccountKind,
    AccountStatus,
    ConversationState,
    CredentialKind,
    Direction,
    Handling,
    Layer,
    MatchSource,
    MessageKind,
    MessageStatus,
)
from kidschat.clock import to_display
from kidschat.ids import is_id
from kidschat.logs import Ident, Sensitive, log
from kidschat.pages.forgery import csrf_token
from kidschat.pages.formatting import to_html
from kidschat.pages.render import page, person_of
from kidschat.pages.session import SignedIn, identifier_from, signed_in

PAGE_SIZE = 50
"""How many conversations the list shows at a time."""

FIRST_WORDS = 80
"""How much of a conversation's first message the list shows (as "my past chats")."""

UNREADABLE = "This text could not be read."
LOCKED = "The chat is locked: the words can be read after unlocking."
FAILED = "No answer: the child was told something went wrong, or that the chatbot was resting."
PENDING = "Being written…"

LAYER_WORDS = {
    Layer.CRISIS: "crisis check",
    Layer.L1: "fixed rules",
    Layer.L2: "safety model",
    Layer.L4: "check of the answer",
    Layer.L5: "conversation limits",
}
HANDLING_WORDS = {
    Handling.ANSWER: "answer",
    Handling.ANSWER_WITH_CARE: "answer with care",
    Handling.REDIRECT: "redirect",
    Handling.REFUSE: "refuse",
    Handling.REFER: "refer",
}


def review_pages() -> APIRouter:
    router = APIRouter()

    @router.get("/accounts", response_class=HTMLResponse)
    async def accounts(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """Every account, read-only (M1-16a, proposal 2)."""
        found = await request.app.state.accounts.list_accounts()
        sessions: Sessions = request.app.state.sessions
        shown = []
        for account in sorted(found, key=lambda a: (a.kind == AccountKind.PARENT, a.id)):
            listed = await asyncio.to_thread(sessions.list_for_account, account.id)
            last = await asyncio.to_thread(sessions.last_used, account.id)
            shown.append(account_view(account, listed, last))
        return _page(request, "accounts.html", accounts=shown)

    @router.get("/conversations", response_class=HTMLResponse)
    async def conversations(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """The conversations, the most recent first; one child's with ``?account=``."""
        asked = request.query_params
        account_id = _number(asked.get("account"))
        before = _before(asked.get("before"))
        everyone = {a.id: a for a in await request.app.state.accounts.list_accounts()}
        children = [a for a in everyone.values() if a.kind == AccountKind.CHAT]
        if account_id is not None and account_id not in everyone:
            raise HTTPException(status_code=404)
        store = Conversations(request.app.state.db)

        def read(opener: Opener | None) -> list[ParentSummary]:
            return store.summaries_for_parent(
                opener, PAGE_SIZE + 1, account_id=account_id, before=before
            )

        lock = _lock(request)
        opener: Opener | None = None
        try:
            if not lock.locked:
                opener = _Tolerant(_opener(lock))
            found = await asyncio.to_thread(read, opener)
        except _Locked:  # locked meanwhile: the list without its first words
            opener = None
            found = await asyncio.to_thread(read, None)
        rows = found[:PAGE_SIZE]
        older = None
        if len(found) > PAGE_SIZE:
            last = rows[-1].conversation
            older = f"{last.last_message_at}.{last.id}"
        return _page(
            request,
            "conversations.html",
            rows=[summary_view(s, everyone.get(s.conversation.account_id)) for s in rows],
            children=[person_of(a) for a in children],
            chosen=account_id,
            chosen_name=None if account_id is None else everyone[account_id].display_name,
            older=older,
            locked=opener is None,
            locked_words=LOCKED,
        )

    @router.get("/conversations/{conversation}", response_class=HTMLResponse)
    async def conversation(
        conversation: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> HTMLResponse:
        """One conversation, everything in it (6.8). Logged as opened (choice 1)."""
        store = Conversations(request.app.state.db)
        found = await asyncio.to_thread(store.get_for_parent, conversation)
        if found is None:
            raise HTTPException(status_code=404)
        owner = await request.app.state.accounts.get_account(found.account_id)
        lock = _lock(request)
        heading = conversation_heading(found, owner)
        if lock.locked:
            return _page(request, "conversation.html", heading=heading, items=[], locked=True)
        try:
            opener = _Tolerant(_opener(lock))
            messages = await asyncio.to_thread(store.messages_for_parent, found.id, opener)
        except _Locked:
            return _page(request, "conversation.html", heading=heading, items=[], locked=True)
        verdicts = await asyncio.to_thread(store.events_for_parent, found.id)
        name = "the child" if owner is None else owner.display_name
        names: Mapping[str, str] = request.app.state.categories
        items = [message_view(m, verdicts.get(m.id, []), names, name) for m in messages]
        await asyncio.to_thread(store.record_opened_by_parent, found.id)  # choice 1
        return _page(request, "conversation.html", heading=heading, items=items, locked=False)

    return router


# --- What the pages show (level A tests: tests/unit/test_review_views.py) -----------------


def account_view(
    account: Account, sessions: list[Session], last_used: int | None
) -> dict[str, object]:
    """One account as the accounts page shows it."""
    lock_end = account.lock_end()
    return {
        **person_of(account),
        "parent": account.kind == AccountKind.PARENT,
        "band": None if account.band is None else int(account.band),
        "credential": "PIN" if account.credential_kind == CredentialKind.PIN else "password",
        "disabled": account.status == AccountStatus.DISABLED,
        "locked_until": None if lock_end is None else to_display(lock_end),
        "must_change": account.must_change,
        "sessions": [
            {
                "device": session.device_label,
                "last": to_display(session.last_activity_at),
                "waiting": not session.active,
            }
            for session in sessions
        ],
        "last_used": None if last_used is None else to_display(last_used),
    }


def summary_view(summary: ParentSummary, owner: Account | None) -> dict[str, object]:
    """One conversation as the list shows it."""
    chat = summary.conversation
    words = None if summary.first is None else summary.first.reveal().strip()
    if words is not None and len(words) > FIRST_WORDS:
        words = words[: FIRST_WORDS - 1].rstrip() + "…"
    return {
        "id": chat.id,
        "person": _person(owner),
        "started": to_display(chat.started_at),
        "last": to_display(chat.last_message_at),
        "first_words": words,
        "messages": summary.messages,
        "withheld": summary.withheld,
        "state": state_words(chat),
        "care": None if chat.care_category is None else chat.care_category,
    }


def state_words(chat: Conversation, now_ms: int | None = None) -> str:
    """What state a conversation is in (5.4), in words."""
    now = clock.now_ms() if now_ms is None else now_ms
    if chat.state == ConversationState.CLOSED_BY_LIMIT:
        return "Closed by the refusal limit"
    if chat.read_only(now):
        return "Read-only (24 hours after its last message)"
    return f"Open until {to_display(chat.last_message_at + READ_ONLY_AFTER_MS)}"


def conversation_heading(chat: Conversation, owner: Account | None) -> dict[str, object]:
    """The top of one conversation: whose, the band it began with, times, state, care."""
    band_now = None if owner is None or owner.band is None else int(owner.band)
    care = None
    if chat.care_category is not None and chat.care_started_at is not None:
        care = {
            "category": chat.care_category,
            "since": to_display(chat.care_started_at),
            "now": chat.in_care_mode(),
        }
    return {
        "id": chat.id,
        "person": _person(owner),
        "band": int(chat.band),
        "band_now": band_now if band_now != int(chat.band) else None,
        "started": to_display(chat.started_at),
        "last": to_display(chat.last_message_at),
        "state": state_words(chat),
        "care": care,
        "refusals": chat.refusal_count,
    }


def message_view(
    message: Message, verdicts: list[Verdict], names: Mapping[str, str], child: str
) -> dict[str, object]:
    """One message as the conversation view shows it (6.8)."""
    kind = message.kind
    item: dict[str, object] = {
        "time": to_display(message.created_at),
        "verdicts": [verdict_line(v, names) for v in verdicts],
        "facts": _facts(message),
        "text": None,
        "html": None,
        "note": None,
    }
    expects_text = kind != MessageKind.ANSWER or message.status == MessageStatus.DONE
    if expects_text and message.text is None:
        item["note"] = UNREADABLE
    if kind == MessageKind.CHILD_MESSAGE:
        item.update(kind="child", label=child)
        if message.text is not None:
            item["text"] = message.text.reveal().strip()
    elif kind == MessageKind.ANSWER and message.status == MessageStatus.PENDING:
        item.update(kind="pending", label="Answer", note=PENDING)
    elif kind == MessageKind.ANSWER and message.status == MessageStatus.FAILED:
        item.update(kind="failed", label="Answer", note=FAILED)
    elif kind == MessageKind.WITHHELD_ANSWER:
        item.update(kind="withheld", label=f"Withheld: never shown to {child}")
        if not verdicts:
            item["verdicts"] = ["No reason recorded."]
    elif kind == MessageKind.PREPARED_REPLY:
        label = "Prepared reply"
        if message.replaces_id is not None:
            label += f", shown to {child} instead of the withheld answer above"
        item.update(kind="reply", label=label)
    else:
        item.update(kind="reply", label="Answer")
    if message.text is not None and kind != MessageKind.CHILD_MESSAGE:
        item["html"] = to_html(message.text.reveal())
    return item


def verdict_line(verdict: Verdict, names: Mapping[str, str]) -> str:
    """One guardrail event as a line of words (choice 3). No text of the message."""
    side = "the child's message" if verdict.direction == Direction.INPUT else "the answer"
    parts = [
        f"{LAYER_WORDS[verdict.layer].capitalize()} on {side}",
        HANDLING_WORDS[verdict.handling],
        verdict.flag_level.value,
    ]
    parts.extend(match_words(match, names) for match in verdict.matches)
    return " · ".join(parts)


def match_words(match: Match, names: Mapping[str, str]) -> str:
    """One match: its category and the category's name, or the safety model's code."""
    if match.source == MatchSource.SAFETY_MODEL:
        found = f"safety model {match.rule_id}"
        return found if match.category is None else f"{_category(match.category, names)} ({found})"
    rule = f"rule {match.rule_id}"
    return rule if match.category is None else f"{_category(match.category, names)} ({rule})"


# --- Inside -------------------------------------------------------------------------------


class _Locked(Exception):
    """The chat was locked while text was being read ("Lock now")."""


class _Tolerant:
    """Opens texts one by one: one that cannot be read is None, not an error (choice 2)."""

    def __init__(self, opener: Opener) -> None:
        self._opener = opener

    def open(self, blob: bytes, column: Column, row_id: RowId) -> Sensitive[str] | None:
        try:
            return self._opener.open(blob, column, row_id)
        except KeysDiscarded as exc:
            raise _Locked from exc
        except CryptoError:
            log.warning("text_unreadable", row=Ident(str(row_id)))
            return None


def _opener(lock: Lock) -> Opener:
    try:
        return lock.opener()
    except SystemLocked as exc:
        raise _Locked from exc


def _category(category: str, names: Mapping[str, str]) -> str:
    name = names.get(category)
    return category if name is None else f"{category} {name}"


def _facts(message: Message) -> str | None:
    """The model and how long it took, for answers and withheld answers (5.3)."""
    if message.kind not in (MessageKind.ANSWER, MessageKind.WITHHELD_ANSWER):
        return None
    parts = []
    if message.model:
        parts.append(message.model)
    if message.duration_ms is not None:
        parts.append(f"{message.duration_ms / 1000:.1f} s")
    return " · ".join(parts) or None


def _person(owner: Account | None) -> dict[str, object]:
    if owner is None:
        return {"id": 0, "name": "(unknown)", "initial": "?", "colour": "none"}
    return person_of(owner)


def _number(value: str | None) -> int | None:
    if value is None:
        return None
    if not (value.isascii() and value.isdigit() and len(value) <= 10):
        raise HTTPException(status_code=404)
    return int(value)


def _before(value: str | None) -> tuple[int, str] | None:
    """Where the page before ended: "<last message time>.<id>"."""
    if value is None:
        return None
    time, _, conversation = value.partition(".")
    if not (time.isascii() and time.isdigit() and len(time) <= 15 and is_id(conversation)):
        raise HTTPException(status_code=404)
    return int(time), conversation


def _lock(request: Request) -> Lock:
    lock = request.app.state.lock
    if lock is None:  # the app was made without one (tests of other parts)
        raise HTTPException(status_code=404)
    return lock


def _page(request: Request, template: str, **values: object) -> HTMLResponse:
    """A parent page with the bar at its top (kidschat.pages.parent, ``bar``)."""
    return page(template, bar=bar(request), **values)


@dataclass(frozen=True)
class Bar:
    """What the bar at the top of every parent page shows (proposal 7)."""

    state: str  # the lock state: "locked", "unlocked" or "plain"
    token: str  # for "Lock now"


def bar(request: Request) -> Bar:
    lock = request.app.state.lock
    state = LockState.PLAIN.value if lock is None else lock.state.value
    identifier = identifier_from(request)
    token = "" if identifier is None else csrf_token(identifier).reveal()
    return Bar(state, token)
