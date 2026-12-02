"""The parent side's pages: sign-in, and the lock (ARCHITECTURE.md 4.5, 7.4, 4.4).

BACKLOG.md M1-12 and M1-07. The pages, in the order the parent meets them:

* ``/`` — the parent password (the one account of this side; OQ-32), sent to
  ``POST /session/sign-in`` through the same script as the family pages. The parent
  account is never locked (7.4): after five wrong passwords each try waits 30 seconds,
  at most three wait at once, and a fourth is told "busy" at once.
* ``/home`` — the parent pages' hub (M1-16a): the bar at the top of every parent page,
  the ways to the conversations and the accounts (kidschat.pages.review), and the lock
  state: "The chat is locked" with the way to the unlock page, "The chat is unlocked"
  with "Lock now", or, with "unlock at start" off, that chat text is stored as it is
  (4.5).
* ``/unlock`` — offered first on ``/home`` while the system is locked (4.8: "Parent page
  asks for the unlock secret"). The secret, pasted from Bitwarden, goes to
  ``POST /unlock`` with the session's token. Right: on to ``/home``, which says what was
  done (OQ-18, OQ-19: how many values written while locked were re-encrypted, and
  whether the stored key material had to be repaired). Wrong, or not an unlock secret at
  all: the page says so and asks again. The secret is never written anywhere, and never
  put in an address.
* ``POST /lock`` — "Lock now" (7.7): the keys are overwritten and the system is locked
  until the secret is pasted again.

The lock itself is kidschat.archive.lock (``app.state.lock``). Every one of these but
``/`` needs the parent's session (kidschat.pages.session).

Choices where the specification is silent:

1. The unlock page is a plain form, not a script: the secret is long, pasted, and sent
   once. The session's token travels in a hidden field.
2. A wrong secret is told "That is not the unlock secret of this system"; text that is
   not an unlock secret at all (the wrong length, or letters it cannot hold) is told
   what one looks like. Neither is counted or delayed (kidschat.archive.lock, choice 4).
3. "Lock now" and the unlock answer with a redirect to ``/home`` (303), so that reloading
   the page sends nothing again.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from kidschat.archive.crypto import (
    SECRET_CHARACTERS,
    BadCryptoMeta,
    InvalidSecret,
    WrongMode,
    WrongSecret,
)
from kidschat.archive.lock import Lock, LockState
from kidschat.logs import Label, Sensitive, log
from kidschat.pages.forgery import csrf_token
from kidschat.pages.forms import fields, form_of
from kidschat.pages.render import page
from kidschat.pages.review import bar
from kidschat.pages.session import SignedIn, identifier_from, signed_in

WRONG_SECRET = "That is not the unlock secret of this system."  # noqa: S105 - words, not a secret
NOT_A_SECRET = (
    f"That is not an unlock secret: one is {SECRET_CHARACTERS} letters and digits, shown "
    "once at set-up and kept in Bitwarden."
)
DAMAGED = (
    "The stored key material is damaged: the secret cannot be checked. "
    "Restore a backup (section 8 of the specification)."
)


def parent_pages() -> APIRouter:
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def sign_in() -> HTMLResponse:
        return page(
            "sign_in.html",
            heading="Parent",
            prompt="Your password",
            kind="password",
            action="/session/sign-in",
            account_id=None,
            next="/home",
            token=None,
            back=None,
        )

    @router.get("/home", response_class=HTMLResponse)
    async def home(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """The hub of the parent pages (M1-16a), with the lock state."""
        lock = _lock(request)
        asked = request.query_params
        return page(
            "home.html",
            name=who.account.display_name,
            state=lock.state.value,
            unlocked=asked.get("unlocked") == "1",
            reencrypted=_count(asked.get("reencrypted")),
            unreadable=_count(asked.get("unreadable")),
            repaired=asked.get("repaired") == "1",
            token=_token(request),
            policy_error=getattr(request.app.state, "policy_error", None),
            bar=bar(request),
        )

    @router.get("/unlock", response_class=HTMLResponse)
    async def unlock_page(request: Request, who: SignedIn = Depends(signed_in)) -> Response:  # noqa: B008
        """Asks for the chat unlock secret (4.5, 4.8); ``/home`` unless the system is locked."""
        if _lock(request).state != LockState.LOCKED:
            return _to("/home")
        return page("unlock.html", message="", token=_token(request))

    @router.post("/unlock")
    async def unlock(request: Request, who: SignedIn = Depends(signed_in)) -> Response:  # noqa: B008
        """Unlock with the pasted secret (4.5): see the top of this module."""
        lock = _lock(request)
        form = fields(await form_of(request), ("secret",))
        secret = Sensitive(form.pop("secret"))
        try:
            done = await asyncio.to_thread(lock.unlock, secret)
        except WrongMode:
            return _to("/home")
        except InvalidSecret:
            log.warning("unlock_refused", reason=Label("not_a_secret"))
            return page("unlock.html", message=NOT_A_SECRET, token=_token(request))
        except WrongSecret:
            log.warning("unlock_refused", reason=Label("wrong_secret"))
            return page("unlock.html", message=WRONG_SECRET, token=_token(request))
        except BadCryptoMeta:
            log.error("unlock_refused", reason=Label("bad_crypto_meta"))
            return page("unlock.html", message=DAMAGED, token=_token(request))
        if done.already:
            return _to("/home")
        return _to(
            f"/home?unlocked=1&reencrypted={done.reencrypted}&unreadable={done.unreadable}"
            + ("&repaired=1" if done.repaired else "")
        )

    @router.post("/lock")
    async def lock_now(request: Request, who: SignedIn = Depends(signed_in)) -> Response:  # noqa: B008
        """ "Lock now" (7.7): overwrite the keys and lock until the secret is pasted again."""
        fields(await form_of(request), ())
        await asyncio.to_thread(_lock(request).lock)
        return _to("/home")

    return router


def _lock(request: Request) -> Lock:
    lock = request.app.state.lock
    if lock is None:  # the app was made without one (tests of other parts)
        raise HTTPException(status_code=404)
    return lock


def _token(request: Request) -> str:
    identifier = identifier_from(request)
    return "" if identifier is None else csrf_token(identifier).reveal()


def _count(value: str | None) -> int:
    """A count from the address, or 0 for anything that is not one."""
    return int(value) if value is not None and value.isdigit() and len(value) <= 9 else 0


def _to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)
