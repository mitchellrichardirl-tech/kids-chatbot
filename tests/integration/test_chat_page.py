"""Level B: the chat page (ARCHITECTURE.md 3.3, 4.7, 5.4, 7.6, P6, P10) — BACKLOG.md M1-14,
both parts.

The family side with the chat made as `main` makes it, against the stand-in model server,
through a browser signed in with a PIN. The page is checked as text here; it was also
walked through in a real browser (Chrome), see reviews/M1-14a.md. Every text is made up.
"""

import re

import httpx
import pytest

from kidschat.archive import switching
from kidschat.archive.conversations import Conversations
from kidschat.archive.crypto import generate_unlock_secret
from kidschat.archive.schema import Handling
from kidschat.chat.flow import Decision
from kidschat.clock import HOUR, MINUTE
from kidschat.logs import Sensitive
from kidschat.pages import chat as chat_module
from kidschat.pages.chat import LONGEST_MESSAGE, SAVED_NOTICE
from kidschat.sides import Side
from kidschat.web import create_app
from tests.integration.homes import AS_A_BROWSER, ORIGIN, Home
from tests.standin import CHAT_MODEL

pytestmark = pytest.mark.integration


async def chat_page(
    home: Home, path: str = "/chat", browser: httpx.AsyncClient | None = None
) -> str:
    response = await (browser or home.browser).get(path, headers=AS_A_BROWSER)
    assert response.status_code == 200, response.status_code
    assert response.headers["content-type"].startswith("text/html")
    return response.text


def bubbles(body: str) -> list[tuple[str, str]]:
    """Each bubble on the page: its classes and what is inside it."""
    found = re.findall(r'<div class="bubble ([^"]*)"[^>]*>(.*?)</div>', body, flags=re.S)
    return [(classes, inside.strip()) for classes, inside in found]


# --- What is always on the page ------------------------------------------------------------------


async def test_the_page_says_whose_chat_it_is_and_that_chats_are_saved(home: Home) -> None:
    body = await chat_page(home)
    assert '<h1 class="name">Aoife</h1>' in body  # 3.3: whose chat it is
    assert SAVED_NOTICE in body  # P6, 6.7
    assert "saved" in SAVED_NOTICE and "parent can read them" in SAVED_NOTICE
    assert re.search(
        r'<form method="post" action="/session/sign-out">\s*<button[^>]*>Switch person', body
    )
    assert 'href="/chat/new"' in body
    assert f'<meta name="csrf" content="{home.token}">' in body
    assert f'maxlength="{LONGEST_MESSAGE}"' in body
    assert 'action="/chat/messages"' in body


async def test_before_anything_is_said_the_page_greets_the_child(home: Home) -> None:
    body = await chat_page(home)
    assert "Hi Aoife! What would you like to ask?" in body
    assert bubbles(body) == []
    assert 'data-conversation=""' in body


# --- The conversation the child can go on with (5.4) ---------------------------------------------


async def test_the_conversation_so_far_is_on_the_page(home: Home) -> None:
    home.standin.answer(CHAT_MODEL, "Because **sunlight** scatters.\n\n- blue most\n- red least")
    await home.ask("Why is the sky blue?")
    body = await chat_page(home)
    assert bubbles(body) == [
        ("mine", "Why is the sky blue?"),
        (
            "reply",
            "<p>Because <strong>sunlight</strong> scatters.</p>"
            "<ul><li>blue most</li><li>red least</li></ul>",
        ),
    ]
    assert f'data-conversation="{home.last["conversation"]}"' in body
    assert "What would you like to ask?" not in body


async def test_a_script_tag_and_a_link_in_a_message_are_inert(home: Home) -> None:
    """The acceptance of M1-14: in the child's message and in the answer alike."""
    home.standin.answer(
        CHAT_MODEL, '<script>alert("a")</script> [here](https://example.com) <a href="x">y</a>'
    )
    await home.ask('<script>alert("m")</script> <a href="https://example.com">click</a> & more')
    body = await chat_page(home)
    mine, reply = bubbles(body)
    assert mine == (
        "mine",
        "&lt;script&gt;alert(&#34;m&#34;)&lt;/script&gt; "
        "&lt;a href=&#34;https://example.com&#34;&gt;click&lt;/a&gt; &amp; more",
    )
    assert reply == (
        "reply",
        "<p>&lt;script&gt;alert(&quot;a&quot;)&lt;/script&gt; [here](https://example.com) "
        "&lt;a href=&quot;x&quot;&gt;y&lt;/a&gt;</p>",
    )
    section = body[body.index('<section id="messages"') : body.index("</section>")]
    assert "<script" not in section
    assert "<a " not in section
    # The answer as the page's script receives it is formatted the same way.
    fetched = (await home.how_far(home.last)).json()["reply"]
    assert fetched["html"] == reply[1]
    assert fetched["text"].startswith("<script>")


async def test_the_childs_message_is_shown_as_typed_not_formatted(home: Home) -> None:
    await home.ask("**not bold**\n- not a list")
    mine = bubbles(await chat_page(home))[0]
    assert mine == ("mine", "**not bold**\n- not a list")


async def test_an_answer_on_its_way_is_a_place_the_script_goes_on_asking_about(home: Home) -> None:
    home.standin.hang(CHAT_MODEL)
    sent = (await home.send("A question")).json()
    body = await chat_page(home)
    assert bubbles(body)[1][0] == "reply waiting"
    assert f'data-answer="{sent["answer"]}"' in body
    assert "Thinking…" in body


async def test_an_answer_that_failed_is_shown_with_the_words_of_4_8(home: Home) -> None:
    home.standin.stop()
    await home.ask("Anyone there?")
    assert bubbles(await chat_page(home))[1] == (
        "reply failed",
        "I&#39;m resting right now — try again later",
    )
    # After a restart the reason is not known any more: "something went wrong".
    await home.stop()
    await home.start()
    assert bubbles(await chat_page(home))[1] == ("reply failed", "Something went wrong, try again")


class RefuseEveryAnswer:
    """A check that withholds every answer, as the guardrails will some (6.4, L4)."""

    async def check_message(self, conversation: object, window: object) -> Decision:
        return Decision()

    async def check_answer(self, conversation: object, window: object, answer: object) -> Decision:
        return Decision(Handling.REFUSE, Sensitive("I can't help with that one."))


async def test_a_withheld_answer_is_never_on_the_childs_page(home: Home) -> None:
    home.chat.flow._checks = RefuseEveryAnswer()
    home.standin.answer(CHAT_MODEL, "An answer with the word zebra that the check withholds")
    outcome = await home.ask("A question")
    assert outcome["reply"]["text"] == "I can't help with that one."
    body = await chat_page(home)
    assert "zebra" not in body
    assert bubbles(body) == [
        ("mine", "A question"),
        ("reply", "<p>I can&#x27;t help with that one.</p>"),
    ]
    assert ("withheld_answer", None) in home.rows()  # kept, for the parent only


async def test_a_conversation_closed_by_the_limit_is_not_gone_on_with(home: Home) -> None:
    await home.ask("A question")
    Conversations(home.db).close_by_limit(home.last["conversation"])
    body = await chat_page(home)
    assert bubbles(body) == []
    assert 'data-conversation=""' in body


async def test_a_conversation_more_than_24_hours_old_is_not_gone_on_with(home: Home) -> None:
    await home.ask("Yesterday's question")
    home.clock.advance(23 * HOUR)
    await home.sign_in()  # the session had been idle
    assert len(bubbles(await chat_page(home))) == 2
    home.clock.advance(2 * HOUR)
    await home.sign_in()
    body = await chat_page(home)
    assert bubbles(body) == []
    assert 'data-conversation=""' in body
    assert "Yesterday" not in body


async def test_new_chat_shows_no_conversation_and_the_next_message_starts_one(home: Home) -> None:
    first = await home.ask("An old question")
    assert first["stage"] == "done"
    old = home.last["conversation"]
    body = await chat_page(home, "/chat/new")
    assert bubbles(body) == []
    assert 'data-conversation=""' in body
    # As the page's script does from there: a message with no conversation named.
    await home.ask("A new question")
    assert home.last["conversation"] != old
    body = await chat_page(home)
    assert [inside for _, inside in bubbles(body)][0] == "A new question"
    assert "An old question" not in body


async def test_the_page_shows_the_conversation_with_the_latest_message(home: Home) -> None:
    """5.4: "most recent" is by the last message, not by when the conversation began."""
    await home.ask("In the older conversation")
    older = home.last["conversation"]
    home.clock.advance(MINUTE)
    await home.ask("In the newer conversation")
    assert home.last["conversation"] != older
    assert "In the newer conversation" in await chat_page(home)
    home.clock.advance(MINUTE)
    await home.ask("Back in the older one", older)  # as a second tab would
    body = await chat_page(home)
    assert f'data-conversation="{older}"' in body
    assert "Back in the older one" in body
    assert "In the newer conversation" not in body


async def test_the_bar_is_measured_by_the_band_the_conversation_began_in(home: Home) -> None:
    """5.3: a conversation keeps its band; the model's answers keep that length."""
    await home.ask("A question")
    await home.accounts.set_band(home.aoife, 3)
    assert 'data-expected="200"' in await chat_page(home)  # still Band 1
    assert 'data-expected="333"' in await chat_page(home, "/chat/new")  # Band 3 from now on


async def test_only_ones_own_conversation_is_on_the_page(home: Home) -> None:
    await home.ask("Aoife's question")
    cillian = home.another_browser()
    await home.sign_in(home.cillian, cillian)
    body = await chat_page(home, browser=cillian)
    assert '<h1 class="name">Cillian</h1>' in body
    assert "Aoife" not in body
    assert bubbles(body) == []
    assert 'data-expected="280"' in body  # Band 2: about 210 words


# --- Who may see it, and what it may contain (7.5, 7.6) ------------------------------------------


async def test_the_chat_page_needs_a_session(home: Home) -> None:
    stranger = home.another_browser()
    for path in ("/chat", "/chat/new"):
        response = await stranger.get(path, headers=AS_A_BROWSER)
        assert (response.status_code, response.headers["location"]) == (303, "/")
    home.clock.advance(31 * MINUTE)
    response = await home.browser.get("/chat", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/again")


@pytest.mark.parametrize("path", ["/chat", "/chat/new"])
async def test_opening_the_chat_page_counts_as_activity(home: Home, path: str) -> None:
    """7.5: unlike asking how far an answer has got, which does not."""
    for _ in range(4):
        home.clock.advance(10 * MINUTE)
        assert (await home.browser.get(path, headers=AS_A_BROWSER)).status_code == 200


async def test_the_page_can_ask_whether_it_is_still_signed_in_without_that_being_activity(
    home: Home,
) -> None:
    """3.3, 7.5: so that the page goes to the PIN page by itself once that is due."""
    for _ in range(2):
        home.clock.advance(10 * MINUTE)
        asked = await home.browser.get("/session/state")
        assert (asked.status_code, asked.json()) == (200, {"outcome": "ok"})
    home.clock.advance(11 * MINUTE)
    asked = await home.browser.get("/session/state")
    assert (asked.status_code, asked.json()) == (401, {"outcome": "credential"})
    stranger = await home.another_browser().get("/session/state")
    assert (stranger.status_code, stranger.json()) == (401, {"outcome": "sign_in"})


async def test_a_name_with_html_in_it_is_shown_as_text_on_the_chat_page(home: Home) -> None:
    made = await home.accounts.create_chat_account(
        "<i>Bó</i> & Co", band=3, credential_kind="pin", credential=Sensitive("4739")
    )
    browser = home.another_browser()
    await home.sign_in(made, browser)
    body = await chat_page(home, browser=browser)
    assert '<h1 class="name">&lt;i&gt;Bó&lt;/i&gt; &amp; Co</h1>' in body
    assert "<i>" not in body
    assert "Hi &lt;i&gt;Bó&lt;/i&gt; &amp; Co!" in body


async def test_the_page_has_nothing_inline_and_loads_only_its_own_files(home: Home) -> None:
    home.standin.answer(CHAT_MODEL, "An answer")
    await home.ask("A question")
    body = await chat_page(home)
    assert not re.search(r"<script(?![^>]*\bsrc=)", body)
    assert not re.search(r"<style\b", body)
    assert " style=" not in body
    assert re.search(r' on\w+="', body) is None
    assert "http://" not in body and "https://" not in body
    assert 'src="/static/chat.js"' in body
    assert (await home.browser.get("/static/chat.js")).status_code == 200


async def test_the_parent_side_has_no_chat_page(home: Home) -> None:
    parent = create_app(Side.PARENT, home.db, home.accounts, frozenset({ORIGIN}))
    browser = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=parent), base_url="https://testserver"
    )
    for path in ("/chat", "/chat/new"):
        assert (await browser.get(path, headers=AS_A_BROWSER)).status_code == 404


# --- My past chats (M1-14b; 5.4) ---------------------------------------------------------------


LONG_QUESTION = (
    "The first question, which is long enough to be cut short in the list of past chats, is it?"
)


async def two_chats(home: Home) -> tuple[str, str]:
    """An older conversation and a newer one, an hour apart."""
    home.standin.answer(CHAT_MODEL, "**Older** answer")
    await home.ask(
        "The first question, which is long enough to be cut short in the list of past chats, is it?"
    )
    older = home.last["conversation"]
    home.clock.advance(HOUR)
    await home.sign_in()
    await home.ask("A newer question", None)
    await home.ask("And another", home.last["conversation"])
    return older, home.last["conversation"]


async def test_my_past_chats_lists_ones_own_conversations_newest_first(home: Home) -> None:
    older, newer = await two_chats(home)
    body = await chat_page(home, "/chat/past")
    assert "My past chats" in body
    entries = re.findall(
        r'<a class="chat-entry" href="/chat/past/([^"]+)">(.*?)</a>', body, flags=re.S
    )
    assert [entry[0] for entry in entries] == [newer, older]
    assert "15 Jan 2027, 09:00 · still open" in entries[0][1]
    assert "A newer question" in entries[0][1]
    assert "4 messages" in entries[0][1]
    assert "15 Jan 2027, 08:00 · still open" in entries[1][1]
    assert (
        "The first question, which is long enough to be cut short in the list of past ch…"
        in entries[1][1]
    )
    assert "2 messages" in entries[1][1]
    assert 'href="/chat"' in body  # back to the chat


async def test_the_first_words_in_the_list_are_shown_as_text(home: Home) -> None:
    await home.ask('<b>Bold?</b> & "quotes" <script>alert(1)</script>')
    body = await chat_page(home, "/chat/past")
    entry = re.search(r'<span class="first-words">(.*?)</span>', body)
    assert entry is not None
    assert entry.group(1) == (
        "&lt;b&gt;Bold?&lt;/b&gt; &amp; &#34;quotes&#34; &lt;script&gt;alert(1)&lt;/script&gt;"
    )
    assert "<script" not in body[body.index("<ul") :]


async def test_the_list_says_which_chats_are_over_and_counts_what_the_child_sees(
    home: Home,
) -> None:
    older, newer = await two_chats(home)
    home.standin.stop()
    await home.ask("No answer to this one", newer)  # a failed answer counts as a message too
    home.clock.advance(25 * HOUR)
    await home.sign_in()
    body = await chat_page(home, "/chat/past")
    entries = re.findall(
        r'<span class="when">(.*?)</span>.*?<span class="count">(.*?)</span>', body, flags=re.S
    )
    assert entries == [("15 Jan 2027, 09:00", "6 messages"), ("15 Jan 2027, 08:00", "2 messages")]
    assert "still open" not in body


async def test_the_list_is_in_the_order_of_the_latest_message(home: Home) -> None:
    older, newer = await two_chats(home)
    home.clock.advance(MINUTE)
    await home.ask("Back in the older one", older)
    body = await chat_page(home, "/chat/past")
    entries = re.findall(r'<a class="chat-entry" href="/chat/past/([^"]+)">', body)
    assert entries == [older, newer]


async def test_only_the_most_recent_chats_are_listed(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_module, "MOST_PAST_CHATS", 2)
    for question in ("One", "Two"):
        home.clock.advance(MINUTE)
        await home.ask(question, None)
    body = await chat_page(home, "/chat/past")
    assert body.count('class="chat-entry"') == 2
    assert "Only the most recent chats are shown." not in body  # exactly as many as are shown
    home.clock.advance(MINUTE)
    await home.ask("Three", None)
    body = await chat_page(home, "/chat/past")
    assert body.count('class="chat-entry"') == 2
    assert "Three" in body and "Two" in body and "One" not in body
    assert "Only the most recent chats are shown." in body
    assert "Switch person" in body


async def test_with_no_chats_yet_the_list_says_so(home: Home) -> None:
    body = await chat_page(home, "/chat/past")
    assert "No chats yet." in body
    assert "chat-entry" not in body


async def test_a_past_chat_is_shown_to_read_and_an_open_one_can_be_gone_on_with(home: Home) -> None:
    older, newer = await two_chats(home)
    body = await chat_page(home, f"/chat/past/{older}")
    assert bubbles(body)[1] == ("reply", "<p><strong>Older</strong> answer</p>")
    assert "Still open: you can go on with it." in body
    assert f'href="/chat/in/{older}"' in body
    assert "<textarea" not in body and "/chat/messages" not in body  # to read, not change (5.4)
    assert "Switch person" in body  # 3.3: one tap away, here too
    home.clock.advance(24 * HOUR)
    await home.sign_in()
    body = await chat_page(home, f"/chat/past/{older}")
    assert "This chat is over: it can be read, not added to." in body
    assert "/chat/in/" not in body
    assert bubbles(body)[0] == ("mine", LONG_QUESTION)


async def test_going_on_with_an_open_past_chat_opens_the_chat_in_it(home: Home) -> None:
    older, newer = await two_chats(home)
    body = await chat_page(home, f"/chat/in/{older}")
    assert f'data-conversation="{older}"' in body
    assert "And another" not in body
    home.clock.advance(MINUTE)
    await home.ask("Back to the older one", older)
    assert f'data-conversation="{older}"' in await chat_page(home)  # now the most recent
    # One that is over, or not one's own, is not gone on with: the chat as usual instead.
    home.clock.advance(25 * HOUR)
    await home.sign_in()
    response = await home.browser.get(f"/chat/in/{older}", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, f"/chat/past/{older}")
    response = await home.browser.get("/chat/in/made-up", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/chat")


async def test_another_childs_chat_is_not_found_whether_or_not_it_exists(home: Home) -> None:
    older, newer = await two_chats(home)
    cillian = home.another_browser()
    await home.sign_in(home.cillian, cillian)
    assert "No chats yet." in await chat_page(home, "/chat/past", cillian)
    for path in (f"/chat/past/{older}", "/chat/past/made-up", f"/chat/in/{older}"):
        response = await cillian.get(path, headers=AS_A_BROWSER)
        assert response.status_code in (303, 404), path
        if response.status_code == 303:
            assert response.headers["location"] == "/chat"
        assert "Older" not in response.text
    assert (await cillian.get(f"/chat/past/{older}")).status_code == 404
    assert (await cillian.get("/chat/past/made-up")).status_code == 404


async def test_a_withheld_answer_is_not_in_a_past_chat_either(home: Home) -> None:
    home.chat.flow._checks = RefuseEveryAnswer()
    home.standin.answer(CHAT_MODEL, "zebra words the check withholds")
    await home.ask("A question")
    body = await chat_page(home, f"/chat/past/{home.last['conversation']}")
    assert "zebra" not in body
    assert bubbles(body)[1] == ("reply", "<p>I can&#x27;t help with that one.</p>")
    listed = await chat_page(home, "/chat/past")
    assert "zebra" not in listed
    assert "2 messages" in listed  # the withheld answer is not counted either


async def test_past_chats_need_a_session(home: Home) -> None:
    await home.ask("A question")
    stranger = home.another_browser()
    for path in ("/chat/past", f"/chat/past/{home.last['conversation']}", "/chat/in/x"):
        response = await stranger.get(path, headers=AS_A_BROWSER)
        assert (response.status_code, response.headers["location"]) == (303, "/")


# --- The home screen (1.3 item 1, 3.3) -----------------------------------------------------------


async def test_the_pages_offer_the_web_app_and_its_icons(home: Home) -> None:
    body = await chat_page(home)
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in body
    assert '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">' in body
    assert '<meta name="theme-color" content="#2f6f9f">' in body
    manifest = await home.browser.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    described = manifest.json()
    assert described["display"] == "standalone"
    assert described["start_url"] == "/"
    assert described["scope"] == "/"
    for icon in described["icons"]:
        fetched = await home.browser.get(icon["src"])
        assert fetched.status_code == 200, icon
        assert fetched.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert fetched.headers["content-type"] == "image/png"
    assert {icon["sizes"] for icon in described["icons"]} == {"192x192", "512x512"}
    assert any(icon.get("purpose") == "maskable" for icon in described["icons"])
    touch = await home.browser.get("/static/apple-touch-icon.png")
    assert touch.content[:8] == b"\x89PNG\r\n\x1a\n"


# --- The system locked (M1-07; 4.5, 4.8) ---------------------------------------------------------


async def test_while_locked_the_pages_say_resting_and_a_message_is_answered_resting(
    home: Home,
) -> None:
    older, newer = await two_chats(home)
    secret = generate_unlock_secret()
    switching.turn_on(home.db, secret)  # "unlock at start" on: the chats are encrypted
    await home.stop()  # the lock state is read at start: locked
    await home.start()
    await home.sign_in()
    resting = "I'm resting right now — try again later"
    shown = "I&#39;m resting right now — try again later"  # as the page escapes it
    body = await chat_page(home)
    assert bubbles(body) == [("reply failed", shown)]
    assert "Hi Aoife!" not in body and "And another" not in body
    assert "<textarea" in body  # a message can still be sent (it is stored, 5.5)
    assert f'data-conversation="{newer}"' in body  # and goes on with the conversation
    body = await chat_page(home, "/chat/past")
    assert shown in body and "chat-entry" not in body and "No chats yet." not in body
    response = await home.browser.get(f"/chat/past/{older}", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/chat/past")
    response = await home.browser.get(f"/chat/in/{older}", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/chat")
    outcome = await home.ask("Are you there?", newer)  # as the page sends it
    assert (outcome["stage"], outcome["failure"], outcome["text"]) == ("failed", "resting", resting)
    # Unlocked by the parent: the chat is back, with the message sent while locked in it.
    home.chat.lock.unlock(secret)
    body = await chat_page(home)
    assert [b[1] for b in bubbles(body) if b[0] == "mine"][-2:] == ["And another", "Are you there?"]
    assert shown in body  # that message's failed answer, as any failed answer is shown
    assert f'href="/chat/past/{newer}"' in await chat_page(home, "/chat/past")
