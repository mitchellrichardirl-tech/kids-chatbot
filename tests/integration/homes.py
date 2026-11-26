"""The family side of the app as a test uses it: one that can be stopped and started
again, with a browser that signs in (shared by the level B tests of the chat).

The chat is made as `main` makes it (from the configuration and the database, with the
keeper of the models), against a real database file and the stand-in model server. The
`home` fixture (tests/integration/conftest.py) hands one to a test.
"""

import asyncio
import sqlite3
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.chat.running import RunningChat, running_chat
from kidschat.clock import FakeClock
from kidschat.config import parse_config
from kidschat.pages.forgery import TOKEN_HEADER, allowed_origins
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import create_app
from tests.standin import StandIn

T = 1_800_000_000_000
PIN = "4739"
ORIGIN = "https://192.168.1.50"
AS_A_BROWSER = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


class Home:
    """The family side of the app, which can be stopped and started again, and a browser
    that keeps its cookies across that."""

    def __init__(self, folder: Path, standin: StandIn, clock: FakeClock) -> None:
        self.folder, self.standin, self.clock = folder, standin, clock
        self.config = parse_config(
            {
                "host": {"address": "192.168.1.50"},
                "model_server": {"address": standin.base_url},
                "time_limits": {"answer_seconds": 1},
            }
        )
        self.aoife = self.cillian = 0
        self.cookies = httpx.Cookies()
        self.token = ""
        self.last: dict = {}  # what the last message sent with ``ask`` was answered
        self.chat: RunningChat
        self._running: AsyncExitStack | None = None

    async def start(self) -> None:
        running = AsyncExitStack()
        self.db = running.enter_context(open_archive(self.folder))
        hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
        running.callback(hasher.close)
        self.accounts = AccountService(self.db, hasher)
        self.chat = await running.enter_async_context(
            running_chat(self.config, self.db, check_seconds=0.05)
        )
        origins = allowed_origins(self.config, Side.FAMILY)
        self.app = create_app(Side.FAMILY, self.db, self.accounts, origins, self.chat.flow)
        self.browser = self.another_browser()
        self.browser.cookies = self.cookies
        self._running = running

    async def stop(self) -> None:
        if self._running is not None:
            self.cookies = self.browser.cookies
            await self._running.aclose()
            self._running = None

    def another_browser(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="https://testserver",
            headers={"origin": ORIGIN},
        )

    async def sign_in(self, account: int | None = None, browser=None) -> str:
        response = await (browser or self.browser).post(
            "/session/sign-in", data={"account": str(account or self.aoife), "credential": PIN}
        )
        assert response.status_code == 200
        token = response.json()["csrf"]
        if browser is None:
            self.token = token
        return token

    async def send(self, text: str, conversation: str | None = None) -> httpx.Response:
        form = {"text": text} | ({} if conversation is None else {"conversation": conversation})
        return await self.browser.post(
            "/chat/messages", data=form, headers={TOKEN_HEADER: self.token}
        )

    async def how_far(self, sent: dict, browser=None) -> httpx.Response:
        return await (browser or self.browser).get(
            f"/chat/conversations/{sent['conversation']}/answers/{sent['answer']}"
        )

    async def outcome(self, sent: dict, within: float = 5) -> dict:
        """Ask as the page does (more often), until the answer is done or has failed."""
        async with asyncio.timeout(within):
            while True:
                response = await self.how_far(sent)
                assert response.status_code == 200
                if response.json()["stage"] in ("done", "failed"):
                    # The outcome is stored; let the answer's task write its last log
                    # line and tidy up before the test looks.
                    await asyncio.gather(*self.chat.flow._tasks.values())
                    await asyncio.sleep(0)
                    return response.json()
                await asyncio.sleep(0.02)

    async def ask(self, text: str, conversation: str | None = None) -> dict:
        response = await self.send(text, conversation)
        assert response.status_code == 200
        self.last = response.json()
        return await self.outcome(self.last)

    def rows(self) -> list[tuple]:
        conn = sqlite3.connect(self.folder / "chat.db")
        try:
            return conn.execute(
                "SELECT kind, status FROM message ORDER BY created_at, seq"
            ).fetchall()
        finally:
            conn.close()

    def set_model(self, name: str | None) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM setting WHERE key = 'active_model'")
            if name is not None:
                conn.execute(
                    "INSERT INTO setting (key, value, updated_at) VALUES ('active_model', ?, ?)",
                    (name, T),
                )
