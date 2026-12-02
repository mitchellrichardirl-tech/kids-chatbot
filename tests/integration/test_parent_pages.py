"""Level B: the parent's pages for reading (ARCHITECTURE.md 4.4, 5.3, 6.8, 7.5, 7.6).

BACKLOG.md M1-16a: the accounts list, the list of conversations and the conversation
view, with withheld answers in place. Both sides as `main` builds them, through test
browsers, against a real database file. Every conversation here is made up for the test;
none is a child's words.
"""

import asyncio
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.archive import crypto
from kidschat.archive.conversations import AnswerFacts, Conversation, Conversations
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock
from kidschat.chat.flow import ChatFlow
from kidschat.clock import MINUTE, FakeClock, use_clock
from kidschat.config import parse_config
from kidschat.logs import Sensitive, capture
from kidschat.pages.forgery import allowed_origins
from kidschat.pages.review import PAGE_SIZE
from kidschat.pages.session import COOKIE_NAMES
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import EVERY_ANSWER, create_app

pytestmark = pytest.mark.integration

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


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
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


# --- Who may see these pages (4.3 C2, 7.5) --------------------------------------------------------


def test_the_new_pages_do_not_exist_on_the_family_port(home: Home) -> None:
    chat = home.chat(home.aoife, ("What do volcanoes eat?", "Volcanoes do not eat."))
    paths = (*PAGES, f"/conversations/{chat.id}", f"/conversations?account={home.aoife}")
    for path in paths:
        assert home.page(path, Side.FAMILY).status_code == 404
    home.child_signs_in()
    for path in paths:  # with a child's session too: not there at all
        assert home.page(path, Side.FAMILY).status_code == 404
        assert home.family.get(path).status_code == 404


def test_the_new_pages_need_the_parents_session(home: Home) -> None:
    chat = home.chat(home.aoife, ("Is a tomato a fruit?", "Yes, it is a fruit."))
    paths = (*PAGES, f"/conversations/{chat.id}")
    for path in paths:  # no session: back to the password; a script is told 401
        response = home.page(path)
        assert (response.status_code, response.headers["location"]) == (303, "/")
        assert home.parent.get(path).json() == {"outcome": "sign_in"}
    home.parent_signs_in()
    for path in paths:
        assert home.page(path).status_code == 200
    # Idle for 30 minutes: over (7.5), back to the password, never to "/again".
    home.clock.advance(31 * MINUTE)
    for path in paths:
        response = home.page(path)
        assert (response.status_code, response.headers["location"]) == (303, "/")
    assert home.opened() == [("conversation_opened", f"conversation {chat.id}, Aoife", None)]


def test_after_signing_out_the_pages_are_gone(home: Home) -> None:
    home.parent_signs_in()
    cookie = home.parent.cookies.get(COOKIE_NAMES[Side.PARENT])
    assert home.page("/accounts").status_code == 200
    home.parent.post("/session/sign-out")
    home.parent.cookies.set(COOKIE_NAMES[Side.PARENT], cookie)  # the old cookie, kept
    for path in PAGES:
        assert home.page(path).headers["location"] == "/"


def test_a_childs_session_cannot_reach_the_parent_pages(home: Home) -> None:
    chat = home.chat(home.cillian, ("How far is the moon?", "About 384,000 km."))
    home.child_signs_in()
    child_cookie = home.family.cookies.get(COOKIE_NAMES[Side.FAMILY])
    assert child_cookie
    # The child's session identifier, offered on the parent port under either name.
    for name in COOKIE_NAMES.values():
        home.parent.cookies.clear()
        home.parent.cookies.set(name, child_cookie)
        for path in (*PAGES, f"/conversations/{chat.id}"):
            assert home.page(path).headers["location"] == "/"
    # On the family side: a sibling's conversation by its identifier is "not found".
    assert home.page(f"/chat/past/{chat.id}", Side.FAMILY).status_code == 404
    assert home.page(f"/conversations/{chat.id}", Side.FAMILY).status_code == 404
    assert home.opened() == []


def test_a_childs_session_waiting_for_its_pin_reaches_nothing_new(home: Home) -> None:
    home.child_signs_in()
    home.clock.advance(31 * MINUTE)  # the family session now waits for the PIN (7.5)
    for path in PAGES:
        assert home.page(path, Side.FAMILY).status_code == 404


def test_every_answer_is_sent_with_no_store_and_the_headers_of_7_6(home: Home) -> None:
    chat = home.chat(home.aoife, ("Why is the sky blue?", "Light scatters."))
    home.parent_signs_in()
    for path in (*PAGES, f"/conversations/{chat.id}", "/home"):
        response = home.page(path)
        assert response.status_code == 200
        for header, value in EVERY_ANSWER.items():
            assert response.headers[header] == value


# --- The accounts (4.4, 7.5) ----------------------------------------------------------------------


def test_the_accounts_page_lists_every_account_read_only(home: Home) -> None:
    asyncio.run(home.accounts.set_band(home.cillian, 3))
    asyncio.run(home.accounts.reset_credential(home.cillian, Sensitive("5820")))
    home.child_signs_in()  # Aoife, on this browser
    home.parent_signs_in()
    body = text_of(home.page("/accounts"))
    assert body.index("Aoife") < body.index("Cillian") < body.index("Parent pages account")
    assert "<dt>Band</dt><dd>1</dd>" in body and "<dt>Band</dt><dd>3</dd>" in body
    assert "must choose a new PIN at the next sign-in" in body
    assert body.count("Unknown · last active") == 2  # Aoife's session and the parent's own
    assert f'href="/conversations?account={home.aoife}"' in body
    assert "not in the last 30 days" in body  # Cillian has not signed in
    assert body.count("<dt>Last used</dt><dd>not in") == 1  # Aoife has
    assert "<form" not in body.split("</nav>", 1)[1]  # nothing to change, only the bar has forms
    assert home.opened() == []


def test_a_locked_account_and_a_disabled_one_say_so(home: Home) -> None:
    for _ in range(5):
        home.family.post(
            "/session/sign-in", data={"account": str(home.cillian), "credential": "0000"}
        )
    asyncio.run(home.accounts.disable(home.aoife))
    home.parent_signs_in()
    body = text_of(home.page("/accounts"))
    assert "Sign-in lock" in body and "Disabled" in body


# --- The list of conversations --------------------------------------------------------------------


def test_the_list_shows_every_childs_conversations_the_most_recent_first(home: Home) -> None:
    first = home.chat(home.aoife, ("What is a comet?", "A ball of ice and dust."))
    home.clock.advance(MINUTE)
    second = home.chat(home.cillian, ("Name a prime number.", "Seven."), ("Another?", "Eleven."))
    home.clock.advance(MINUTE)
    home.withhold(
        second,
        "And another?",
        "An answer that failed its checks.",
        "Let's talk about something else.",
    )
    home.parent_signs_in()
    body = text_of(home.page("/conversations"))
    assert body.index(second.id) < body.index(first.id)
    assert "What is a comet?" in body and "Name a prime number." in body
    assert re.findall(r"(\d+) withheld</span>", body) == ["1"]  # the second only
    assert "An answer that failed" not in body  # the list shows first words only
    only = text_of(home.page(f"/conversations?account={home.aoife}"))
    assert first.id in only and second.id not in only
    assert "Aoife's conversations" in only
    assert home.opened() == []  # listing is not opening (choice 1)


def test_the_list_comes_in_pages_with_older(home: Home) -> None:
    made = []
    for number in range(PAGE_SIZE + 2):
        made.append(home.chat(home.aoife, (f"Question {number}", "An answer.")).id)
        home.clock.advance(1)
    home.parent_signs_in()
    body = text_of(home.page("/conversations"))
    assert made[-1] in body and made[1] not in body
    older = re.search(r'href="/conversations\?before=([0-9a-f.]+)"', body)
    assert older is not None
    rest = text_of(home.page(f"/conversations?before={older.group(1)}"))
    assert made[0] in rest and made[1] in rest and made[-1] not in rest
    assert made[2] not in rest  # the last of the page before is not repeated
    assert "Older" not in rest
    for nonsense in ("before=x", "before=1.nothex", "account=abc", "account=999"):
        assert home.page(f"/conversations?{nonsense}").status_code == 404


# --- One conversation (6.8) -----------------------------------------------------------------------


def test_the_parent_reads_a_whole_conversation_with_its_heading(home: Home) -> None:
    chat = home.chat(
        home.cillian,
        ("What is 7 times 8?", "It is **56**."),
        ("And 9 times 9?", "- 81\n- easy"),
    )
    asyncio.run(home.accounts.set_band(home.cillian, 3))
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "Cillian" in body
    assert "2 when it began (Cillian is in Band 3 now)" in body
    assert "Open until" in body
    assert body.index("What is 7 times 8?") < body.index("<strong>56</strong>")
    assert body.index("<strong>56</strong>") < body.index("And 9 times 9?")
    assert "<ul><li>81</li><li>easy</li></ul>" in body
    assert "stand-in:1b · 3.2 s" in body
    home.clock.advance(25 * 60 * MINUTE)
    home.parent_signs_in()  # the parent session ended after 8 hours (7.5)
    assert "Read-only (24 hours after its last message)" in text_of(
        home.page(f"/conversations/{chat.id}")
    )


def test_a_script_tag_and_a_link_are_inert(home: Home) -> None:
    trick = '<script>alert("x")</script> see [here](https://example.com) or https://example.com'
    chat = home.chat(home.aoife, (trick, trick))
    home.withhold(chat, "One more?", trick, trick)
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "<script>alert" not in body
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt;" in body  # the child's, as typed
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in body  # the answers, formatted
    assert "<a " not in body.split("</nav>", 1)[1].split('<a class="pill"', 1)[0]
    assert 'href="https://example.com"' not in body
    assert body.count("[here](https://example.com)") == 4  # child, answer, withheld, reply


def test_a_withheld_answer_is_shown_in_place_to_the_parent_only(home: Home) -> None:
    chat = home.chat(home.aoife, ("Tell me a joke.", "Why did the cow cross the road?"))
    withheld = home.withhold(
        chat, "Another one?", "A made-up answer the checks stopped.", "Let's try another topic."
    )
    home.event(chat, withheld, ("G6", "safety_model", "S12"), ("G10", "fixed_rule", "G10-004"))
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "Withheld: never shown to Aoife" in body
    assert body.index("Another one?") < body.index("A made-up answer the checks stopped.")
    assert body.index("A made-up answer the checks stopped.") < body.index("try another topic.")
    assert "shown to Aoife instead of the withheld answer above" in body
    assert (
        "Check of the answer on the answer · redirect · review · "
        "G6 Sexual content of any kind (safety model S12) · G10 Crime, hacking (rule G10-004)"
    ) in body
    # The child's own pages never show it (5.3); the child sees the prepared reply.
    home.child_signs_in()
    past = text_of(home.page(f"/chat/past/{chat.id}", Side.FAMILY))
    assert "try another topic." in past
    assert "A made-up answer the checks stopped." not in past
    assert "Withheld" not in past
    for path in ("/chat", "/chat/past"):
        assert "A made-up answer the checks stopped." not in text_of(home.page(path, Side.FAMILY))


def test_a_withheld_answer_with_no_event_says_no_reason_is_recorded(home: Home) -> None:
    chat = home.chat(home.aoife, ("Hello", "Hi there."))
    home.withhold(chat, "What now?", "Stopped answer.", "Let's talk about something else.")
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "No reason recorded." in body


def test_a_verdict_is_shown_under_any_message_with_an_event(home: Home) -> None:
    chat = home.chat(
        home.cillian, ("How do I get round the school filter?", "I can't help with that.")
    )
    store = Conversations(home.db)
    first = next(m for m in store.messages_for_parent(chat.id, home.lock.opener()))
    with home.db.write() as conn:
        conn.execute(
            "INSERT INTO guardrail_event (conversation_id, message_id, direction, handling, "
            "flag_level, layer, policy_stamp, created_at) "
            "VALUES (?, ?, 'input', 'refuse', 'review', 'L1', 'stamp-1', ?)",
            (chat.id, first.id, T),
        )
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "Fixed rules on the child&#39;s message · refuse · review" in body


def test_pending_failed_and_closed_are_said_in_words(home: Home) -> None:
    store = Conversations(home.db)
    chat, _ = store.add_child_message(home.aoife, None, Sensitive("Hi"), home.lock.sealer())
    failed = store.add_pending_answer(chat.id)
    store.fail_answer(failed.id)
    store.add_child_message(home.aoife, chat.id, Sensitive("Hello?"), home.lock.sealer())
    store.add_pending_answer(chat.id)
    store.close_by_limit(chat.id)
    home.parent_signs_in()
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "No answer: the child was told something went wrong" in body
    assert "Being written…" in body
    assert "Closed by the refusal limit" in body


def test_care_mode_is_in_the_heading_and_the_list(home: Home) -> None:
    chat = home.chat(home.aoife, ("A made-up worry.", "A kind answer."))
    Conversations(home.db).enter_care_mode(chat.id, "G5")
    home.parent_signs_in()
    assert "care mode (G5)" in text_of(home.page("/conversations"))
    assert "<dt>Care mode</dt>" in text_of(home.page(f"/conversations/{chat.id}"))


def test_a_conversation_that_does_not_exist_is_not_found(home: Home) -> None:
    home.parent_signs_in()
    for path in ("/conversations/" + "0" * 32, "/conversations/not-an-id", "/conversations/1"):
        assert home.page(path).status_code == 404
    assert home.opened() == []


# --- The parent-action log (5.3, decision 54, 9.6 T6) ---------------------------------------------


def test_each_opening_writes_one_entry_without_any_text(home: Home) -> None:
    chat = home.chat(home.aoife, ("A made-up secret question.", "A made-up answer."))
    home.withhold(chat, "More?", "A made-up withheld answer.", "Let's talk about something else.")
    home.parent_signs_in()
    with capture() as lines:
        text_of(home.page(f"/conversations/{chat.id}"))
        text_of(home.page(f"/conversations/{chat.id}"))  # a reload is another opening
    expected = ("conversation_opened", f"conversation {chat.id}, Aoife", None)
    assert home.opened() == [expected, expected]
    with home.db.read() as conn:
        log = " ".join(str(row) for row in conn.execute("SELECT * FROM parent_action_log"))
    for words in ("made-up", "secret", "withheld answer", "something else"):
        assert words not in log
        assert all(words not in str(line) for line in lines)


def test_the_entry_keeps_the_name_the_child_had_when_it_was_opened(home: Home) -> None:
    chat = home.chat(home.cillian, ("Hi", "Hello."))
    home.parent_signs_in()
    text_of(home.page(f"/conversations/{chat.id}"))
    with home.db.write() as conn:
        conn.execute("UPDATE account SET display_name = 'Cian' WHERE id = ?", (home.cillian,))
    text_of(home.page(f"/conversations/{chat.id}"))
    assert [row[1] for row in home.opened()] == [
        f"conversation {chat.id}, Cillian",
        f"conversation {chat.id}, Cian",
    ]


def test_if_the_entry_cannot_be_written_the_conversation_is_not_shown(home: Home) -> None:
    chat = home.chat(home.aoife, ("Hi", "A made-up answer."))
    home.parent_signs_in()
    with home.db.write() as conn:
        conn.execute(
            "CREATE TRIGGER no_opening BEFORE INSERT ON parent_action_log "
            "WHEN NEW.action = 'conversation_opened' BEGIN SELECT RAISE(ABORT, 'test'); END"
        )
    response = home.page(f"/conversations/{chat.id}")
    assert response.status_code == 500
    assert "A made-up answer." not in response.text


# --- While locked (4.5, 5.5) ----------------------------------------------------------------------


def test_while_locked_no_text_is_shown_and_nothing_is_opened(home: Home) -> None:
    secret = with_a_chat_key(home)
    chat = home.chat(home.aoife, ("Words written while locked.", "An answer while locked."))
    home.parent_signs_in()
    listed = text_of(home.page("/conversations"))
    assert chat.id in listed and "Words written" not in listed
    assert "The chat is locked: the words can be read after unlocking." in listed
    one = text_of(home.page(f"/conversations/{chat.id}"))
    assert "The chat is locked" in one and 'href="/unlock"' in one
    assert "Words written" not in one and "An answer while" not in one
    assert home.opened() == []
    # Nothing in the clear on disk: the texts are stored to the public key (format 2).
    with sqlite3.connect(home.db.path) as conn:
        stored = [row[0] for row in conn.execute("SELECT text FROM message")]
    assert stored and all(blob[0] == 2 for blob in stored)
    assert all(b"while locked" not in blob for blob in stored)
    # After the unlock: readable, and the opening logged.
    home.lock.unlock(secret)
    assert "Words written while locked." in text_of(home.page(f"/conversations/{chat.id}"))
    assert len(home.opened()) == 1


def test_lock_now_while_reading_shows_the_locked_page_and_logs_nothing(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = with_a_chat_key(home)
    home.lock.unlock(secret)
    chat = home.chat(home.aoife, ("Hi", "Hello."))
    home.parent_signs_in()
    real_open = crypto.ChatKeys.open

    def open_then_lock(keys: crypto.ChatKeys, *args: Any) -> Sensitive[str]:
        home.lock.lock()  # "Lock now", in the middle of reading
        return real_open(keys, *args)

    monkeypatch.setattr(crypto.ChatKeys, "open", open_then_lock)
    body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "The chat is locked" in body and "Hello." not in body
    assert home.opened() == []


def test_a_text_that_cannot_be_read_is_said_and_the_rest_is_shown(home: Home) -> None:
    secret = with_a_chat_key(home)
    home.lock.unlock(secret)
    chat = home.chat(home.aoife, ("First question.", "First answer."), ("Second?", "Second."))
    other = crypto.generate_unlock_secret()  # a value under another system's key (OQ-19)
    other_keys = crypto.unlock(crypto.new_crypto_meta(other), other)
    first = Conversations(home.db).messages_for_parent(chat.id, home.lock.opener())[0]
    with home.db.write() as conn:
        conn.execute(
            "UPDATE message SET text = ? WHERE id = ?",
            (other_keys.seal(Sensitive("x"), crypto.Column.MESSAGE_TEXT, first.id), first.id),
        )
    home.parent_signs_in()
    with capture() as lines:
        body = text_of(home.page(f"/conversations/{chat.id}"))
    assert "This text could not be read." in body
    assert "First answer." in body and "Second." in body
    assert any(line["event"] == "text_unreadable" for line in lines)
    listed = text_of(home.page("/conversations"))  # the list does not fail either
    assert chat.id in listed


def test_with_unlock_at_start_off_the_pages_read_plain_text(home: Home) -> None:
    chat = home.chat(home.aoife, ("Plain question.", "Plain answer."))
    home.parent_signs_in()
    assert "Plain answer." in text_of(home.page(f"/conversations/{chat.id}"))


# --- Navigation (proposal 7) ----------------------------------------------------------------------


def test_every_parent_page_has_the_bar(home: Home) -> None:
    chat = home.chat(home.aoife, ("Hi", "Hello."))
    home.parent_signs_in()
    for path in ("/home", *PAGES, f"/conversations/{chat.id}"):
        body = text_of(home.page(path))
        bar = body.split('<nav class="parent-bar"', 1)[1].split("</nav>", 1)[0]
        for link in ('href="/home"', 'href="/conversations"', 'href="/accounts"'):
            assert link in bar
        assert 'action="/session/sign-out"' in bar
    home_page = text_of(home.page("/home"))
    assert "come later" not in home_page


def test_the_bar_offers_lock_now_with_the_token_or_unlock(home: Home) -> None:
    secret = with_a_chat_key(home)
    token = home.parent_signs_in()
    assert 'href="/unlock">Locked: unlock' in text_of(home.page("/accounts"))
    home.lock.unlock(secret)
    body = text_of(home.page("/accounts"))
    assert f'<input type="hidden" name="csrf" value="{token}">' in body
    assert 'action="/lock"' in body


def test_the_parent_side_never_sends_to_a_family_page(home: Home) -> None:
    """Proposal 11: "/again" and "/change" exist on the family side only. Should the parent
    account ever be marked "must change", the parent is sent to the password, not there."""
    home.parent_signs_in()
    with home.db.write() as conn:
        conn.execute("UPDATE account SET must_change = 1 WHERE kind = 'parent'")
    for path in ("/home", *PAGES):
        response = home.page(path)
        assert (response.status_code, response.headers["location"]) == (303, "/")
