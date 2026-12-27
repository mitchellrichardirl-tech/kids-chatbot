"""Application factory.

The app is built twice in one process: once for the family side and once for the
parent side (ARCHITECTURE.md 4.3, C2). Which listener a request arrived on is the
sole basis for treating it as a family or a parent request, so the two sides are
separate applications with separate routes rather than one application with a
switch.

Routes are grouped in routers, and each router is listed for the side it belongs to:
``FAMILY_ROUTERS`` or ``PARENT_ROUTERS``. A parent route is therefore not "refused" on
the family port; it does not exist there, and a request for it is answered "not found"
like any other unknown address. Stories that add pages add their router to one list.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Receive, Scope, Send

from kidschat import __version__
from kidschat.accounts.service import AccountService
from kidschat.accounts.sessions import Sessions
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock
from kidschat.chat.flow import ChatFlow
from kidschat.logs import log
from kidschat.pages.chat import chat_router
from kidschat.pages.family import family_pages
from kidschat.pages.forgery import Forbidden, Refusal, answer_forbidden, origin_allowed
from kidschat.pages.manage import manage_pages
from kidschat.pages.parent import parent_pages
from kidschat.pages.render import STATIC_FOLDER, page
from kidschat.pages.review import review_pages
from kidschat.pages.session import (
    NotSignedIn,
    answer_not_signed_in,
    session_router,
    wants_a_page,
)
from kidschat.sides import Side

__all__ = [
    "FAMILY_ROUTERS",
    "EVERY_ANSWER",
    "GENERIC_ERROR_TEXT",
    "PARENT_ROUTERS",
    "Side",
    "create_app",
    "routers_for",
]

GENERIC_ERROR_TEXT = "Something went wrong."

# Sent with every answer (7.5, 7.6): nothing is kept by the browser; a page may load
# scripts, styles and pictures from this system only, and nothing inline; no page of
# this system can be shown inside another site's page; the browser does not guess at
# the kind of an answer; no address of this system is passed to another site; no camera,
# microphone, location or payment.
EVERY_ANSWER = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}

# The routes of each side. More pages come with later stories (M1-16c, M1-16d, M1-17).
FAMILY_ROUTERS: tuple[APIRouter, ...] = (
    session_router(Side.FAMILY),
    chat_router(),
    family_pages(),
)
PARENT_ROUTERS: tuple[APIRouter, ...] = (
    session_router(Side.PARENT),
    parent_pages(),
    review_pages(),
    manage_pages(),
)


class _NoWebSockets:
    """Refuse every WebSocket connection.

    The system has none (pages poll, 4.7), and the checks in ``create_app`` look at
    ordinary requests only: a WebSocket route added one day would slip past them.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)


def routers_for(side: Side) -> tuple[APIRouter, ...]:
    """Return the routers of one side, and only of that side."""
    return {Side.FAMILY: FAMILY_ROUTERS, Side.PARENT: PARENT_ROUTERS}[Side(side)]


def create_app(
    side: Side,
    db: Database | None = None,
    accounts: AccountService | None = None,
    origins: frozenset[str] = frozenset(),
    chat: ChatFlow | None = None,
    development: bool = False,
    lock: Lock | None = None,
    policy_error: str | None = None,
    categories: Mapping[str, str] | None = None,
) -> FastAPI:
    """Build the application for one side, with that side's routes and no others.

    ``origins`` are the addresses this side's pages are served at (7.6; see
    kidschat.pages.forgery). A request that changes something is refused unless it says
    it comes from one of them, so with none given every such request is refused.

    ``db`` is the open database and ``accounts`` the account service; both are shared by
    the two sides and kept in ``app.state`` for the routes, with ``app.state.sessions``.
    They are None only in tests of parts that do not touch the database. ``chat`` is the
    message flow, for the family side's chat requests (``app.state.chat``); ``lock`` the
    lock state, for the parent side's unlock page and "Lock now" (``app.state.lock``);
    ``policy_error`` what is wrong with the guardrail files, if anything (6.9), for the
    parent's home page until the status page exists (M1-17); ``categories`` the names
    of the topic categories (6.3) from the loaded policy, by identifier, for the
    parent's conversation view (M1-16a; empty when the policy files are faulty).

    ``development`` says the app was started for development (kidschat.__main__): the
    session cookie then has a name a browser accepts over plain http (kidschat.pages.
    session). Every answer is sent with the headers of 7.5 and 7.6 (``EVERY_ANSWER``),
    among them ``Cache-Control: no-store``, so that "Back" after "Switch person" never
    shows the previous child's pages. The style sheet and scripts of the pages are served
    at ``/static`` on both sides.
    """
    app = FastAPI(
        title=f"Kids Chatbot ({side.value} side)",
        version=__version__,
        # No interactive API pages: nothing is served that a child's browser does not need.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        # No redirect from "/page/" to "/page": it would repeat the address it was sent
        # (7.6), and make a browser send a form, PIN included, a second time.
        redirect_slashes=False,
    )
    app.state.side = side
    app.state.db = db
    app.state.accounts = accounts
    app.state.sessions = None if db is None else Sessions(db)
    app.state.chat = chat
    app.state.lock = lock
    app.state.policy_error = policy_error
    app.state.categories = dict(categories or {})
    app.state.development = development
    for router in routers_for(side):
        app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_FOLDER), name="static")
    app.add_exception_handler(NotSignedIn, answer_not_signed_in)
    app.add_middleware(_NoWebSockets)

    @app.exception_handler(Forbidden)
    async def forbidden(request: Request, exc: Forbidden) -> Response:
        return answer_forbidden(request, exc.refusal)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        """A browser asking for a page that is not there gets a page with a way back;
        anything else is answered as FastAPI does, with a bare JSON body."""
        if exc.status_code == 404 and request.method == "GET" and wants_a_page(request):
            return page("not_found.html", status=404)
        return await http_exception_handler(request, exc)

    @app.middleware("http")
    async def every_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
        """The Origin check before anything else (7.6), and the headers on every answer."""
        if origin_allowed(request, origins):
            response = await call_next(request)
        else:
            response = answer_forbidden(request, Refusal.ORIGIN)
        response.headers.update(EVERY_ANSWER)
        return response

    @app.exception_handler(Exception)
    async def request_failed(request: Request, exc: Exception) -> PlainTextResponse:
        """Answer any error that no route dealt with (ARCHITECTURE.md 7.6, "Errors").

        The page is generic; the details go to the technical log only, and there only the
        kind of error and where it arose: its message may hold what a child typed (7.8).
        """
        log.exception("request_failed", exc, side=side)
        # This answer is made outside the step above, so it is given the headers here.
        return PlainTextResponse(GENERIC_ERROR_TEXT, status_code=500, headers=EVERY_ANSWER)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "side": side.value}

    return app
