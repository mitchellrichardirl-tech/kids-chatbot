"""Level B: change my PIN or password (ARCHITECTURE.md 7.4, 7.5, 1.3 item 3) — BACKLOG.md
M1-13.

The family side through a signed-in browser, against a real database file and real
Argon2id (with the cheap parameters that only tests use). The page is checked as text;
that its script judges a PIN or password exactly as the server does is shown in
tests/unit/test_rules_agree.py; the page was also walked through in a real browser
(Chrome), see reviews/M1-13.md. Every PIN and password here is made up.
"""

import re

import httpx
import pytest

from kidschat.accounts import credentials
from kidschat.clock import MINUTE
from kidschat.logs import Sensitive, capture
from kidschat.pages.forgery import TOKEN_HEADER
from kidschat.sides import Side
from kidschat.web import create_app
from tests.integration.homes import AS_A_BROWSER, ORIGIN, PIN, Home

pytestmark = pytest.mark.integration

NEW_PIN = "8264"
NEW_PASSWORD = "quiet-harbour-lamp"


async def change(
    home: Home,
    new: str = NEW_PIN,
    kind: str = "pin",
    current: str = PIN,
    browser: httpx.AsyncClient | None = None,
    token: str | None = None,
) -> httpx.Response:
    response = await (browser or home.browser).post(
        "/session/change",
        data={"current": current, "new": new, "kind": kind},
        headers={TOKEN_HEADER: home.token if token is None else token},
    )
    if response.status_code == 200 and browser is None:
        home.token = response.json()["csrf"]
    return response


async def page_of(
    home: Home, path: str = "/change", browser: httpx.AsyncClient | None = None
) -> str:
    response = await (browser or home.browser).get(path, headers=AS_A_BROWSER)
    assert response.status_code == 200, response.status_code
    return response.text


async def can_sign_in(home: Home, credential: str, account: int | None = None) -> bool:
    response = await home.another_browser().post(
        "/session/sign-in",
        data={"account": str(account or home.aoife), "credential": credential},
    )
    return response.status_code == 200


# --- The page (7.4: the rules shown before typing) ---------------------------------------------


async def test_the_page_asks_for_the_current_pin_then_shows_the_rules_of_both_kinds(
    home: Home,
) -> None:
    body = await page_of(home)
    assert "Change my PIN or password" in body
    assert "First, the PIN you have now" in body
    assert 'data-current-kind="pin"' in body
    assert f'<meta name="csrf" content="{home.token}">' in body
    assert 'href="/chat">Not now</a>' in body
    assert "Switch person" not in body  # one way out here; that one is on the chat page
    # Every rule of both kinds is on the page, in the server's own words (one source).
    too_easy = "That one is too easy to guess — try another."
    lines = {
        "pin": [
            ("pin_form", "", "4 to 8 numbers."),
            ("pin_not_all_same", "", "Not all the same number."),
            ("pin_not_a_pattern", "", "Not an easy pattern like 1234."),
            ("pin_not_common", ' class="warning" hidden', too_easy),
            ("different_from_current", "", "Different from the one you have now."),
        ],
        "password": [
            ("password_length", "", "At least 8 letters, numbers or symbols."),
            # Stated before typing as a line to tick, and said in red when it is broken.
            ("password_not_common", "", "Not one that is easy to guess."),
            ("password_not_common", ' class="warning" hidden', too_easy),
            # Not a rule to read beforehand (the field stops at 256), but one with a name.
            ("password_not_too_long", ' class="warning" hidden', "No more than 256 characters."),
            ("different_from_current", "", "Different from the one you have now."),
        ],
    }
    for kind in ("pin", "password"):
        panel = re.search(rf'<div class="new-one" data-kind="{kind}".*?</ul>', body, flags=re.S)
        assert panel is not None
        shown = re.findall(r'<li data-rule="(\w+)"([^>]*)>([^<]*)</li>', panel.group(0))
        assert shown == lines[kind]
        in_the_servers_words = {rule.message for rule in credentials.rules_for(kind)}
        assert in_the_servers_words <= {words for _, _, words in shown}
    # The keypads (one for the current PIN, one for the new): every key, and what each does.
    for digit in "0123456789":
        key = f'<button type="button" class="key" data-digit="{digit}">{digit}</button>'
        assert body.count(key) == 2
    assert body.count('class="key key-delete" data-delete aria-label="Delete the last number"') == 2
    assert '<button type="button" class="key key-go" data-go>Next</button>' in body
    assert '<button type="button" class="key key-go" data-go>Save</button>' in body
    assert '<button type="button" class="button primary" data-go>Save</button>' in body
    assert '<label class="visually-hidden" for="new">Your new password</label>' in body
    assert "<noscript>" in body
    # The new one defaults to the kind the child has now; the other can be chosen (1.3 item 3).
    assert '<input type="radio" name="kind" value="pin" checked>' in body
    assert '<input type="radio" name="kind" value="password">' in body
    # Each list of rules is also named, for a screen reader, by the one sentence of 7.4.
    for kind in ("pin", "password"):
        named = (
            f'<ul class="rules" aria-live="polite" aria-label="{credentials.summary_for(kind)}">'
        )
        assert body.count(named) == 1
    # What the script relies on, and what keeps a password from being shown or remembered.
    assert '<span class="name">Aoife</span>' in body
    assert '<form id="change" class="sign-in change" method="post" action="/session/change"' in body
    assert 'data-next="/chat" data-current-kind="pin" autocomplete="off">' in body
    assert '<input id="new" class="field" type="password" autocomplete="off"' in body
    assert '<p class="message" id="message" role="alert"></p>' in body
    assert body.count('<div class="pin-entry" data-entry=') == 2  # the current one, the new one
    # Until the script shows them: the second step, and the rules of the other kind.
    assert '<section id="step-current" class="step">' in body
    assert '<section id="step-new" class="step" hidden>' in body
    assert '<div class="new-one" data-kind="pin">' in body
    assert '<div class="new-one" data-kind="password" hidden>' in body
    for script in ("/static/rules.js", "/static/change.js"):
        assert f'<script src="{script}" defer></script>' in body
        assert (await home.browser.get(script)).status_code == 200
    assert body.index("/static/rules.js") < body.index("/static/change.js")  # change.js uses it
    assert 'maxlength="256"' in body


async def test_the_page_has_nothing_inline(home: Home) -> None:
    body = await page_of(home)
    assert not re.search(r"<script(?![^>]*\bsrc=)", body)
    assert not re.search(r"<style\b", body)
    assert " style=" not in body
    assert re.search(r' on\w+="', body) is None


async def test_an_account_with_a_password_is_asked_for_it_in_a_field(home: Home) -> None:
    assert (await change(home, NEW_PASSWORD, "password")).status_code == 200
    body = await page_of(home)
    assert "First, the password you have now" in body
    assert re.search(r'<input id="current"[^>]*type="password"[^>]*autocomplete="off"', body)
    assert '<input type="radio" name="kind" value="password" checked>' in body
    assert 'data-entry="current"' not in body  # no keypad for the current one


async def test_the_chat_page_leads_to_the_change_page(home: Home) -> None:
    chat = await page_of(home, "/chat")
    assert '<a href="/change">Change my PIN</a>' in chat
    await change(home, NEW_PASSWORD, "password")
    assert '<a href="/change">Change my password</a>' in await page_of(home, "/chat")


async def test_the_page_needs_a_session(home: Home) -> None:
    response = await home.another_browser().get("/change", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    home.clock.advance(31 * MINUTE)
    response = await home.browser.get("/change", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/again")


async def test_the_page_is_not_for_an_account_disabled_at_that_very_moment(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disabled between the two steps of the check: after the session was found."""
    real = home.accounts.get_account

    async def disabled_just_now(account_id: int) -> object:
        with home.db.write() as conn:
            conn.execute("UPDATE account SET status = 'disabled' WHERE id = ?", (account_id,))
        return await real(account_id)

    monkeypatch.setattr(home.accounts, "get_account", disabled_just_now)
    response = await home.browser.get("/change", headers=AS_A_BROWSER)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    with home.db.write() as conn:
        conn.execute("UPDATE account SET status = 'active' WHERE id = ?", (home.aoife,))
    assert (await change(home)).status_code == 401
    monkeypatch.undo()
    with home.db.write() as conn:
        conn.execute("UPDATE account SET status = 'active' WHERE id = ?", (home.aoife,))
    assert await can_sign_in(home, PIN)  # and nothing was changed


async def test_trying_to_change_counts_as_using_the_app(home: Home) -> None:
    """7.5: half an hour without activity asks for the PIN again; this is activity."""
    home.clock.advance(20 * MINUTE)
    assert (await change(home, "1234")).status_code == 422  # refused, but the child is here
    home.clock.advance(20 * MINUTE)
    assert (await home.browser.get("/chat", headers=AS_A_BROWSER)).status_code == 200


# --- The lists the page checks against are the server's own (7.4) --------------------------------


async def test_the_lists_the_page_fetches_are_the_files_the_server_reads(home: Home) -> None:
    for name, path in (
        ("common-pins.txt", credentials.COMMON_PINS_FILE),
        ("common-passwords.txt", credentials.COMMON_PASSWORDS_FILE),
    ):
        fetched = await home.browser.get(f"/lists/{name}")
        assert fetched.status_code == 200
        assert fetched.content == path.read_bytes()
        assert fetched.headers["content-type"].startswith("text/plain")
    assert (await home.browser.get("/lists/")).status_code == 404
    assert (await home.browser.get("/lists/../credentials.py")).status_code == 404
    # The parent's side has them as well: its pages will choose PINs for the children (M1-16).
    parent = create_app(Side.PARENT, home.db, home.accounts, frozenset({ORIGIN}))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=parent), base_url="https://testserver"
    ) as browser:
        assert (await browser.get("/lists/common-pins.txt")).status_code == 200


# --- Changing (7.4, 7.5) -------------------------------------------------------------------------


async def test_a_new_pin_takes_the_place_of_the_old_one(home: Home) -> None:
    old_cookie = dict(home.browser.cookies)
    old_token = home.token
    response = await change(home)
    assert response.status_code == 200
    assert response.json()["outcome"] == "ok"
    assert await can_sign_in(home, NEW_PIN)
    assert not await can_sign_in(home, PIN)
    # This browser stays signed in, with a new identifier and token (7.5).
    assert dict(home.browser.cookies) != old_cookie
    assert home.token != old_token
    assert (await home.browser.get("/chat", headers=AS_A_BROWSER)).status_code == 200
    stale = home.another_browser()
    stale.cookies.update(old_cookie)
    assert (await stale.get("/chat")).status_code == 401


async def test_the_child_may_switch_between_a_pin_and_a_password(home: Home) -> None:
    assert (await change(home, NEW_PASSWORD, "password")).status_code == 200
    assert await can_sign_in(home, NEW_PASSWORD)
    assert "Enter your password" in await page_of(home, f"/sign-in/{home.aoife}")
    assert (await change(home, NEW_PIN, "pin", current=NEW_PASSWORD)).status_code == 200
    assert await can_sign_in(home, NEW_PIN)
    assert "Enter your PIN" in await page_of(home, f"/sign-in/{home.aoife}")


async def test_the_accounts_other_sessions_are_ended(home: Home) -> None:
    tablet = home.another_browser()
    await home.sign_in(home.aoife, tablet)
    cillian = home.another_browser()
    await home.sign_in(home.cillian, cillian)
    assert (await tablet.get("/chat")).status_code == 200
    assert (await change(home)).status_code == 200
    assert (await tablet.get("/chat")).status_code == 401  # Aoife's other device
    assert (await cillian.get("/chat")).status_code == 200  # someone else's is untouched
    assert (await home.browser.get("/chat")).status_code == 200


async def test_a_session_ended_while_the_pin_was_checked_is_not_given_a_new_cookie(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signed out on another tab in that moment, say: the change stands, the session does not."""
    monkeypatch.setattr(home.app.state.sessions, "renew", lambda *_: None)
    response = await change(home)
    assert (response.status_code, response.json()) == (401, {"outcome": "sign_in"})
    assert "set-cookie" not in response.headers
    assert await can_sign_in(home, NEW_PIN)


async def test_a_wrong_current_pin_changes_nothing_and_counts_as_a_failed_sign_in(
    home: Home,
) -> None:
    for _ in range(4):
        response = await change(home, current="1111")
        assert (response.status_code, response.json()) == (401, {"outcome": "wrong"})
    locked = await change(home, current="1111")  # the fifth: locked, as for sign-in (7.4)
    assert (locked.status_code, locked.json()["outcome"]) == (429, "locked")
    assert locked.json()["locked_until"] == home.clock.now_ms() + MINUTE
    home.clock.advance(2 * MINUTE)
    assert await can_sign_in(home, PIN)  # the old one still stands
    assert not await can_sign_in(home, NEW_PIN)


@pytest.mark.parametrize(
    ("new", "kind", "rules"),
    [
        ("1234", "pin", ["pin_not_a_pattern", "pin_not_common"]),
        ("7777", "pin", ["pin_not_all_same", "pin_not_common"]),
        ("12", "pin", ["pin_form", "pin_not_a_pattern"]),
        (PIN, "pin", ["different_from_current"]),
        ("short", "password", ["password_length"]),
        ("password", "password", ["password_not_common"]),
        (PIN, "password", ["password_length", "different_from_current"]),  # whatever the kind
    ],
)
async def test_a_new_one_that_breaks_a_rule_is_refused_by_name(
    home: Home, new: str, kind: str, rules: list[str]
) -> None:
    response = await change(home, new, kind)
    assert response.status_code == 422
    assert response.json() == {"outcome": "rejected", "rules": rules}
    assert await can_sign_in(home, PIN)


async def test_a_refused_new_one_is_not_a_failed_sign_in(home: Home) -> None:
    """The rules are looked at first; the current one is not checked, so nothing is counted."""
    for _ in range(6):
        assert (await change(home, "1234", current="1111")).status_code == 422
    assert (await change(home)).status_code == 200


@pytest.mark.parametrize(
    ("form", "status"),
    [
        ({"current": PIN, "new": NEW_PIN}, 400),
        ({"current": PIN, "new": NEW_PIN, "kind": "fingerprint"}, 400),
        ({"current": PIN, "new": NEW_PIN, "kind": "pin", "account": "3"}, 400),
        ({"new": NEW_PIN, "kind": "pin"}, 400),
    ],
)
async def test_a_change_with_the_wrong_fields_is_refused(
    home: Home, form: dict, status: int
) -> None:
    response = await home.browser.post(
        "/session/change", data=form, headers={TOKEN_HEADER: home.token}
    )
    assert response.status_code == status
    assert await can_sign_in(home, PIN)


async def test_changing_needs_the_session_and_its_token(home: Home) -> None:
    form = {"current": PIN, "new": NEW_PIN, "kind": "pin"}
    assert (await home.browser.post("/session/change", data=form)).status_code == 403
    assert (await change(home, token="made-up")).status_code == 403
    stranger = await home.another_browser().post(
        "/session/change", data=form, headers={TOKEN_HEADER: home.token}
    )
    assert stranger.status_code == 401
    elsewhere = await home.browser.post(
        "/session/change",
        data=form,
        headers={TOKEN_HEADER: home.token, "origin": "https://elsewhere.example"},
    )
    assert elsewhere.status_code == 403
    assert await can_sign_in(home, PIN)


async def test_the_parent_side_has_no_such_request_or_page(home: Home) -> None:
    parent = create_app(Side.PARENT, home.db, home.accounts, frozenset({ORIGIN}))
    browser = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=parent), base_url="https://testserver"
    )
    form = {"current": PIN, "new": NEW_PIN, "kind": "pin"}
    assert (
        await browser.post("/session/change", data=form, headers={"origin": ORIGIN})
    ).status_code == 404
    assert (await browser.get("/change", headers=AS_A_BROWSER)).status_code == 404


async def test_nothing_typed_reaches_the_log_or_an_answer(home: Home) -> None:
    with capture() as records:
        wrong = await change(home, current="9911")
        refused = await change(home, "1234")
        done = await change(home, NEW_PASSWORD, "password")
    for secret in (PIN, "9911", NEW_PASSWORD):
        assert secret not in str(records)
        for response in (wrong, refused, done):
            assert secret not in response.text


# --- After a parent reset: a new one must be chosen first (7.4) -----------------------------------


async def test_after_a_reset_the_child_can_reach_only_the_change_page_until_it_is_done(
    home: Home,
) -> None:
    await home.accounts.reset_credential(home.aoife, Sensitive("5917"))
    browser = home.another_browser()
    signed_in = await browser.post(
        "/session/sign-in", data={"account": str(home.aoife), "credential": "5917"}
    )
    assert signed_in.json()["outcome"] == "must_change"
    token = signed_in.json()["csrf"]
    for path in ("/chat", "/chat/past", "/chat/new"):
        response = await browser.get(path, headers=AS_A_BROWSER)
        assert (response.status_code, response.headers["location"]) == (303, "/change")
    sent = await browser.post("/chat/messages", data={"text": "hi"}, headers={TOKEN_HEADER: token})
    assert (sent.status_code, sent.json()) == (401, {"outcome": "change"})
    body = await page_of(home, browser=browser)
    assert "Choose a new PIN or password" in body
    assert "A parent reset yours. Choose a new one before you go on." in body
    assert "Not now" not in body  # there is no putting it off
    assert "Switch person" in body
    # The temporary one is the current one; it cannot be kept.
    kept = await change(home, "5917", current="5917", browser=browser, token=token)
    assert kept.json() == {"outcome": "rejected", "rules": ["different_from_current"]}
    renamed = await change(home, "5917", "password", current="5917", browser=browser, token=token)
    assert renamed.json()["rules"] == ["password_length", "different_from_current"]
    done = await change(home, NEW_PIN, current="5917", browser=browser, token=token)
    assert done.status_code == 200
    assert (await browser.get("/chat", headers=AS_A_BROWSER)).status_code == 200
    assert await can_sign_in(home, NEW_PIN)
    assert not await can_sign_in(home, "5917")
