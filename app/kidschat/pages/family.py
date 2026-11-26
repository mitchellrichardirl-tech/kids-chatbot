"""The family side's pages for signing in (ARCHITECTURE.md 7.4, 7.5, 6.6).

BACKLOG.md M1-12. The pages, in the order a child meets them:

* ``/`` — "Who are you?": the chat accounts' first names and colours (7.4). Accounts
  that are disabled are left out.
* ``/sign-in/{account}`` — the PIN keypad, or the password field, for that account. The
  page's script sends what is typed to ``POST /session/sign-in`` (kidschat.pages.session)
  and acts on the answer: on to the chat; "That's not right. Try again."; or the
  "too many tries" page.
* ``/again`` — the same keypad or field, for a chat session idle for 30 minutes (7.5):
  sends to ``POST /session/again``, with the session's token.
* ``/too-many-tries`` — "Too many tries — wait a little while or ask a parent", with
  when the lock ends and the helplines from the built-in copy (7.4, 6.6).
* ``/change`` — choose a new PIN or password (BACKLOG.md M1-13; 1.3 item 3, 7.4), from
  the chat page at any time, and where a child lands after a parent reset, before
  anything else. The page asks for the current one, then the new one twice; the child
  may switch between a PIN and a password. **The rules are stated above the fields
  before anything is typed** (7.4); as the child types, each rule gets its tick, one
  on the common list is marked at once with "That one is too easy to guess — try
  another.", and Save works only when every rule is met. The page's script
  (``static/rules.js``) applies the rules to the lists it fetches from
  ``/change/rules.json``; the server applies them again on saving
  (``POST /session/change``, kidschat.pages.session) and, if it refuses, names the rule.
  PINs are typed on the page's keypad here too (7.5).

After signing in the child goes to the chat page, ``/chat`` (kidschat.pages.chat).

A page that needs a session and has none is sent to "/" (kidschat.pages.session); one
that needs the PIN again, to "/again".

Choices where the specification is silent:

1. The PIN is typed on the page's keypad (7.5), or on a keyboard: digits, Backspace and
   Enter do the same as the keys. It goes in one request, never in an address.
2. A wrong PIN or password clears what was typed and says "That's not right. Try again."
   An account that cannot sign in (disabled, unknown) says "That one can't sign in right
   now. Ask a parent." — the same words for both (7.4: refused at once, told no more).
3. "Who are you?" is open to anyone on the wifi, as 7.4 accepts; it shows first names
   and colours, nothing else.
4. The "too many tries" page takes the lock's end from its address; a value that is not
   a time is ignored, and the page shows no time. The time shown is the next whole
   minute after the lock ends, so that trying at that time works.
5. The sign-out request, made from a page's form, sends the browser to "/" (303); made
   by a script, it answers 204 as before. "Not you?" on the PIN-again page is such a
   form, so that the session is over; on the first sign-in page there is no session yet,
   and it is a link.
6. A browser asking for a page that does not exist gets a short page with a way back,
   not the JSON a script gets (kidschat.web).
7. A new PIN or password is typed twice, as nothing typed is shown.
8. The rule "different from the one you have now" is shown with the others and ticked
   by the page against what was typed as the current one. It holds when the child
   switches between a PIN and a password too: the PIN a parent gave at a reset cannot
   be kept by calling it a password.
9. The keypad sits under the slot being typed into, and the line for "too easy to
   guess" keeps its room while empty, so that nothing moves under a finger.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from kidschat.accounts import credentials
from kidschat.accounts.credentials import RuleId
from kidschat.accounts.service import Account, AccountService
from kidschat.archive.schema import AccountKind, AccountStatus, CredentialKind
from kidschat.clock import to_display
from kidschat.guardrails.builtin import HELPLINES
from kidschat.pages.forgery import csrf_token
from kidschat.pages.render import page, person_of
from kidschat.pages.session import SignedIn, identifier_from, signed_in_to_change

LONGEST_TIME_DIGITS = 13  # a time in milliseconds has 13 digits until the year 2286
MINUTE_MS = 60_000
TOO_EASY = (RuleId.PIN_NOT_COMMON, RuleId.PASSWORD_NOT_COMMON)
"""Not lines with a tick: a PIN or password on the common list is marked when typed."""


def family_pages() -> APIRouter:
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def who_are_you(request: Request) -> HTMLResponse:
        accounts = await _accounts(request).list_accounts()
        people = [
            person_of(a)
            for a in accounts
            if a.kind == AccountKind.CHAT and a.status == AccountStatus.ACTIVE
        ]
        return page("picker.html", people=people)

    @router.get("/sign-in/{account}", response_class=HTMLResponse)
    async def sign_in(account: str, request: Request) -> HTMLResponse:
        chosen = await _chat_account(request, account)
        return page(
            "sign_in.html",
            heading=f"Hi {chosen.display_name}",
            prompt=_prompt(chosen.credential_kind),
            kind=chosen.credential_kind.value,
            action="/session/sign-in",
            account_id=chosen.id,
            next="/chat",
            token=None,
            back={"href": "/", "text": "Not you?", "ends_session": False},
        )

    @router.get("/again", response_class=HTMLResponse)
    async def again(request: Request) -> Response:
        """The PIN or password again, for a session that has been idle (7.5)."""
        identifier = identifier_from(request)
        if identifier is None:
            return _to("/")
        session = await asyncio.to_thread(
            request.app.state.sessions.find, identifier, request.app.state.side, activity=False
        )
        if session is None:
            return _to("/")
        account = await _accounts(request).get_account(session.account_id)
        if account is None:
            return _to("/")
        return page(
            "sign_in.html",
            heading=f"Still there, {account.display_name}?",
            prompt=_prompt(account.credential_kind, again=True),
            kind=account.credential_kind.value,
            action="/session/again",
            account_id=None,
            next="/chat",
            token=csrf_token(identifier).reveal(),
            back={"href": "/session/sign-out", "text": "Not you?", "ends_session": True},
        )

    @router.get("/too-many-tries", response_class=HTMLResponse)
    async def too_many_tries(until: str = "") -> HTMLResponse:
        shown = None
        if until.isascii() and until.isdigit() and len(until) <= LONGEST_TIME_DIGITS:  # choice 4
            # The next whole minute after the lock ends: a time at which trying works.
            end = -(-int(until) // MINUTE_MS) * MINUTE_MS
            shown = to_display(end).split(", ")[-1]  # the clock time alone
        return page("too_many_tries.html", until=shown, helplines=HELPLINES)

    @router.get("/change", response_class=HTMLResponse)
    async def change(
        request: Request,
        who: SignedIn = Depends(signed_in_to_change),  # noqa: B008
    ) -> HTMLResponse:
        """Choose a new PIN or password (1.3 item 3, 7.4): see the top of this module."""
        identifier = identifier_from(request)
        return page(
            "change.html",
            person=person_of(who.account),
            must=who.account.must_change,
            kind=who.account.credential_kind.value,
            summary={
                kind.value: credentials.summary_for(kind)
                for kind in (CredentialKind.PIN, CredentialKind.PASSWORD)
            },
            rules={
                kind.value: [
                    {"id": rule.id.value, "message": rule.message}
                    for rule in credentials.rules_for(kind)
                    if rule.id not in TOO_EASY
                ]
                for kind in (CredentialKind.PIN, CredentialKind.PASSWORD)
            },
            too_easy=credentials.TOO_EASY_MESSAGE,
            different=credentials.DIFFERENT_FROM_CURRENT,
            longest_pin=credentials.PIN_MAX_LENGTH,
            longest_password=credentials.MAX_PASSWORD_LENGTH,
            token="" if identifier is None else csrf_token(identifier).reveal(),
        )

    @router.get("/change/rules.json")
    async def rules(who: SignedIn = Depends(signed_in_to_change)) -> JSONResponse:  # noqa: B008
        """What the page's script needs to apply the rules as the child types (7.4): the
        numbers and the two bundled lists, from the same source as the server's checks."""
        return JSONResponse(credentials.for_the_page())

    return router


def _prompt(kind: CredentialKind, *, again: bool = False) -> str:
    what = "PIN" if kind == CredentialKind.PIN else "password"
    return f"Your {what} again, please" if again else f"Enter your {what}"


async def _chat_account(request: Request, number: str) -> Account:
    if not (number.isascii() and number.isdigit() and len(number) <= 10):
        raise HTTPException(status_code=404)
    account = await _accounts(request).get_account(int(number))
    if (
        account is None
        or account.kind != AccountKind.CHAT
        or account.status != AccountStatus.ACTIVE
    ):
        raise HTTPException(status_code=404)
    return account


def _accounts(request: Request) -> AccountService:
    return request.app.state.accounts


def _to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)
