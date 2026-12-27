"""Development entry point: `python -m kidschat` (or `make run`).

Runs both listeners in one process with one event loop, as the installed system
does (ARCHITECTURE.md 4.3, C2). Ports here are for development only; in the
installed system the app is reached only through the front door.
"""

from __future__ import annotations

import asyncio
import os

import uvicorn

from kidschat.web import Side, create_app

FAMILY_PORT = int(os.environ.get("KIDSCHAT_FAMILY_PORT", "8000"))
PARENT_PORT = int(os.environ.get("KIDSCHAT_PARENT_PORT", "8001"))
HOST = os.environ.get("KIDSCHAT_HOST", "127.0.0.1")


async def serve() -> None:
    servers = [
        uvicorn.Server(uvicorn.Config(create_app(side), host=HOST, port=port, log_level="info"))
        for side, port in ((Side.FAMILY, FAMILY_PORT), (Side.PARENT, PARENT_PORT))
    ]
    await asyncio.gather(*(server.serve() for server in servers))


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
