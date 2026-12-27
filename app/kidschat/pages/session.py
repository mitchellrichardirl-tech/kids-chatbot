"""Sessions, the browser side: cookies and the sign-in requests (ARCHITECTURE.md 7.5).

Part 2 of BACKLOG.md M1-06. The rules themselves are in kidschat.accounts.sessions (part
1); the check of a PIN or password is in kidschat.accounts.service. This module joins
them to requests:

* the cookie that carries the session identifier, with the flags of 7.5;
* ``signed_in`` and ``signed_in_polling``, the one check every later route uses to learn
  who is asking;
* five requests: sign in, enter the PIN or password again, change it (M1-13), sign out
  (which is also "Switch person"), and "am I still signed in?", which a page asks
  without that counting as activity.

The requests take an ordinary form and answer with a short JSON body,
``{"outcome": "..."}``; the pages (kidschat.pages.family, kidschat.pages.parent) send
to them from a script and act on the answer.

Requests made by another website are dealt with in kidschat.pages.forgery (part 3): the
Origin check is applied to every request by ``create_app``; the token is checked here.
That is in the ``signed_in`` check itself, for every request that changes something, so
no later route can forget it; and in "PIN again", which does not use that check because
it must work for an idle session. Signing in and signing out need no token (see there,
choice 5). The answers to sign-in and "PIN again" carry the token for the new identifier,
``"csrf"``, which the pages write into their scripts.

Cookies (7.5): the name starts with ``__Host-``, and the cookie is ``Secure``,
``HttpOnly`` and for the whole site (``Path=/``); ``SameSite=Lax`` on the family side and
``Strict`` on the parent side. The two sides use different names, and each side reads only
its own.

Choices where the specification is silent:

1. The family cookie is kept by the browser for 30 days, the longest a chat session
   lasts. The parent cookie has no lifetime, so the browser drops it when it is closed.
   The server's limits apply whatever the browser does.
2. A sign-in request first ends the session the browser had, if any, whether or not the
   new PIN or password turns out right: signing in always starts from signed out.
3. What a request without a usable session is told (status 401): ``sign_in`` (no session),
   ``credential`` (a chat session idle for 30 minutes: the PIN or password again) or
   ``change`` (signed in after a parent reset: a new PIN or password must be chosen first).
   A route for choosing the new one (M1-13) will need its own check that lets the last
   case through.
4. A failed sign-in is told ``wrong``, ``locked`` (with the time the lock ends) or ``busy``;
   an account that is unknown, disabled or on the wrong side is told only ``refused``.
5. Entering the PIN or password again is a family-side request. A parent session that
   was idle for 30 minutes is over, and the parent signs in afresh (7.5).
6. A form that is too large, of the wrong kind or with the wrong fields is refused with a
   bare status code (kidschat.pages.forms). Nothing that was sent is repeated in the
   answer (7.6).
7. A request that changes something counts as activity only once its token has been
   accepted.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import StrEnum

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from kidschat.accounts.devices import device_label
from kidschat.accounts.service import (
    Account,
    AccountService,
    CredentialRejected,
    SignInOutcome,
    SignInResult,
)
from kidschat.accounts.sessions import CHAT_MAX_MS, Session, SessionRefused, Sessions
from kidschat.archive.schema import AccountStatus
from kidschat.clock import SECOND
from kidschat.logs import Sensitive
from kidschat.pages.forgery import SAFE_METHODS, csrf_token, require_token
from kidschat.pages.forms import fields, form_of
from kidschat.sides import Side

COOKIE_NAMES = {Side.FAMILY: "__Host-kidschat-family", Side.PARENT: "__Host-kidschat-parent"}
SAME_SITE = {Side.FAMILY: "lax", Side.PARENT: "strict"}
COOKIE_MAX_AGE_SECONDS = {Side.FAMILY: CHAT_MAX_MS // SECOND, Side.PARENT: None}  # choice 1


# --- The cookie --------------------------------------------------------------------------


def cookie_name(request: Request) -> str:
    """The name of this side's cookie (7.5).

    Started for development (KIDSCHAT_ENV=development; kidschat.__main__), the app is
    used over plain http, where a browser refuses a cookie whose name begins ``__Host-``
    (found with Chrome 131, 25 Nov 2026: BACKLOG.md OQ-31), so the name is then the same
    without that prefix. Nothing else about the cookie changes.
    """
    # The cookie stays Secure in development too, so it works over plain http only on
    # the development machine itself (browsers treat localhost as secure): not from
    # another device on the wifi.
    name = COOKIE_NAMES[request.app.state.side]
    return name.removeprefix("__Host-") if request.app.state.development else name


def set_session_cookie(response: Response, request: Request, identifier: Sensitive[str]) -> None:
    """Give the browser a session identifier, in the cookie of this side (7.5)."""
    side = request.app.state.side
    response.set_cookie(
        cookie_name(request),
        identifier.reveal(),
        max_age=COOKIE_MAX_AGE_SECONDS[side],
        path="/",
        secure=True,
        httponly=True,
        samesite=SAME_SITE[side],
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    """Tell the browser to forget this side's cookie. Same flags, or it would be ignored."""
    side = request.app.state.side
    response.delete_cookie(
        cookie_name(request), path="/", secure=True, httponly=True, samesite=SAME_SITE[side]
    )


def identifier_from(request: Request) -> Sensitive[str] | None:
    """The session identifier this request carries for the side it arrived on, if any."""
    value = request.cookies.get(cookie_name(request))
    return None if value is None else Sensitive(value)


# --- Who is asking -----------------------------------------------------------------------


class Reason(StrEnum):
    """Why a request is not treated as signed in (choice 3)."""

    SIGN_IN = "sign_in"
    CREDENTIAL = "credential"
    CHANGE = "change"


class NotSignedIn(Exception):
    """Raised by the check below; ``answer_not_signed_in`` turns it into the answer."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class SignedIn:
    """Who a request comes from: an active session and its account."""

    session: Session
    account: Account


async def signed_in(request: Request) -> SignedIn:
    """For a route a person uses: ``who: SignedIn = Depends(signed_in)``.

    Raises NotSignedIn unless the request carries an active session of this side whose
    account may use the system. A session waiting for its PIN or password is signed in
    to nothing. Counts as activity (7.5).
    """
    return await _who(request, activity=True)


async def signed_in_polling(request: Request) -> SignedIn:
    """The same check for the page's polling for an answer, which is not activity (7.5)."""
    return await _who(request, activity=False)


async def signed_in_to_change(request: Request) -> SignedIn:
    """The check for choosing a new PIN or password: as ``signed_in``, but an account
    that must change it (after a parent reset, 7.4) is let through — to this and to
    nothing else."""
    return await _who(request, activity=True, to_change=True)


async def _who(request: Request, *, activity: bool, to_change: bool = False) -> SignedIn:
    side = request.app.state.side
    changes_something = request.method not in SAFE_METHODS
    identifier = identifier_from(request)
    if identifier is None:
        raise NotSignedIn(Reason.SIGN_IN)
    find = _sessions(request).find
    session = await asyncio.to_thread(
        find, identifier, side, activity=activity and not changes_something
    )
    if session is None:
        raise NotSignedIn(Reason.SIGN_IN)
    if not session.active:
        raise NotSignedIn(Reason.CREDENTIAL)
    account = await _accounts(request).get_account(session.account_id)
    if account is None or account.status != AccountStatus.ACTIVE:
        raise NotSignedIn(Reason.SIGN_IN)
    if account.must_change and not to_change:
        raise NotSignedIn(Reason.CHANGE)
    if changes_something:
        await require_token(request, identifier)
        if activity:  # choice 7: only now does the request count as activity
            session = await asyncio.to_thread(find, identifier, side, activity=True)
            if session is None:
                raise NotSignedIn(Reason.SIGN_IN)
    return SignedIn(session, account)


async def answer_not_signed_in(request: Request, exc: Exception) -> Response:
    """The answer to a request that is not signed in. Registered by ``create_app``.

    A browser asking for a page is sent to the page where it can put that right: the
    front page (to sign in), "/again" (the PIN or password again), or "/change" (a new
    one must be chosen). A script gets the reason as JSON, status 401.
    """
    reason = exc.reason if isinstance(exc, NotSignedIn) else Reason.SIGN_IN
    if request.method == "GET" and wants_a_page(request):
        # The parent side has only its sign-in page: an idle parent session is over
        # (7.5), and the parent has nothing to change at sign-in. "/again" and "/change"
        # exist on the family side only, so the parent is never sent there (M1-16a).
        parent = request.app.state.side == Side.PARENT
        return RedirectResponse("/" if parent else PAGE_FOR[reason], status_code=303)
    return _answer(401, reason)


PAGE_FOR = {Reason.SIGN_IN: "/", Reason.CREDENTIAL: "/again", Reason.CHANGE: "/change"}


def wants_a_page(request: Request) -> bool:
    """Whether the request is a browser asking for a page (rather than a script asking
    for JSON): it says it accepts HTML."""
    return "text/html" in request.headers.get("accept", "")


# --- The requests ------------------------------------------------------------------------


def session_router(side: Side) -> APIRouter:
    """The session requests of one side."""
    router = APIRouter(prefix="/session")

    @router.post("/sign-in")
    async def sign_in(request: Request) -> JSONResponse:
        """Check a PIN or password and start a session.

        Form fields: ``credential``, and on the family side ``account`` (its number). The
        parent side has one account, so it takes the password alone.
        """
        names = ("account", "credential") if side == Side.FAMILY else ("credential",)
        form = fields(await form_of(request), names)
        credential = Sensitive(form.pop("credential"))
        account_id = await _account_asked_for(request, form)
        had_session = await _end_session(request)  # choice 2
        result = (
            None
            if account_id is None
            else await _accounts(request).sign_in(account_id, credential, side)
        )
        started = None
        if result is not None and result.accepted:
            started = await _start_session(request, result.account_id)
        if result is None or started is None:
            response = _answer_refused(result)
            if had_session:
                clear_session_cookie(response, request)
            return response
        response = _answer_accepted(result, started)
        set_session_cookie(response, request, started)
        return response

    if side == Side.FAMILY:  # choice 5

        @router.post("/again")
        async def again(request: Request) -> JSONResponse:
            """Check the PIN or password of the session's account again, and renew it.

            Form field: ``credential``. For a chat session idle for 30 minutes; the session
            gets a new identifier (7.5). A wrong one counts as a failed sign-in (7.4).
            """
            identifier = identifier_from(request)
            sessions = _sessions(request)
            session = (
                None
                if identifier is None
                else await asyncio.to_thread(sessions.find, identifier, side, activity=False)
            )
            if identifier is None or session is None:
                return _answer(401, Reason.SIGN_IN)
            await require_token(request, identifier)
            form = fields(await form_of(request), ("credential",))
            credential = Sensitive(form.pop("credential"))
            result = await _accounts(request).sign_in(session.account_id, credential, side)
            if not result.accepted:
                return _answer_refused(result)
            renewed = await asyncio.to_thread(sessions.renew, identifier, side, session.account_id)
            if renewed is None:
                # Ended while the PIN was being checked, or renewed by a second request
                # sent at the same moment (a double tap). The cookie is left alone: in
                # the second case the browser already holds the new one.
                return _answer(401, Reason.SIGN_IN)
            response = _answer_accepted(result, renewed[0])
            set_session_cookie(response, request, renewed[0])
            return response

        @router.post("/change")
        async def change(
            request: Request,
            who: SignedIn = Depends(signed_in_to_change),  # noqa: B008
        ) -> JSONResponse:
            """Change one's own PIN or password (1.3 item 3, 7.4), after the current one.

            Form fields: ``current``, ``new`` and ``kind`` ("pin" or "password": the
            child may switch between the two). The new one is checked against its rules
            first; one that does not meet them is answered 422 with the rules it failed,
            by name (7.4: never refused without naming the rule), and the current one is
            then not checked at all. A wrong current one counts as a failed sign-in and
            can lock the account (7.4). On success the account's other sessions are ended
            and this one gets a new identifier (7.5).
            """
            form = fields(await form_of(request), ("current", "new", "kind"))
            if form["kind"] not in ("pin", "password"):
                raise HTTPException(status_code=400)
            try:
                result = await _accounts(request).change_credential(
                    who.account.id,
                    Sensitive(form.pop("current")),
                    Sensitive(form.pop("new")),
                    new_kind=form["kind"],
                    keep_session_id_hash=who.session.id_hash,
                )
            except CredentialRejected as refused:
                failed = [rule.id.value for rule in refused.failed]
                return JSONResponse({"outcome": "rules", "failed": failed}, status_code=422)
            if not result.accepted:
                return _answer_refused(result)
            identifier = identifier_from(request)
            renewed = (
                None
                if identifier is None
                else await asyncio.to_thread(
                    _sessions(request).renew, identifier, side, who.account.id
                )
            )
            if renewed is None:  # the session ended meanwhile: the change stands
                return _answer(401, Reason.SIGN_IN)
            response = _answer_accepted(result, renewed[0])
            set_session_cookie(response, request, renewed[0])
            return response

    @router.get("/state")
    async def state(who: SignedIn = Depends(signed_in_polling)) -> JSONResponse:  # noqa: B008
        """Whether this browser is still signed in: 200 if so, else 401 with the reason.

        Not activity (7.5). The chat page asks now and then and when it comes back into
        view, so that it can ask for the PIN again as soon as that is due (3.3), before
        the child has typed a message that would be lost.
        """
        return _answer(200, _Signed.OK)

    @router.post("/sign-out")
    async def sign_out(request: Request) -> Response:
        """End the session on the server and in the browser: "Sign out", "Switch person".

        Needs no token (kidschat.pages.forgery, choice 5); the Origin check covers it.
        Sent from a page's form (a browser asking for a page back), it sends the browser
        to the front page; sent by a script, it answers 204.
        """
        await _end_session(request)
        response: Response
        if wants_a_page(request):
            response = RedirectResponse("/", status_code=303)
        else:
            response = Response(status_code=204)
        clear_session_cookie(response, request)
        return response

    return router


async def _end_session(request: Request) -> bool:
    """End the session this request carries. Returns whether it carried a cookie at all."""
    identifier = identifier_from(request)
    if identifier is None:
        return False
    await asyncio.to_thread(_sessions(request).end, identifier, request.app.state.side)
    return True


async def _account_asked_for(request: Request, form: dict[str, str]) -> int | None:
    """The account a sign-in is for: from the form on the family side, else the parent's."""
    if request.app.state.side == Side.PARENT:
        return await _accounts(request).parent_account_id()
    number = form["account"]
    if not (number.isascii() and number.isdigit() and len(number) <= 10):
        raise HTTPException(status_code=400)
    return int(number)


async def _start_session(request: Request, account_id: int) -> Sensitive[str] | None:
    """Start a session for an accepted sign-in; None if the account was disabled meanwhile."""
    label = device_label(request.headers.get("user-agent"))
    try:
        identifier, _ = await asyncio.to_thread(
            _sessions(request).start, account_id, request.app.state.side, label
        )
    except SessionRefused:
        return None
    return identifier


def _answer(status: int, outcome: StrEnum, **more: int | str) -> JSONResponse:
    return JSONResponse({"outcome": outcome.value, **more}, status_code=status)


def _answer_accepted(result: SignInResult, identifier: Sensitive[str]) -> JSONResponse:
    """The answer to an accepted PIN or password, with the token for the new identifier."""
    return _answer(200, result.outcome, csrf=csrf_token(identifier).reveal())


class _Refused(StrEnum):
    REFUSED = "refused"


class _Signed(StrEnum):
    OK = "ok"


def _answer_refused(result: SignInResult | None) -> JSONResponse:
    """The answer to a sign-in that was not accepted (choice 4)."""
    outcome = None if result is None else result.outcome
    if outcome == SignInOutcome.WRONG:
        return _answer(401, outcome)
    if outcome == SignInOutcome.LOCKED and result is not None and result.locked_until:
        return _answer(429, outcome, locked_until=result.locked_until)
    if outcome in (SignInOutcome.LOCKED, SignInOutcome.BUSY):
        return _answer(429, outcome)
    return _answer(401, _Refused.REFUSED)


def _sessions(request: Request) -> Sessions:
    return request.app.state.sessions


def _accounts(request: Request) -> AccountService:
    return request.app.state.accounts
