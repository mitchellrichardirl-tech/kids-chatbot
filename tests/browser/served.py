"""Both sides of the app served for a real browser (level B, ARCHITECTURE.md 9.2,
decision 84): built as `main` builds them, against a fresh database file and the
stand-in model server, each side listening on a free port on 127.0.0.1.

The app is started for development (as `make run` starts it), because the browser reaches
it over plain http on its own ports: the cookies then have no ``__Host-`` prefix, and the
pages' own addresses pass the Origin check (OQ-29, OQ-31). Nothing else changes.

The listeners run in a thread of their own with their own event loop; the tests drive a
browser from the main thread. The real clock is used: the browser cannot be told about a
fake one. Every name, PIN and password here is made up.
"""

import asyncio
import socket
import threading
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.chat.running import running_chat
from kidschat.clock import now_ms
from kidschat.config import parse_config
from kidschat.logs import Sensitive
from kidschat.pages.forgery import allowed_origins
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import create_app
from tests.standin import CHAT_MODEL, StandIn

PIN = "4739"
PARENT_PASSWORD = "made-up parent password 7"
START_SECONDS = 10


@dataclass
class Served:
    """Where the two sides can be reached, and the accounts made for the test."""

    family: str
    parent: str
    accounts: AccountService
    aoife: int
    loop: asyncio.AbstractEventLoop

    def run(self, coroutine):
        """Run a coroutine on the app's own loop (the account service lives there)."""
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(START_SECONDS)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def served(folder: Path, standin: StandIn) -> Iterator[Served]:
    """The app, listening, with a parent account and one child (Aoife, PIN, Band 1)."""
    ports = {Side.FAMILY: _free_port(), Side.PARENT: _free_port()}
    config = parse_config(
        {
            "host": {"address": "192.168.1.50"},
            "model_server": {"address": standin.base_url},
            "time_limits": {"answer_seconds": 2},
            "app": {"family_port": ports[Side.FAMILY], "parent_port": ports[Side.PARENT]},
        }
    )
    ready = threading.Event()
    found: dict = {}

    async def main() -> None:
        async with AsyncExitStack() as running:
            db = running.enter_context(open_archive(folder))
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO setting (key, value, updated_at) VALUES ('active_model', ?, ?)",
                    (CHAT_MODEL, now_ms()),
                )
            hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
            running.callback(hasher.close)
            accounts = AccountService(db, hasher)
            await accounts.create_parent_account(Sensitive(PARENT_PASSWORD))
            aoife = await accounts.create_chat_account(
                "Aoife", band=1, credential_kind="pin", credential=Sensitive(PIN), colour="pink"
            )
            chat = await running.enter_async_context(running_chat(config, db, check_seconds=0.05))
            servers = [
                uvicorn.Server(
                    uvicorn.Config(
                        create_app(
                            side,
                            db,
                            accounts,
                            allowed_origins(config, side, development=True),
                            chat.flow if side is Side.FAMILY else None,
                            True,  # development
                            chat.lock,
                            chat.policy_error,
                        ),
                        host="127.0.0.1",
                        port=port,
                        log_config=None,
                        access_log=False,
                        timeout_graceful_shutdown=1,
                    )
                )
                for side, port in ports.items()
            ]
            tasks = [asyncio.create_task(server.serve()) for server in servers]
            while not all(server.started for server in servers):
                if any(task.done() for task in tasks):
                    await asyncio.gather(*tasks)  # raises what stopped it
                await asyncio.sleep(0.01)
            found.update(
                accounts=accounts, aoife=aoife, loop=asyncio.get_running_loop(), servers=servers
            )
            ready.set()
            await asyncio.gather(*tasks)  # until the test is over (should_exit, below)

    def thread_main() -> None:
        try:
            asyncio.run(main())
        except BaseException as error:  # handed to the test, which would otherwise hang
            found["error"] = error
            ready.set()

    thread = threading.Thread(target=thread_main, name="served-app", daemon=True)
    thread.start()
    ready.wait(START_SECONDS)
    if "error" in found:
        raise found["error"]
    assert ready.is_set(), "the app did not start listening"
    try:
        yield Served(
            family=f"http://127.0.0.1:{ports[Side.FAMILY]}",
            parent=f"http://127.0.0.1:{ports[Side.PARENT]}",
            accounts=found["accounts"],
            aoife=found["aoife"],
            loop=found["loop"],
        )
    finally:
        for server in found["servers"]:
            server.should_exit = True  # Uvicorn looks at it every tenth of a second
        thread.join(START_SECONDS)
        if "error" in found:
            raise found["error"]
