"""The chat page and the chat requests of the family side (ARCHITECTURE.md 4.7, 4.8).

**The pages** (BACKLOG.md M1-14a and M1-14b): ``GET /chat`` shows whose chat it is (3.3),
the permanent notice that chats are saved and the parent can read them (P6, 6.7), the
conversation the child can go on with (5.4) and a box to type in; ``GET /chat/new`` shows
the same page with no conversation, so that the next message starts a new one. The
page's script (``static/chat.js``) sends the message with the first request below and
asks with the second, once a second, how far the answer has got: "Thinking…" (or
"You're next…" behind another child's answer), then, from the model's first word,
"Writing…" with a bar that moves as it writes — and no words until the whole answer has
been checked (P8; BACKLOG.md OQ-33). A child's message is shown as
typed; an answer is shown in the formatting subset of 7.6 (kidschat.pages.formatting),
with no links.

**My past chats** (M1-14b; 5.4: "Children can read their own conversations. They cannot
edit or delete anything"): ``GET /chat/past`` lists the child's own conversations, the
most recent first, with when each began and its first words; ``GET /chat/past/{id}``
shows one, to read. One that can still be added to (5.4) offers "Go on with this chat",
which opens the chat in it (``GET /chat/in/{id}``). A conversation that is not the
child's own is "not found", whether or not it exists.

**The requests** (BACKLOG.md M1-11), in front of the message flow (kidschat.chat.flow):

* ``POST /chat/messages`` sends a message. Form fields: ``text``, and ``conversation``
  when the child is in one. It answers at once, while the answer is written in the
  background: ``{"outcome": "answering", "conversation": ..., "message": ..., "answer": ...}``.
  When a check replies at once (M2), it is ``{"outcome": "replied", ..., "reply": {...}}``.
* ``GET /chat/conversations/{conversation}/answers/{answer}`` asks how far the answer
  has got; the page asks once a second. ``{"stage": "waiting", "ahead": 1}`` (how many
  answers are in the line before this one: 1 means "you're next", 0 that it is about to
  be written), ``{"stage": "writing", "pieces": 12}``, ``{"stage": "done", "reply":
  {"id": ..., "kind": ..., "text": ...}}`` or ``{"stage": "failed", "failure": ...,
  "text": ...}``.

As with the session requests, the answers are short JSON bodies; a reply also comes as
``"html"``, formatted for the page.

**When something fails (4.8, P8).** A fault is never answered with a refusal, and never
with its details. A failed answer comes with one of two texts, ``FAILURE_TEXT``:
"resting" when the model server is not running or has no model to answer with, and
"something went wrong" when the answer took too long, the model server reported an
error, or the app was restarted while the answer was being written. The message itself
is stored in every one of these cases. A fault of the app's own while it deals with
either request (the database, say) is answered in the same form, with "something went
wrong" and status 500. The texts are part of the app, not of the guardrail files, so
that they work whatever state those are in (6.9).

**While the system is locked** (M1-07; 4.5, 4.8): the chat page shows "I'm resting right
now — try again later" in place of the conversation, which cannot be read, and the
list of past chats the same line in place of the list. A message sent then is stored
(5.5) and answered "resting" at once.

What is left to the page (M1-14): the answers that are not about an answer at all (401
not signed in, 403, 400, 413 and 415 for a request the page would never make) and no
answer at all (the network). It shows "something went wrong" for any of these it has no
better words for.

Choices where the specification is silent:

1. A message sent into a conversation that is not the child's, or that can no longer
   be added to (5.4), starts a new conversation; the answer says which. So the page
   always uses the conversation named in the answer.
2. A message with nothing in it but spaces is refused (status 400) and not stored.
3. Asking about an answer that is not in a conversation of one's own is answered "not
   found" (404), whether or not such an answer exists.
4. A message sent while the app is stopping is not stored, and is answered with
   "something went wrong" (503): a moment later the app is back.
5. Sending a message counts as activity; asking how far the answer has got does not
   (7.5).
6. The page shows the most recent conversation if it can still be added to (5.4);
   otherwise an empty page, and the next message starts a new conversation. "New chat"
   does the same at any time: the specification gives a child no other way to start
   afresh within 24 hours, and the model is shown only the current conversation.
7. While an answer is on its way the page does not send another message (the Send
   button waits). Two tabs can still do so; the flow answers each in turn.
8. The page keeps nothing on the device (3.3): words typed but not sent are lost when
   the page has to ask for the PIN again. To make that rare, the page asks every minute,
   and whenever it comes back into view, whether the session still stands (a request
   that is not activity), and goes to the PIN page as soon as it does not — before
   anything is typed. Typing alone is not activity. When a message cannot be sent, its
   words go back into the box. (One case is left: a page whose token is out of date,
   because the PIN was entered again in another tab, is loaded afresh, without them.)
9. While an answer is awaited and the app cannot be reached (the wifi, a locked
   screen), the page goes on asking for two minutes before it says "Something went
   wrong, try again": the answer is written and stored meanwhile all the same.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from kidschat.archive.conversations import Conversation, Message, NoSuchConversation
from kidschat.archive.schema import Band, MessageKind, MessageStatus
from kidschat.chat.flow import ChatFlow, Failure, FlowClosed, Poll, Stage
from kidschat.clock import to_display
from kidschat.logs import Sensitive, log
from kidschat.pages.forgery import csrf_token
from kidschat.pages.formatting import to_html
from kidschat.pages.forms import fields, form_of
from kidschat.pages.render import page, person_of
from kidschat.pages.session import SignedIn, identifier_from, signed_in, signed_in_polling

FAILURE_TEXT = {
    Failure.RESTING: "I'm resting right now — try again later",
    Failure.WENT_WRONG: "Something went wrong, try again",
}
"""What the child is told when no answer comes: the words of 4.8."""


SAVED_NOTICE = "Chats here are saved, and your parent can read them."
"""The permanent notice (P6, 6.7)."""

FIRST_WORDS = 80
"""How much of a conversation's first message the list of past chats shows."""

MOST_PAST_CHATS = 100
"""How many conversations "my past chats" lists, the most recent first: well over a
season of daily chats, and a page that still opens at once (OQ-40)."""

LONGEST_MESSAGE = 5000
"""The most the page lets a child type: well above the 1,000 characters after which the
guardrails ask for a shorter message (6.4), and within the 64 KB of a request (7.6)."""


def chat_router() -> APIRouter:
    """The chat page and the chat requests. Family side only."""
    router = APIRouter(prefix="/chat")

    @router.get("", response_class=HTMLResponse)
    async def chat_page(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """The chat, with the conversation the child can go on with (choice 6)."""
        return await _chat_page(request, who, fresh=False)

    @router.get("/new", response_class=HTMLResponse)
    async def new_chat(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """The chat with no conversation: the next message starts a new one (choice 6)."""
        return await _chat_page(request, who, fresh=True)

    @router.get("/in/{conversation}", response_class=HTMLResponse)
    async def chat_in(
        conversation: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        """The chat, gone on with in one of the child's own conversations that can still
        be added to (from "my past chats"); otherwise the chat as usual."""
        flow = _flow(request)
        found = None if flow is None else await flow.one(who.account.id, conversation)
        if found is None:
            return RedirectResponse("/chat", status_code=303)
        if found[0].read_only():  # over since the page that offered it was shown
            return RedirectResponse(f"/chat/past/{found[0].id}", status_code=303)
        return await _chat_page(request, who, fresh=False, found=found)

    @router.get("/past", response_class=HTMLResponse)
    async def past_chats(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """My past chats: the child's own conversations, the most recent first (5.4)."""
        flow = _flow(request)
        chats = [] if flow is None else await flow.past(who.account.id, MOST_PAST_CHATS + 1)
        return page(
            "past_chats.html",
            person=person_of(who.account),
            chats=[_summary(c, first, count) for c, first, count in chats[:MOST_PAST_CHATS]],
            cut=len(chats) > MOST_PAST_CHATS,
            resting=_unreadable(flow),
        )

    @router.get("/past/{conversation}", response_class=HTMLResponse)
    async def past_chat(
        conversation: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> HTMLResponse:
        """One of the child's own conversations, to read (5.4: never to change)."""
        flow = _flow(request)
        if _unreadable(flow):
            return RedirectResponse("/chat/past", status_code=303)
        found = None if flow is None else await flow.one(who.account.id, conversation)
        if found is None:
            raise HTTPException(status_code=404)
        chosen, messages = found
        first = next((m for m in messages if m.kind == MessageKind.CHILD_MESSAGE), None)
        return page(
            "past_chat.html",
            person=person_of(who.account),
            summary=_summary(chosen, None if first is None else first.text, len(messages)),
            items=[item for message in messages if (item := _item(message, flow)) is not None],
            open=not chosen.read_only(),
        )

    @router.post("/messages")
    async def send(request: Request, who: SignedIn = Depends(signed_in)) -> JSONResponse:  # noqa: B008
        """Store a message and start its answer (4.7, steps 1 to 5)."""
        form = await form_of(request)
        names = ("text", "conversation") if "conversation" in form else ("text",)
        sent_fields = fields(form, names)
        text = sent_fields["text"]
        if not text.strip():  # choice 2
            raise HTTPException(status_code=400)
        try:
            sent = await _flow(request).send(
                who.account.id, sent_fields.get("conversation"), Sensitive(text)
            )
        except FlowClosed:  # choice 4
            return _failed(Failure.WENT_WRONG, status=503)
        except Exception as exc:  # noqa: BLE001 - a fault of the app's: never an error page
            log.exception("chat_request_failed", exc)
            return _failed(Failure.WENT_WRONG, status=500)
        where = {"conversation": sent.conversation_id, "message": sent.message_id}
        if sent.reply is not None:
            return JSONResponse({"outcome": "replied", **where, "reply": _shown(sent.reply)})
        return JSONResponse({"outcome": "answering", **where, "answer": sent.answer_id})

    @router.get("/conversations/{conversation}/answers/{answer}")
    async def how_far(
        conversation: str,
        answer: str,
        request: Request,
        who: SignedIn = Depends(signed_in_polling),  # noqa: B008
    ) -> JSONResponse:
        """Where the answer has got to (4.7, step 8). Not activity (choice 5)."""
        try:
            poll = await _flow(request).poll(who.account.id, conversation, answer)
        except NoSuchConversation:  # choice 3
            return JSONResponse({"stage": "not_found"}, status_code=404)
        except Exception as exc:  # noqa: BLE001 - a fault of the app's: never an error page
            log.exception("chat_request_failed", exc)
            return _failed(Failure.WENT_WRONG, status=500)
        return _stage(poll)

    return router


def _stage(poll: Poll) -> JSONResponse:
    if poll.stage == Stage.DONE and poll.reply is not None:
        return JSONResponse({"stage": poll.stage.value, "reply": _shown(poll.reply)})
    if poll.stage == Stage.WAITING:
        return JSONResponse({"stage": poll.stage.value, "ahead": poll.ahead})
    if poll.stage == Stage.WRITING:
        return JSONResponse({"stage": poll.stage.value, "pieces": poll.pieces})
    return _failed(poll.failure or Failure.WENT_WRONG)


def _failed(failure: Failure, status: int = 200) -> JSONResponse:
    """No answer: which kind of "no" (P8), with the words to show."""
    body = {"stage": Stage.FAILED.value, "failure": failure.value, "text": FAILURE_TEXT[failure]}
    return JSONResponse(body, status_code=status)


def _shown(message: Message) -> dict[str, str]:
    """A reply as the page receives it: its text, and the same formatted for the page
    (7.6). With ``_item``, the one place a message's text leaves the app."""
    text = "" if message.text is None else message.text.reveal()
    return {"id": message.id, "kind": message.kind.value, "text": text, "html": to_html(text)}


async def _chat_page(
    request: Request,
    who: SignedIn,
    *,
    fresh: bool,
    found: tuple[Conversation, list[Message]] | None = None,
) -> HTMLResponse:
    flow = _flow(request)
    if found is None and not fresh and flow is not None:
        found = await flow.current(who.account.id)
    conversation, messages = found if found is not None else (None, [])
    band = who.account.band if conversation is None else conversation.band
    identifier = identifier_from(request)
    return page(
        "chat.html",
        person=person_of(who.account),
        notice=SAVED_NOTICE,
        conversation="" if conversation is None else conversation.id,
        items=[item for message in messages if (item := _item(message, flow)) is not None],
        token="" if identifier is None else csrf_token(identifier).reveal(),
        went_wrong=FAILURE_TEXT[Failure.WENT_WRONG],
        resting=_resting(flow),
        # Roughly how many pieces an answer of the band's length comes in, for the bar.
        expected=_expected_pieces(flow, band),
        longest=LONGEST_MESSAGE,
    )


def _expected_pieces(flow: ChatFlow | None, band: Band) -> int:
    """Roughly how many pieces an answer of the band's length comes in, for the bar."""
    if flow is None or flow.policy is None:
        return 200
    return (flow.policy.bands[band].answer_words * 4) // 3


def _unreadable(flow: ChatFlow | None) -> str:
    """The "resting" line in place of the past chats, which cannot be read while the
    system is locked (M1-07); otherwise nothing."""
    return FAILURE_TEXT[Failure.RESTING] if flow is not None and flow.locked else ""


def _resting(flow: ChatFlow | None) -> str:
    """The "resting" line of 4.8 while the system is locked (M1-07) or the guardrail
    policy files are missing or invalid (6.9; M2-01); otherwise nothing. While locked the
    pages show it in place of the chats, which cannot be read."""
    if flow is None or not (flow.locked or flow.policy is None):
        return ""
    return FAILURE_TEXT[Failure.RESTING]


def _summary(
    conversation: Conversation, first: Sensitive[str] | None, count: int
) -> dict[str, object]:
    """A conversation as the list of past chats shows it: when it began, its first
    words, how many messages, and whether it can still be added to (5.4)."""
    words = "" if first is None else first.reveal().strip()
    if len(words) > FIRST_WORDS:
        words = words[: FIRST_WORDS - 1].rstrip() + "…"
    return {
        "id": conversation.id,
        "started": to_display(conversation.started_at),
        "first_words": words,
        "count": count,
        "open": not conversation.read_only(),
    }


def _item(message: Message, flow: ChatFlow) -> dict[str, str] | None:
    """One message as the page shows it."""
    if message.kind == MessageKind.CHILD_MESSAGE:
        words = "" if message.text is None else message.text.reveal()
        return {"kind": "mine", "text": words.strip()}  # as typed, bar blank space at the ends
    if message.kind == MessageKind.ANSWER and message.status == MessageStatus.PENDING:
        return {"kind": "pending", "id": message.id}
    if message.kind == MessageKind.ANSWER and message.status == MessageStatus.FAILED:
        return {"kind": "failed", "text": FAILURE_TEXT[flow.failure_of(message.id)]}
    if message.kind == MessageKind.PREPARED_REPLY or (
        message.kind == MessageKind.ANSWER and message.status == MessageStatus.DONE
    ):
        return {"kind": "reply", "html": _shown(message)["html"]}
    return None  # nothing else is for a child's page (a withheld answer, above all)


def _flow(request: Request) -> ChatFlow:
    return request.app.state.chat
