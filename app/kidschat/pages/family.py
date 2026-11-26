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
* ``/change`` — change my PIN or password (M1-13): the current one, then the new one
  with its rules shown before typing. A child lands here after a parent reset, and
  reaches it from the chat page. (After signing in the child goes to the chat page,
  ``/chat``: kidschat.pages.chat.)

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
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from kidschat.accounts import credentials
from kidschat.accounts.credentials import RuleId
from kidschat.accounts.service import Account, AccountService
from kidschat.archive.schema import AccountKind, AccountStatus, CredentialKind
from kidschat.clock import to_display
from kidschat.guardrails.builtin import HELPLINES
from kidschat.pages.forgery import csrf_token
from kidschat.pages.render import page, person_of
from kidschat.pages.session import SignedIn, identifier_from, signed_in_to_change

# The rules that are not ticked one by one but said when they are broken (7.4: "marked at
# once with 'That one is too easy to guess — try another.'"), and the one the password
# field's maximum length keeps from being broken at all: it has a line too, so that
# whatever the server refuses, the page can say which rule it was.
_WARNINGS = frozenset(
    {RuleId.PIN_NOT_COMMON, RuleId.PASSWORD_NOT_COMMON, RuleId.PASSWORD_NOT_TOO_LONG}
)
# A password's "too easy to guess" rule is also stated before typing, as a line to tick
# (7.4: the rules are stated before anything is typed). A PIN's rules as 7.4 states them
# already say what is too easy.
_BEFORE = {RuleId.PASSWORD_NOT_COMMON: credentials.NOT_EASY_TO_GUESS}
_LINES = {
    CredentialKind.PIN: credentials.PIN_RULES,
    CredentialKind.PASSWORD: (*credentials.PASSWORD_RULES, credentials.PASSWORD_NOT_TOO_LONG),
}

LONGEST_TIME_DIGITS = 13  # a time in milliseconds has 13 digits until the year 2286
MINUTE_MS = 60_000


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
        """Change my PIN or password (7.4, 1.3 item 3; BACKLOG.md M1-13).

        Two steps on one page: the current one first, then the new one, which may be of
        the other kind. The rules of each kind are on the page before anything is typed
        (7.4), in the words of kidschat.accounts.credentials, one to a line; the page's
        script ticks each as it is met (static/rules.js, which says the same as that
        module) and enables "Save" only when all are. A PIN or password on a common
        list is told "That one is too easy to guess — try another." at once.
        """
        identifier = identifier_from(request)
        kinds = {
            kind.value: {
                "summary": credentials.summary_for(kind),
                "rules": [
                    {
                        "id": rule.id.value,
                        "words": rule.message,
                        "warning": rule.id in _WARNINGS,
                        "before": _BEFORE.get(rule.id, ""),
                    }
                    for rule in _LINES[kind]
                ],
            }
            for kind in (CredentialKind.PIN, CredentialKind.PASSWORD)
        }
        return page(
            "change.html",
            person=person_of(who.account),
            must_change=who.account.must_change,
            current_kind=who.account.credential_kind.value,
            kinds=kinds,
            different=credentials.DIFFERENT_FROM_CURRENT.message,
            longest=credentials.MAX_PASSWORD_LENGTH,
            token="" if identifier is None else csrf_token(identifier).reveal(),
        )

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
