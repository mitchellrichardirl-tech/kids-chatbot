"""The parent side of the app as a test uses it (the level B tests of the parent pages,
BACKLOG.md M1-16a and M1-16b): both sides as `main` builds them, through test browsers,
against a real database file, with a parent account and two made-up children.

Each test file makes its ``home`` fixture with ``parent_home(tmp_path)``. Every name,
PIN, password and conversation here is made up; none is a child's words.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.archive import crypto
from kidschat.archive.conversations import AnswerFacts, Conversation, Conversations
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock
from kidschat.chat.flow import ChatFlow
from kidschat.clock import FakeClock, use_clock
from kidschat.config import parse_config
from kidschat.logs import Sensitive
from kidschat.pages.forgery import allowed_origins
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import create_app

T = 1_800_000_000_000
PIN = "4739"
PARENT_PASSWORD = "made-up parent password 7"
CONFIG = parse_config({"host": {"address": "192.168.1.50"}})
ORIGIN = {Side.FAMILY: "https://192.168.1.50", Side.PARENT: "https://localhost:8443"}
AS_A_BROWSER = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
FACTS = AnswerFacts("stand-in:1b", "stamp-1", 3200, 40)
NAMES = {"G6": "Sexual content of any kind", "G10": "Crime, hacking"}
PAGES = ("/accounts", "/conversations")


@dataclass
class Home:
    db: Database
    accounts: AccountService
    clock: FakeClock
    family: TestClient
    parent: TestClient
    aoife: int
    cillian: int

    @property
    def lock(self) -> Lock:
        return self.parent.app.state.lock

    def page(self, path: str, side: Side = Side.PARENT) -> httpx.Response:
        client = self.family if side is Side.FAMILY else self.parent
        return client.get(path, headers=AS_A_BROWSER, follow_redirects=False)

    def parent_signs_in(self) -> str:
        signed_in = self.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
        assert signed_in.status_code == 200
        return signed_in.json()["csrf"]

    def child_signs_in(self, account: int | None = None) -> None:
        signed_in = self.family.post(
            "/session/sign-in", data={"account": str(account or self.aoife), "credential": PIN}
        )
        assert signed_in.status_code == 200

    def chat(self, account: int, *exchanges: tuple[str, str]) -> Conversation:
        """A conversation of made-up exchanges: the child's message, then the answer."""
        store = Conversations(self.db)
        conversation_id = None
        for asked, answered in exchanges:
            chat, _ = store.add_child_message(
                account, conversation_id, Sensitive(asked), self.lock.sealer()
            )
            conversation_id = chat.id
            pending = store.add_pending_answer(chat.id)
            store.complete_answer(pending.id, Sensitive(answered), self.lock.sealer(), FACTS)
        found = store.get_for_parent(conversation_id or "")
        assert found is not None
        return found

    def withhold(self, conversation: Conversation, asked: str, answer: str, reply: str) -> str:
        """A child's message whose answer was withheld (as M2-13 will do) and replaced."""
        store = Conversations(self.db)
        store.add_child_message(
            conversation.account_id, conversation.id, Sensitive(asked), self.lock.sealer()
        )
        pending = store.add_pending_answer(conversation.id)
        store.withhold_answer(
            pending.id, Sensitive(answer), Sensitive(reply), self.lock.sealer(), FACTS
        )
        return pending.id

    def event(self, conversation: Conversation, message_id: str, *matches: tuple) -> None:
        """A guardrail event on a message, as the guardrails (M2) will write it."""
        with self.db.write() as conn:
            event_id = conn.execute(
                "INSERT INTO guardrail_event (conversation_id, message_id, direction, handling, "
                "flag_level, layer, policy_stamp, created_at) "
                "VALUES (?, ?, 'output', 'redirect', 'review', 'L4', 'stamp-1', ?) RETURNING id",
                (conversation.id, message_id, T),
            ).fetchone()[0]
            for category, source, rule in matches:
                conn.execute(
                    "INSERT INTO event_match (event_id, category, source, rule_id) "
                    "VALUES (?, ?, ?, ?)",
                    (event_id, category, source, rule),
                )

    def opened(self) -> list[tuple[str, str | None, str | None]]:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT action, target, detail FROM parent_action_log "
                "WHERE action = 'conversation_opened' ORDER BY id"
            ).fetchall()


@contextmanager
def parent_home(tmp_path: Path) -> Iterator[Home]:
    """Both sides with a parent account and two children (Aoife, Cillian), signed out."""
    fake = FakeClock(T)
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with use_clock(fake), open_archive(tmp_path) as db:
        accounts = AccountService(db, hasher)

        async def make_accounts() -> tuple[int, int]:
            await accounts.create_parent_account(Sensitive(PARENT_PASSWORD))
            aoife = await accounts.create_chat_account(
                "Aoife", band=1, credential_kind="pin", credential=Sensitive(PIN), colour="pink"
            )
            cillian = await accounts.create_chat_account(
                "Cillian", band=2, credential_kind="pin", credential=Sensitive(PIN), colour="blue"
            )
            return aoife, cillian

        made = asyncio.run(make_accounts())
        lock = Lock(db)
        flow = ChatFlow(Conversations(db), gateway=Any, keys=lock)  # reading only
        apps = {
            Side.FAMILY: create_app(
                Side.FAMILY, db, accounts, allowed_origins(CONFIG, Side.FAMILY), flow, lock=lock
            ),
            Side.PARENT: create_app(
                Side.PARENT,
                db,
                accounts,
                allowed_origins(CONFIG, Side.PARENT),
                lock=lock,
                categories=NAMES,
            ),
        }
        clients = [
            TestClient(
                apps[side],
                base_url="https://testserver",
                headers={"origin": ORIGIN[side]},
                raise_server_exceptions=False,
            )
            for side in (Side.FAMILY, Side.PARENT)
        ]
        try:
            yield Home(db, accounts, fake, *clients, *made)
        finally:
            hasher.close()


def text_of(response: httpx.Response) -> str:
    assert response.status_code == 200, response.status_code
    assert response.headers["content-type"].startswith("text/html")
    return response.text


def with_a_chat_key(home: Home) -> Sensitive[str]:
    """A chat key set up, and the app started afterwards: locked (as in test_lock.py)."""
    secret = crypto.generate_unlock_secret()
    crypto.save_crypto_meta(home.db, crypto.new_crypto_meta(secret))
    lock = Lock(home.db)
    home.parent.app.state.lock = lock
    home.family.app.state.lock = lock
    home.family.app.state.chat = ChatFlow(Conversations(home.db), gateway=Any, keys=lock)
    return secret
