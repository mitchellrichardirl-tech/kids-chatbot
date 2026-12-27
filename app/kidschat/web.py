"""Application factory.

The app is built twice in one process: once for the family side and once for the
parent side (ARCHITECTURE.md 4.3, C2). Which listener a request arrived on is the
sole basis for treating it as a family or a parent request, so the two sides are
separate applications with separate routes rather than one application with a
switch.
"""

from __future__ import annotations

from enum import StrEnum

from fastapi import FastAPI

from kidschat import __version__


class Side(StrEnum):
    FAMILY = "family"
    PARENT = "parent"


def create_app(side: Side) -> FastAPI:
    """Build the application for one side. Routes are added per side as stories land."""
    app = FastAPI(
        title=f"Kids Chatbot ({side.value} side)",
        version=__version__,
        # No interactive API pages: nothing is served that a child's browser does not need.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.side = side

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "side": side.value}

    return app
