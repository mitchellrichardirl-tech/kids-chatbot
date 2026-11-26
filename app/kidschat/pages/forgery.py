"""Requests made by another website in the person's name (ARCHITECTURE.md 7.6, T10).

Part 3 of BACKLOG.md M1-06. A page on any website can make a browser send a request to
this system, and the browser adds the system's cookie. Two things stop such a request
from doing anything (7.6: "every state-changing request carries a per-session token, and
its Origin header must be on the allowlist for the entrance it arrived on"):

* **The Origin check.** A browser says which site the page that made the request came
  from. A request that changes something (any method but GET, HEAD and OPTIONS) is
  refused unless that is one of this entrance's own addresses. It covers sign-in and
  sign-out too, which work without a session: otherwise another site could sign a child
  out, or in as someone else.
* **The token.** A value that only the system's own pages know, because the system writes
  it into them. It is worked out from the session identifier, so nothing is stored
  (5.3), and it changes whenever the identifier does. It is sent back in the header
  ``X-CSRF-Token`` by the page's script, or in the field ``csrf`` of an ordinary form.
  With the header, the body can be of any kind; without it, the body must be a form.

The addresses of each entrance (7.3): the family entrance is reached at the host PC's
address on the home network and at its local name, if it has one; the parent entrance
at ``localhost`` and ``127.0.0.1`` on the host PC. Always ``https``.

Choices where the specification is silent:

1. A request that changes something is refused unless it has exactly one Origin header.
   Every current browser sends one with such a request.
2. The token is HMAC-SHA256 keyed with the session identifier, over a fixed label. It is
   not the hash kept in the database, which is not a secret.
3. Only when the app is started for development (KIDSCHAT_ENV=development, which
   ``make run`` sets; see kidschat.__main__) are the app's own two ports on ``localhost``
   and ``127.0.0.1``, over plain http, allowed as well, so that it can be used from a
   browser on the development machine. The technical log says so at start.
4. A refused request is answered 403 ``{"outcome": "forbidden"}`` whichever check it
   failed; the technical log says which.
5. Signing in and signing out need no token. A sign-in has no session yet. A sign-out
   that was refused for an out-of-date token (a second tab, after the PIN was entered
   again in the first) would leave a child signed in on a shared device; and a sign-in
   ends the browser's session anyway. The Origin check covers both.

Why 7.6 prescribes ``Referrer-Policy: same-origin`` and not ``no-referrer``: under
``no-referrer`` browsers send ``Origin: null`` with an ordinary form (though not with a
request made by the page's script). This check refuses ``null``, and must go on doing so.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from enum import StrEnum

from fastapi import Request
from fastapi.responses import JSONResponse

from kidschat.config import Config
from kidschat.logs import Sensitive, log
from kidschat.pages.forms import TOKEN_FIELD, form_of
from kidschat.sides import Side

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
TOKEN_HEADER = "X-CSRF-Token"  # noqa: S105 - the name of a header, not a secret
_TOKEN_LABEL = b"kidschat csrf token v1"


class Refusal(StrEnum):
    """Which check refused a request; for the technical log only (choice 4)."""

    ORIGIN = "origin"
    TOKEN = "token"  # noqa: S105


class Forbidden(Exception):
    """A request that failed one of the two checks. Answered by ``answer_forbidden``."""

    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


def allowed_origins(config: Config, side: Side, *, development: bool = False) -> frozenset[str]:
    """The addresses a page of this entrance can have, as browsers write them (7.3)."""
    if side == Side.FAMILY:
        hosts = [config.host.address]
        if config.host.local_name:
            hosts.append(config.host.local_name.lower())
        port, app_port = config.ports.family, config.app.family_port
    else:
        hosts = ["localhost", "127.0.0.1"]
        port, app_port = config.ports.parent, config.app.parent_port
    # A browser leaves the port out of an https address when it is 443.
    origins = {f"https://{host}" if port == 443 else f"https://{host}:{port}" for host in hosts}
    if development:  # choice 3
        origins |= {f"http://localhost:{app_port}", f"http://127.0.0.1:{app_port}"}
    return frozenset(origins)


def origin_allowed(request: Request, origins: frozenset[str]) -> bool:
    """Say whether a request may go on: it changes nothing, or comes from our own page."""
    if request.method in SAFE_METHODS:
        return True
    sent = request.headers.getlist("origin")
    return len(sent) == 1 and sent[0] in origins


def csrf_token(identifier: Sensitive[str]) -> Sensitive[str]:
    """The token for the pages of one session (choice 2). Revealed only into a page."""
    digest = hmac.new(identifier.reveal().encode("utf-8"), _TOKEN_LABEL, hashlib.sha256).digest()
    return Sensitive(base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"))


async def require_token(request: Request, identifier: Sensitive[str]) -> None:
    """Raise Forbidden unless the request carries the token of this session.

    The token is taken from the header if the request has that header, whatever its
    body is; otherwise from the form that came with it (see kidschat.pages.forms for
    what is refused as not being a form).
    """
    sent = request.headers.get(TOKEN_HEADER)
    if sent is None:
        sent = (await form_of(request)).get(TOKEN_FIELD, "")
    expected = csrf_token(identifier).reveal()
    if not hmac.compare_digest(sent.encode("utf-8"), expected.encode("ascii")):
        raise Forbidden(Refusal.TOKEN)


def answer_forbidden(request: Request, refusal: Refusal) -> JSONResponse:
    """The answer to a request that failed a check, and a line in the technical log."""
    log.warning("request_refused", side=request.app.state.side, reason=refusal)
    return JSONResponse({"outcome": "forbidden"}, status_code=403)
