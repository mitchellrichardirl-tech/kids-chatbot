"""The parent side's sign-in page (ARCHITECTURE.md 7.4, 4.4; BACKLOG.md OQ-32).

BACKLOG.md M1-12. ``/`` asks for the parent password (the one account of this side) and
sends it to ``POST /session/sign-in`` through the same script as the family pages. On
success the browser goes to ``/home``, a line standing in for the parent pages (M1-16).
The parent account is never locked (7.4): after five wrong passwords each try waits 30
seconds, at most three wait at once, and a fourth is told "busy" at once.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from kidschat.pages.render import page
from kidschat.pages.session import SignedIn, signed_in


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
    async def home(who: SignedIn = Depends(signed_in)) -> HTMLResponse:  # noqa: B008
        """Stands in for the parent pages until M1-16."""
        return page(
            "placeholder.html",
            heading="Parent pages",
            text=f"You are signed in as {who.account.display_name}. The parent pages come later.",
            switch="Sign out",
        )

    return router
