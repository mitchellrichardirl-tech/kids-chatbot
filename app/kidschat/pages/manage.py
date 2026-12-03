"""The parent's pages for changing accounts, and the parent password (ARCHITECTURE.md 4.4,
7.4, 7.5).

BACKLOG.md M1-16b, the second of the parent pages (M1-16 split on 2 Dec 2026; settings
are M1-16c, deletion M1-16d). Parent side only. Every route is behind the parent's
session (kidschat.pages.session, ``signed_in``), which for a ``POST`` also checks the
session's token; the Origin check and ``no-store`` are on every request (``create_app``).
The pages:

* ``/accounts/new`` — add a chat account: first name, colour (the palette of eight,
  kidschat.pages.render ``COLOURS``), band, PIN or password. The rules are stated above
  the field before anything is typed, and ticked as the parent types (7.4).
* ``/accounts/{id}`` — one account: what the accounts list shows, and for a chat account
  the actions of 4.4: disable or enable, lift the sign-in lock, change the band, end the
  sessions, and reset the PIN or password to a temporary one that the child must change
  at the next sign-in.
* ``/password`` — change the parent password: the current one, then the new one twice.
  Its single rule (at least 12 characters) is stated and ticked (7.4).
* ``/rules.json`` — what the page's script needs to tick the rules: the same data the
  family side's change page gets (kidschat.accounts.credentials, ``for_the_page``).

Each action is an ordinary form with the token in a hidden field, answered with a
redirect (303) to the account's page, which says in fixed words what was done
(``?done=``); nothing typed is put in an address. A form the parent must correct is
shown again with the rule or problem named (7.4: "never rejected ... with a message that
does not name the rule"); the PIN or password typed is not sent back. A form that could
not have come from the page (a band of 4, a colour not on the palette) is refused with a
bare 400.

Every action writes its parent-action log entry through kidschat.accounts.service, in the
same transaction as the change: "created", "disabled" or "enabled", "sign-in lock
lifted", "band 1 to 2", "N sessions ended", "PIN reset; to be changed at the next
sign-in", "password changed". Disabling, a reset and a password change end sessions, and
log that as well. A wrong current password counts as a failed sign-in, with the parent
delay (7.4; the service, choice 4).

Choices, agreed with the parent on 2 Dec 2026 (proposals 2, 8, 10 to 12; OQ-51):

1. No confirmation step for disable, enable, lift the lock, band or end sessions: each is
   one button and can be undone. The disable button says how many sessions it ends.
2. The temporary PIN or password, and the first one of a new account, are typed in a
   plain text field: the parent must read it to the child. The fields are marked so that
   browsers do not offer to save them (7.5). The parent password is typed hidden.
3. A disabled account can be enabled again (4.4 lists "disable" only).
4. No renaming and no change of colour (4.4 does not list them; a backlog item).
5. The parent account's own page has no actions: its password is changed on
   ``/password``, and its sessions end by signing out. Its action routes are "not found".
6. A new account's first PIN or password is a temporary one, as after a reset: the child
   chooses their own at the first sign-in (decision 3, "each child chooses"; decided by
   the parent on 3 Dec 2026, OQ-51 d).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from kidschat.accounts import credentials
from kidschat.accounts.credentials import Rule
from kidschat.accounts.service import (
    NAME_MAX_LENGTH,
    Account,
    AccountNotFound,
    AccountService,
    CredentialRejected,
    InvalidName,
    NameProblem,
    NotAChatAccount,
    SignInOutcome,
)
from kidschat.accounts.sessions import Sessions
from kidschat.archive.schema import AccountKind, AccountStatus, Band, CredentialKind
from kidschat.logs import Sensitive
from kidschat.pages.family import TOO_EASY
from kidschat.pages.forms import fields, form_of
from kidschat.pages.render import COLOURS, page
from kidschat.pages.review import account_view, bar
from kidschat.pages.session import SignedIn, signed_in

BANDS = (1, 2, 3)
KINDS = (CredentialKind.PIN.value, CredentialKind.PASSWORD.value)

DONE = {
    "added": (
        "The account was added. Tell the child their first PIN or password: they choose "
        "their own at their first sign-in."
    ),
    "disabled": "The account is disabled: it cannot sign in, and its sessions were ended.",
    "enabled": "The account is enabled again.",
    "lifted": "The sign-in lock is lifted.",
    "band": "The band was changed. Conversations already started keep their band.",
    "ended": "Every session of this account was ended.",
    "reset": (
        "The temporary one is set. Tell it to the child: they choose a new one at their "
        "next sign-in. Their sessions were ended."
    ),
}
"""What the account page says after an action (``?done=``)."""

NAME_WORDS = {
    NameProblem.EMPTY: "Type a first name.",
    NameProblem.TOO_LONG: "A first name is at most 30 characters.",
    NameProblem.NOT_PRINTABLE: "A first name cannot have line breaks or control characters.",
    NameProblem.TAKEN: "Another account has that name already (capitals do not count).",
}

WRONG_CURRENT = "That is not your current password."  # noqa: S105 - words, not a password
BUSY = "Too many tries are waiting. Wait a minute, then try again."
NOT_THE_SAME = "The two new passwords are not the same."  # noqa: S105 - words
PASSWORD_CHANGED = "Your password is changed. Your other sessions were ended."  # noqa: S105


def manage_pages() -> APIRouter:
    router = APIRouter()

    @router.get("/rules.json")
    async def rules(who: SignedIn = Depends(signed_in)) -> JSONResponse:  # noqa: B008
        """What the page's script needs to tick the rules (7.4), as on the family side."""
        return JSONResponse(credentials.for_the_page())

    @router.get("/accounts/new", response_class=HTMLResponse)
    async def new_account(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        return _new_page(request)

    @router.post("/accounts/new")
    async def add_account(request: Request, who: SignedIn = Depends(signed_in)) -> Response:  # noqa: B008
        form = fields(await form_of(request), ("name", "colour", "band", "kind", "credential"))
        colour = _choice(form["colour"], COLOURS)
        band = int(_choice(form["band"], tuple(str(b) for b in BANDS)))
        kind = _choice(form["kind"], KINDS)
        credential = Sensitive(form.pop("credential"))
        kept = {"name": form["name"], "colour": colour, "band": band, "kind": kind}
        try:
            account_id = await _accounts(request).create_chat_account(
                form["name"],
                band=band,
                credential_kind=kind,
                credential=credential,
                colour=colour,
                must_change=True,
            )
        except InvalidName as exc:
            return _new_page(request, kept, problems=[NAME_WORDS[exc.problem]])
        except CredentialRejected as exc:
            return _new_page(request, kept, problems=rule_words(exc.failed))
        return _to(f"/accounts/{account_id}?done=added")

    @router.get("/accounts/{number}", response_class=HTMLResponse)
    async def account(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> HTMLResponse:
        found = await _account(request, number)
        return await _account_page(
            request, found, done=DONE.get(request.query_params.get("done", ""))
        )

    @router.post("/accounts/{number}/disable")
    async def disable(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ())
        await _gone_if_missing(_accounts(request).disable(found.id))
        return _done(found, "disabled")

    @router.post("/accounts/{number}/enable")
    async def enable(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ())
        await _gone_if_missing(_accounts(request).enable(found.id))
        return _done(found, "enabled")

    @router.post("/accounts/{number}/lift-lock")
    async def lift_lock(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ())
        await _gone_if_missing(_accounts(request).lift_lock(found.id))
        return _done(found, "lifted")

    @router.post("/accounts/{number}/end-sessions")
    async def end_sessions(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ())
        await _gone_if_missing(_accounts(request).end_sessions(found.id))
        return _done(found, "ended")

    @router.post("/accounts/{number}/band")
    async def band(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ("band",))
        chosen = int(_choice((await form_of(request))["band"], tuple(str(b) for b in BANDS)))
        await _gone_if_missing(_accounts(request).set_band(found.id, Band(chosen)))
        return _done(found, "band")

    @router.post("/accounts/{number}/reset")
    async def reset(
        number: str,
        request: Request,
        who: SignedIn = Depends(signed_in),  # noqa: B008
    ) -> Response:
        found = await _chat_account(request, number, ("kind", "credential"))
        form = await form_of(request)
        kind = _choice(form["kind"], KINDS)
        temporary = Sensitive(form["credential"])
        try:
            await _gone_if_missing(
                _accounts(request).reset_credential(found.id, temporary, kind=kind)
            )
        except CredentialRejected as exc:
            return await _account_page(request, found, problems=rule_words(exc.failed), kind=kind)
        return _done(found, "reset")

    @router.get("/password", response_class=HTMLResponse)
    async def password(request: Request, who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        done = PASSWORD_CHANGED if request.query_params.get("done") == "1" else None
        return _password_page(request, done=done)

    @router.post("/password")
    async def change_password(request: Request, who: SignedIn = Depends(signed_in)) -> Response:  # noqa: B008
        form = fields(await form_of(request), ("current", "new", "again"))
        current, new = Sensitive(form.pop("current")), Sensitive(form.pop("new"))
        again = Sensitive(form.pop("again"))
        if new.reveal() != again.reveal():
            return _password_page(request, problems=[NOT_THE_SAME])
        try:
            result = await _accounts(request).change_parent_password(
                current, new, keep_session_id_hash=who.session.id_hash
            )
        except CredentialRejected as exc:
            return _password_page(request, problems=rule_words(exc.failed))
        if result.outcome == SignInOutcome.BUSY:
            return _password_page(request, problems=[BUSY])
        if not result.accepted:
            return _password_page(request, problems=[WRONG_CURRENT])
        return _to("/password?done=1")

    return router


# --- What the pages show (level A tests: tests/unit/test_manage_views.py) ----------------


def rule_words(failed: tuple[Rule, ...]) -> list[str]:
    """Each rule not met, in the words the page states it with (7.4); once each."""
    return list(dict.fromkeys(rule.message for rule in failed))


def rules_view(*, parent: bool = False) -> dict[str, object]:
    """The rules of each kind, as the page lists them before anything is typed (7.4).

    As on the child's change page (kidschat.pages.family): the common-list rule is not a
    line of its own but the warning shown at once when it applies ("too easy")."""
    if parent:
        kind = CredentialKind.PASSWORD
        return {
            "parent": {
                "summary": credentials.summary_for(kind, parent=True),
                "rules": [_rule(r) for r in credentials.rules_for(kind, parent=True)],
            }
        }
    return {
        kind.value: {
            "summary": credentials.summary_for(kind),
            "rules": [_rule(r) for r in credentials.rules_for(kind) if r.id not in TOO_EASY],
        }
        for kind in (CredentialKind.PIN, CredentialKind.PASSWORD)
    }


def ended_words(sessions: int) -> str:
    """What the disable button says it will do (choice 1)."""
    if sessions == 0:
        return "Disable"
    return f"Disable (ends {sessions} session{'' if sessions == 1 else 's'})"


def actions_view(account: Account, sessions: int) -> dict[str, object]:
    """Which actions the account page offers, and how the buttons are worded."""
    if account.kind == AccountKind.PARENT:
        return {"parent": True}
    return {
        "parent": False,
        "disabled": account.status == AccountStatus.DISABLED,
        "disable_words": ended_words(sessions),
        "lockable": account.failed_count > 0 or account.locked_until is not None,
        "sessions": sessions,
        "bands": BANDS,
    }


# --- Inside --------------------------------------------------------------------------------


def _rule(rule: Rule) -> dict[str, str]:
    return {"id": rule.id.value, "message": rule.message}


async def _account_page(
    request: Request,
    found: Account,
    *,
    done: str | None = None,
    problems: list[str] | None = None,
    kind: str | None = None,
) -> HTMLResponse:
    sessions: Sessions = request.app.state.sessions
    listed = await asyncio.to_thread(sessions.list_for_account, found.id)
    last = await asyncio.to_thread(sessions.last_used, found.id)
    return page(
        "account.html",
        status=200 if problems is None else 400,
        bar=bar(request),
        account=account_view(found, listed, last),
        actions=actions_view(found, len(listed)),
        rules=rules_view(),
        kind=kind or found.credential_kind.value,
        done=done,
        problems=problems or [],
        too_easy=credentials.TOO_EASY_MESSAGE,
        longest_password=credentials.MAX_PASSWORD_LENGTH,
        longest_pin=credentials.PIN_MAX_LENGTH,
    )


def _new_page(
    request: Request,
    kept: Mapping[str, object] | None = None,
    *,
    problems: list[str] | None = None,
) -> HTMLResponse:
    return page(
        "account_new.html",
        status=200 if problems is None else 400,
        bar=bar(request),
        kept=dict(kept or {"name": "", "colour": COLOURS[0], "band": 1, "kind": "pin"}),
        colours=COLOURS,
        bands=BANDS,
        rules=rules_view(),
        problems=problems or [],
        too_easy=credentials.TOO_EASY_MESSAGE,
        longest_name=NAME_MAX_LENGTH,
        longest_password=credentials.MAX_PASSWORD_LENGTH,
        longest_pin=credentials.PIN_MAX_LENGTH,
    )


def _password_page(
    request: Request, *, done: str | None = None, problems: list[str] | None = None
) -> HTMLResponse:
    return page(
        "password.html",
        status=200 if problems is None else 400,
        bar=bar(request),
        rules=rules_view(parent=True),
        different=_rule(credentials.DIFFERENT_FROM_CURRENT),
        done=done,
        problems=problems or [],
        longest_password=credentials.MAX_PASSWORD_LENGTH,
    )


async def _account(request: Request, number: str) -> Account:
    if not (number.isascii() and number.isdigit() and len(number) <= 10):
        raise HTTPException(status_code=404)
    found = await _accounts(request).get_account(int(number))
    if found is None:
        raise HTTPException(status_code=404)
    return found


async def _chat_account(request: Request, number: str, names: tuple[str, ...]) -> Account:
    """The chat account an action is for, with the form checked: exactly these fields.
    The parent account has no actions here (choice 5): "not found"."""
    found = await _account(request, number)
    fields(await form_of(request), names)
    if found.kind != AccountKind.CHAT:
        raise HTTPException(status_code=404)
    return found


async def _gone_if_missing[T](call: Awaitable[T]) -> T:
    """An account removed between the page and the action (another tab): "not found"."""
    try:
        return await call
    except (AccountNotFound, NotAChatAccount):
        raise HTTPException(status_code=404) from None


def _choice(value: str, allowed: tuple[str, ...]) -> str:
    """A value the page offers as a choice; anything else did not come from the page."""
    if value not in allowed:
        raise HTTPException(status_code=400)
    return value


def _accounts(request: Request) -> AccountService:
    return request.app.state.accounts


def _done(found: Account, word: str) -> RedirectResponse:
    return _to(f"/accounts/{found.id}?done={word}")


def _to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)
