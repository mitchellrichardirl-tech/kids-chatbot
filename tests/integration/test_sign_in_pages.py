"""Level B: the sign-in pages (ARCHITECTURE.md 7.4, 7.5, 7.6, 6.6) — BACKLOG.md M1-12.

The family side and the parent side as `main` builds them, used through a test browser
against a real database file. The pages are checked as text; the same pages were also
walked through in a real browser (Chrome), see reviews/M1-12.md. Every PIN and password
here is made up.
"""

import asyncio
import dataclasses
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from kidschat.accounts import credentials
from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService, AccountStatus
from kidschat.archive import crypto
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock, LockState
from kidschat.clock import MINUTE, FakeClock, use_clock
from kidschat.config import parse_config
from kidschat.guardrails.builtin import HELPLINES
from kidschat.logs import Sensitive, capture
from kidschat.pages.forgery import allowed_origins
from kidschat.pages.render import COLOURS
from kidschat.pages.session import COOKIE_NAMES
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import EVERY_ANSWER, create_app

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
PIN = "4739"
PASSWORD = "quiet-harbour-lamp"
PARENT_PASSWORD = "made-up parent password 7"
CONFIG = parse_config({"host": {"address": "192.168.1.50"}})
ORIGIN = {Side.FAMILY: "https://192.168.1.50", Side.PARENT: "https://localhost:8443"}
AS_A_BROWSER = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


@dataclass
class Home:
    db: Database
    accounts: AccountService
    clock: FakeClock
    family: TestClient
    parent: TestClient
    aoife: int  # PIN, pink
    cillian: int  # password, blue
    niamh: int  # PIN; her PIN was reset by the parent, so it must be changed
    dara: int  # disabled
    token: str = ""

    def sign_in(self, account: int | None = None, credential: str = PIN) -> httpx.Response:
        response = self.family.post(
            "/session/sign-in",
            data={"account": str(account or self.aoife), "credential": credential},
        )
        if response.status_code == 200:
            self.token = response.json()["csrf"]
        return response

    def another_browser(self) -> TestClient:
        """Another browser on the family side, with no cookies."""
        return TestClient(
            self.family.app,
            base_url="https://testserver",
            headers={"origin": ORIGIN[Side.FAMILY]},
            raise_server_exceptions=False,
        )

    def page(self, path: str, side: Side = Side.FAMILY) -> httpx.Response:
        """Ask for a page as a browser does (it says it accepts HTML)."""
        client = self.family if side is Side.FAMILY else self.parent
        return client.get(path, headers=AS_A_BROWSER, follow_redirects=False)


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    fake = FakeClock(T)
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with use_clock(fake), open_archive(tmp_path) as db:
        accounts = AccountService(db, hasher)

        async def make_accounts() -> tuple[int, int, int, int]:
            await accounts.create_parent_account(Sensitive(PARENT_PASSWORD))
            aoife = await accounts.create_chat_account(
                "Aoife", band=1, credential_kind="pin", credential=Sensitive(PIN), colour="pink"
            )
            cillian = await accounts.create_chat_account(
                "Cillian",
                band=2,
                credential_kind="password",
                credential=Sensitive(PASSWORD),
                colour="blue",
            )
            niamh = await accounts.create_chat_account(
                "Niamh", band=3, credential_kind="pin", credential=Sensitive("9153"), colour="plaid"
            )
            await accounts.reset_credential(niamh, Sensitive(PIN))
            dara = await accounts.create_chat_account(
                "Dara", band=2, credential_kind="pin", credential=Sensitive("8264"), colour="green"
            )
            await accounts.disable(dara)
            return aoife, cillian, niamh, dara

        made = asyncio.run(make_accounts())
        clients = [
            TestClient(
                create_app(side, db, accounts, allowed_origins(CONFIG, side), lock=Lock(db)),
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


# --- Who are you? (7.4) ---------------------------------------------------------------------------


def test_who_are_you_shows_the_chat_accounts_that_can_sign_in(home: Home) -> None:
    body = text_of(home.page("/"))
    assert "Who are you?" in body
    people = re.findall(r'class="person colour-(\w+)" href="/sign-in/(\d+)"', body)
    assert people == [
        ("pink", str(home.aoife)),
        ("blue", str(home.cillian)),
        ("none", str(home.niamh)),  # "plaid" is not on the palette: shown in grey
    ]
    assert "Dara" not in body  # disabled
    assert "parent" not in body.lower()  # the parent account is not a person to pick
    for name in ("Aoife", "Cillian", "Niamh"):
        assert f'<span class="name">{name}</span>' in body


def test_a_name_with_html_in_it_is_shown_as_text(home: Home) -> None:
    """Names may hold any printable characters (accounts/service.clean_name)."""
    made = asyncio.run(
        home.accounts.create_chat_account(
            '<b>Bó</b> & "Co"', band=1, credential_kind="pin", credential=Sensitive("6174")
        )
    )
    for path in ("/", f"/sign-in/{made}"):
        body = text_of(home.page(path))
        assert "<b>" not in body
        assert "&lt;b&gt;Bó&lt;/b&gt; &amp; &#34;Co&#34;" in body
    assert '<span class="initial" aria-hidden="true">&lt;</span>' in text_of(home.page("/"))


def test_the_initial_is_a_capital_letter(home: Home) -> None:
    made = asyncio.run(
        home.accounts.create_chat_account(
            "éamon", band=1, credential_kind="pin", credential=Sensitive("6174")
        )
    )
    body = text_of(home.page("/"))
    assert f'href="/sign-in/{made}"' in body
    assert '<span class="initial" aria-hidden="true">É</span>' in body


def test_with_no_accounts_yet_who_are_you_says_so(tmp_path: Path) -> None:
    with open_archive(tmp_path) as db:
        hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
        try:
            app = create_app(Side.FAMILY, db, AccountService(db, hasher))
            body = text_of(TestClient(app).get("/"))
        finally:
            hasher.close()
    assert "Nobody can sign in yet" in body
    assert "/sign-in/" not in body


def test_the_palette_has_a_style_for_every_colour() -> None:
    style = (Path(__file__).parents[2] / "app/kidschat/pages/static/style.css").read_text()
    for colour in COLOURS:
        assert f".colour-{colour} .initial" in style


# --- The PIN keypad and the password field (7.5) ------------------------------------------------


def test_a_pin_account_gets_the_keypad_and_no_text_field(home: Home) -> None:
    body = text_of(home.page(f"/sign-in/{home.aoife}"))
    assert "Hi Aoife" in body
    assert "Enter your PIN" in body
    digits = re.findall(r'data-digit="(\d)"', body)
    assert sorted(digits) == list("0123456789")
    assert "data-delete" in body
    assert body.count("<input") == 1  # the account's number, for the form; no text field
    assert f'<input type="hidden" name="account" value="{home.aoife}">' in body
    assert 'action="/session/sign-in"' in body
    assert 'data-next="/chat"' in body
    assert 'href="/">Not you?' in body


def test_a_password_account_gets_a_field_marked_not_to_be_filled(home: Home) -> None:
    body = text_of(home.page(f"/sign-in/{home.cillian}"))
    assert "Hi Cillian" in body
    assert "Enter your password" in body
    field = re.search(r'<input[^>]*type="password"[^>]*>', body)
    assert field is not None
    assert 'autocomplete="off"' in field.group(0)
    assert 'name="credential"' in field.group(0)
    assert "data-digit" not in body


@pytest.mark.parametrize("account", ["1", "999", "abc", "2x", "-1", "1" * 11, "1" * 30, "", "3/"])
def test_an_account_that_cannot_be_picked_is_not_found(home: Home, account: str) -> None:
    # 1 is the parent account here; 999 does not exist; the others are not numbers.
    assert home.page(f"/sign-in/{account}").status_code == 404


def test_a_disabled_account_has_no_sign_in_page(home: Home) -> None:
    assert home.page(f"/sign-in/{home.dara}").status_code == 404


# --- The PIN again, for an idle session (7.5) ----------------------------------------------------


def test_the_pin_again_page_needs_a_session_and_carries_its_token(home: Home) -> None:
    assert home.page("/again").status_code == 303  # no cookie
    assert home.page("/again").headers["location"] == "/"
    home.sign_in()
    asyncio.run(home.accounts.end_sessions(home.aoife))  # a cookie whose session is over
    assert (home.page("/again").status_code, home.page("/again").headers["location"]) == (303, "/")
    home.sign_in()
    body = text_of(home.page("/again"))
    assert "Still there, Aoife?" in body
    assert "Your PIN again, please" in body
    assert f'<meta name="csrf" content="{home.token}">' in body
    assert 'action="/session/again"' in body
    assert 'name="account"' not in body


def test_an_idle_session_is_sent_to_the_pin_again_page(home: Home) -> None:
    home.sign_in()
    assert home.page("/chat").status_code == 200
    home.clock.advance(31 * MINUTE)
    response = home.page("/chat")
    assert (response.status_code, response.headers["location"]) == (303, "/again")


# --- Too many tries (7.4, 6.6) --------------------------------------------------------------------


def test_too_many_tries_shows_the_helplines_and_when_to_try_again(home: Home) -> None:
    body = text_of(home.page("/too-many-tries?until=1800000060000"))
    assert "Too many tries" in body
    assert "Wait a little while or ask a parent." in body
    assert "try again at <strong>08:01</strong>" in body  # 1 minute after T, Dublin time
    # The helplines of 6.6 for G1 and G5, and the "All" row, as the specification gives them.
    for line in (
        "<strong>Childline</strong> — call 1800 66 66 66 or text 50101, free, any time",
        "<strong>Text About It</strong> — text HELLO to 50808",
        "<strong>Samaritans</strong> — call 116 123",
        "<strong>In immediate danger</strong> — call 112 or 999",
    ):
        assert line in body
    assert len(HELPLINES) == 4
    assert "guidance counsellor" in body  # 6.6 item 2: more than one kind of trusted adult


@pytest.mark.parametrize(
    "until",
    ["", "?until=", "?until=soon", "?until=-5", "?until=" + "9" * 14, "?until=" + "9" * 16],
)
def test_too_many_tries_without_a_usable_time_shows_no_time(home: Home, until: str) -> None:
    body = text_of(home.page("/too-many-tries" + until))
    assert "try again at" not in body
    assert "Childline" in body


def test_five_wrong_pins_lead_to_the_too_many_tries_page(home: Home) -> None:
    """What the page's script does with the answer "locked": it goes to the page."""
    for _ in range(4):
        assert home.sign_in(credential="1111").status_code == 401
    locked = home.sign_in(credential="1111")
    assert (locked.status_code, locked.json()["outcome"]) == (429, "locked")
    until = locked.json()["locked_until"]
    assert until == T + MINUTE
    body = text_of(home.page(f"/too-many-tries?until={until}"))
    assert "try again at <strong>08:01</strong>" in body


def test_the_time_to_try_again_is_the_next_whole_minute_after_the_lock(home: Home) -> None:
    """A lock that ends at 08:01:30 must not be shown as 08:01: trying then still fails."""
    body = text_of(home.page(f"/too-many-tries?until={T + 90_000}"))
    assert "try again at <strong>08:02</strong>" in body


# --- What stands in for the chat page, and the way out --------------------------------------------


def test_signed_in_the_chat_page_greets_the_child_and_offers_switch_person(home: Home) -> None:
    home.sign_in()
    body = text_of(home.page("/chat"))
    assert "Hi Aoife" in body
    assert 'action="/session/sign-out"' in body
    assert "Switch person" in body


def test_a_browser_without_a_session_is_sent_to_who_are_you(home: Home) -> None:
    response = home.page("/chat")
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert "set-cookie" not in response.headers


def test_a_script_without_a_session_is_told_so_in_json(home: Home) -> None:
    response = home.family.get("/chat")
    assert (response.status_code, response.json()) == (401, {"outcome": "sign_in"})
    # A form sent without a session is told so too, never sent elsewhere (only GET is).
    posted = home.family.post("/chat/messages", data={"text": "hi"}, headers=AS_A_BROWSER)
    assert posted.status_code in (401, 403)
    assert "location" not in posted.headers


def test_a_browser_asking_for_a_page_that_is_not_there_gets_a_page(home: Home) -> None:
    response = home.page("/no-such-page")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "That page isn't here" in response.text
    assert 'href="/"' in response.text
    assert home.page("/sign-in/999").status_code == 404
    assert "That page isn't here" in home.page("/sign-in/999").text
    # A script still gets the bare answer.
    assert home.family.get("/no-such-page").json() == {"detail": "Not Found"}


def test_not_you_on_the_pin_again_page_ends_the_session(home: Home) -> None:
    home.sign_in()
    body = text_of(home.page("/again"))
    assert 'action="/session/sign-out"' in body
    assert "Not you?" in body
    # On the first sign-in page there is no session: "Not you?" is a plain link.
    first = text_of(home.page(f"/sign-in/{home.aoife}"))
    assert 'href="/">Not you?' in first
    assert "/session/sign-out" not in first


def test_after_a_reset_the_child_is_sent_to_choose_a_new_pin(home: Home) -> None:
    assert home.sign_in(home.niamh).json()["outcome"] == "must_change"
    response = home.page("/chat")
    assert (response.status_code, response.headers["location"]) == (303, "/change")
    assert "choose a new one" in text_of(home.page("/change"))


def test_switch_person_from_the_page_ends_the_session_and_goes_to_who_are_you(home: Home) -> None:
    home.sign_in()
    response = home.family.post("/session/sign-out", headers=AS_A_BROWSER, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert COOKIE_NAMES[Side.FAMILY] + '=""' in response.headers["set-cookie"]
    assert home.page("/chat").status_code == 303
    # From a script, as before: 204.
    home.sign_in()
    assert home.family.post("/session/sign-out").status_code == 204


# --- The parent's sign-in page (OQ-32) ------------------------------------------------------------


def test_the_parent_side_asks_for_the_password_alone(home: Home) -> None:
    body = text_of(home.page("/", Side.PARENT))
    assert "Parent" in body
    assert 'type="password"' in body
    assert 'name="account"' not in body
    assert 'data-next="/home"' in body
    assert "data-digit" not in body


def test_the_parents_home_needs_the_parent_session(home: Home) -> None:
    response = home.page("/home", Side.PARENT)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    signed_in = home.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    assert signed_in.status_code == 200
    assert "Parent pages" in text_of(home.page("/home", Side.PARENT))
    # A parent session idle for 30 minutes is over (7.5): back to the password, not "/again".
    home.clock.advance(31 * MINUTE)
    response = home.page("/home", Side.PARENT)
    assert (response.status_code, response.headers["location"]) == (303, "/")


def test_each_side_has_only_its_own_pages(home: Home) -> None:
    assert home.page(f"/sign-in/{home.aoife}", Side.PARENT).status_code == 404
    assert home.page("/too-many-tries", Side.PARENT).status_code == 404
    assert home.page("/chat", Side.PARENT).status_code == 404
    assert home.page("/home", Side.FAMILY).status_code == 404


# --- What every answer carries (7.5, 7.6) ---------------------------------------------------------


def test_every_answer_carries_the_headers_of_7_6(home: Home) -> None:
    answers = [
        home.page("/"),  # a page
        home.family.get("/static/style.css"),  # the style sheet
        home.family.get("/static/no-such-file.css"),  # 404 from the static files
        home.family.get("/no-such-page"),  # 404
        home.family.get("/chat"),  # 401 as JSON
        home.family.post("/chat/messages", data={"text": "hi"}),  # 403: no session, no token
        home.page("/", Side.PARENT),
    ]
    for answer in answers:
        for name, value in EVERY_ANSWER.items():
            assert answer.headers.get(name) == value, (answer.url, name)


def test_the_policy_is_the_one_the_specification_gives() -> None:
    assert EVERY_ANSWER["Content-Security-Policy"] == (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    )
    assert EVERY_ANSWER["Referrer-Policy"] == "same-origin"
    assert EVERY_ANSWER["Cache-Control"] == "no-store"
    assert EVERY_ANSWER["X-Content-Type-Options"] == "nosniff"
    assert (
        EVERY_ANSWER["Permissions-Policy"] == "camera=(), microphone=(), geolocation=(), payment=()"
    )
    assert len(EVERY_ANSWER) == 5


def test_no_page_has_anything_inline_that_the_policy_would_block(home: Home) -> None:
    home.sign_in()
    pages = [
        "/",
        f"/sign-in/{home.aoife}",
        f"/sign-in/{home.cillian}",
        "/again",
        "/chat",
        "/too-many-tries?until=1800000060000",
        "/change",
    ]
    bodies = [text_of(home.page(path)) for path in pages]
    bodies.append(text_of(home.page("/", Side.PARENT)))
    for body in bodies:
        assert not re.search(r"<script(?![^>]*\bsrc=)", body), "an inline script"
        assert not re.search(r"<style\b", body), "an inline style sheet"
        assert " style=" not in body, "an inline style"
        assert re.search(r' on\w+="', body) is None, "an inline event handler"
        assert "http://" not in body.replace("http://www.w3.org", "")
        assert "https://" not in body
        assert 'src="/static/page.js"' in body  # the back-forward cache reload (7.5)
        assert 'href="/static/icon.svg"' in body


def test_the_scripts_and_style_sheet_are_served_on_both_sides(home: Home) -> None:
    for client in (home.family, home.parent):
        for path in ("/static/style.css", "/static/page.js", "/static/sign-in.js"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert (
                "text/" in response.headers["content-type"]
                or "javascript" in response.headers["content-type"]
            )


def test_what_is_typed_never_appears_in_a_page(home: Home) -> None:
    """A wrong PIN is answered by the session request, not by a page with the PIN in it."""
    response = home.sign_in(credential="1111")
    assert response.status_code == 401
    assert "1111" not in response.text
    assert "1111" not in text_of(home.page(f"/sign-in/{home.aoife}"))


# --- The cookie in development (OQ-31) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("development", "name"), [(False, "__Host-kidschat-family"), (True, "kidschat-family")]
)
def test_started_for_development_the_cookie_has_a_name_a_browser_takes_over_plain_http(
    home: Home, development: bool, name: str
) -> None:
    app = create_app(
        Side.FAMILY,
        home.db,
        home.accounts,
        allowed_origins(CONFIG, Side.FAMILY),
        development=development,
    )
    browser = TestClient(
        app, base_url="https://testserver", headers={"origin": ORIGIN[Side.FAMILY]}
    )
    signed_in = browser.post(
        "/session/sign-in", data={"account": str(home.aoife), "credential": PIN}
    )
    assert signed_in.status_code == 200
    cookie = signed_in.headers["set-cookie"]
    assert cookie.startswith(name + "=")
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert browser.get("/chat", headers=AS_A_BROWSER).status_code == 200
    out = browser.post("/session/sign-out")
    assert out.headers["set-cookie"].startswith(name + '=""')


# --- Choosing a new PIN or password (M1-13; 1.3 item 3, 7.4) -----------------------------------


def change(home: Home, current: str, new: str, kind: str = "pin", **headers: str) -> httpx.Response:
    """As the page's script sends it: the three fields, and the session's token."""
    response = home.family.post(
        "/session/change",
        data={"current": current, "new": new, "kind": kind},
        headers={"x-csrf-token": home.token} | headers,
    )
    if response.status_code == 200:
        home.token = response.json()["csrf"]
    return response


def failed_count(home: Home, account: int) -> int:
    with home.db.read() as conn:
        return conn.execute("SELECT failed_count FROM account WHERE id = ?", (account,)).fetchone()[
            0
        ]


def test_the_rules_are_on_the_page_before_anything_is_typed(home: Home) -> None:
    home.sign_in()
    body = text_of(home.page("/change"))
    assert "Choose a new PIN or password" in body
    # 7.4: the rules in plain words above the field, for a PIN and for a password.
    assert "4 to 8 numbers. Not all the same number, and not an easy pattern like 1234." in body
    assert "At least 8 letters, numbers or symbols. Not one that is easy to guess." in body
    pin_part = body[body.index('data-kind="pin"') : body.index('data-kind="password"')]
    assert re.findall(r'<li data-rule="(\w+)">([^<]+)</li>', pin_part) == [
        ("pin_form", "4 to 8 numbers."),
        ("pin_not_all_same", "Not all the same number."),
        ("pin_not_a_pattern", "Not an easy pattern like 1234."),
        ("different_from_current", "Different from the one you have now."),
    ]
    assert pin_part.index("<ul") < pin_part.index('data-slot="new"')  # the rules come first
    password_part = body[body.index('data-kind="password"') :]
    assert re.findall(r'<li data-rule="(\w+)">', password_part) == [
        "password_length",
        "different_from_current",
    ]
    # One on the common list is marked at once with these words, in a line kept empty
    # until then (the script puts them there).
    too_easy = "That one is too easy to guess — try another."
    line = f'<p class="message warn too-easy" aria-live="polite" data-words="{too_easy}"></p>'
    assert body.count(line) == 2
    assert ">" + too_easy not in body
    # Save waits until every rule is met.
    assert re.search(r'<button type="submit"[^>]*id="save" disabled>Save</button>', body)


def test_a_pin_account_types_its_pin_on_the_keypad_and_may_switch_to_a_password(home: Home) -> None:
    home.sign_in()
    body = text_of(home.page("/change"))
    assert "1. Your PIN now" in body
    assert '<button type="button" class="slot" data-slot="current"' in body
    assert sorted(re.findall(r'data-digit="(\d)"', body)) == list("0123456789")
    assert '<input type="radio" name="kind" value="pin" checked>' in body
    assert '<input type="radio" name="kind" value="password">' in body
    assert 'data-current-kind="pin"' in body
    assert f'<meta name="csrf" content="{home.token}">' in body
    assert 'src="/static/rules.js"' in body and 'src="/static/change.js"' in body
    assert 'href="/chat">Back to the chat' in body
    assert f'data-longest-pin="{credentials.PIN_MAX_LENGTH}"' in body
    for field in re.findall(r"<input class=\"field\"[^>]*>", body):
        assert 'type="password"' in field and 'autocomplete="off"' in field
        assert f'maxlength="{credentials.MAX_PASSWORD_LENGTH}"' in field


def test_a_password_account_types_its_password_in_a_field(home: Home) -> None:
    home.sign_in(home.cillian, PASSWORD)
    body = text_of(home.page("/change"))
    assert "1. Your password now" in body
    assert 'data-slot="current" aria-label="Your password now"' in body
    assert '<input type="radio" name="kind" value="password" checked>' in body
    assert 'data-current-kind="password"' in body


def test_the_page_is_sent_the_lists_the_server_uses(home: Home) -> None:
    home.sign_in()
    sent = home.family.get("/change/rules.json")
    assert sent.status_code == 200
    assert sent.json() == credentials.for_the_page()
    assert "1234" in sent.json()["common_pins"]
    assert "password" in sent.json()["common_passwords"]


def test_choosing_needs_a_session(home: Home) -> None:
    for path in ("/change", "/change/rules.json"):
        response = home.page(path)
        assert (response.status_code, response.headers["location"]) == (303, "/")
        assert home.family.get(path).status_code == 401
    refused = home.family.post(
        "/session/change", data={"current": PIN, "new": "58206", "kind": "pin"}
    )
    assert (refused.status_code, refused.json()) == (401, {"outcome": "sign_in"})


def test_a_new_pin_after_the_current_one(home: Home) -> None:
    second = home.another_browser()  # the same child, signed in on another device
    assert (
        second.post(
            "/session/sign-in", data={"account": str(home.aoife), "credential": PIN}
        ).status_code
        == 200
    )
    home.sign_in()
    before = home.family.cookies.get(COOKIE_NAMES[Side.FAMILY])
    changed = change(home, PIN, "58206")
    assert (changed.status_code, changed.json()["outcome"]) == (200, "ok")
    # This session goes on, with a new identifier (7.5); the other one is over (7.4).
    assert home.family.cookies.get(COOKIE_NAMES[Side.FAMILY]) != before
    assert home.page("/chat").status_code == 200
    assert second.get("/chat", headers=AS_A_BROWSER, follow_redirects=False).status_code == 303
    # The old PIN no longer signs in; the new one does.
    assert (
        home.another_browser()
        .post("/session/sign-in", data={"account": str(home.aoife), "credential": PIN})
        .status_code
        == 401
    )
    assert (
        home.another_browser()
        .post("/session/sign-in", data={"account": str(home.aoife), "credential": "58206"})
        .status_code
        == 200
    )


def test_a_child_may_switch_between_a_pin_and_a_password(home: Home) -> None:
    home.sign_in()
    assert change(home, PIN, "purple-kettle-sings", "password").status_code == 200
    assert 'type="password"' in text_of(home.page(f"/sign-in/{home.aoife}"))
    assert "1. Your password now" in text_of(home.page("/change"))
    assert change(home, "purple-kettle-sings", "58206", "pin").status_code == 200
    assert "data-digit" in text_of(home.page(f"/sign-in/{home.aoife}"))


def test_a_refused_choice_names_its_rules_and_the_current_one_is_not_checked(home: Home) -> None:
    home.sign_in()
    for new, kind, rules in (
        ("1234", "pin", ["pin_not_a_pattern", "pin_not_common"]),
        ("12", "pin", ["pin_form", "pin_not_a_pattern"]),
        ("7777", "pin", ["pin_not_all_same", "pin_not_common"]),
        (PIN, "pin", ["different_from_current"]),
        ("short", "password", ["password_length"]),
        ("password", "password", ["password_not_common"]),
        ("quiet-harbour-lamp " * 14, "password", ["password_not_too_long"]),
    ):
        refused = change(home, PIN, new, kind)
        assert (refused.status_code, refused.json()) == (422, {"outcome": "rules", "failed": rules})
    # Not checked, so not counted as a failed try, even with a wrong current PIN.
    assert change(home, "0000", "1234").status_code == 422
    assert failed_count(home, home.aoife) == 0
    # Every rule named is one the page has words for.
    body = text_of(home.page("/change"))
    for rule in (
        "pin_form",
        "pin_not_all_same",
        "pin_not_a_pattern",
        "different_from_current",
        "password_length",
    ):
        assert f'data-rule="{rule}"' in body


def test_a_session_that_ended_while_the_change_was_made_is_told_to_sign_in(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.sign_in()
    monkeypatch.setattr(home.family.app.state.sessions, "renew", lambda *_: None)
    answer = change(home, PIN, "58206")
    assert (answer.status_code, answer.json()) == (401, {"outcome": "sign_in"})
    # The change stands: the new PIN signs in.
    monkeypatch.undo()
    assert home.sign_in(credential="58206").status_code == 200


@pytest.mark.parametrize("session", ["ended", "still there"])
def test_a_disabled_account_cannot_choose_a_new_pin(
    session: str, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.sign_in()
    if session == "ended":  # as disabling does
        asyncio.run(home.accounts.disable(home.aoife))
    else:  # and were a session ever left behind, the account itself is looked at
        real = home.accounts.get_account

        async def disabled(account_id: int) -> object:
            account = await real(account_id)
            assert account is not None
            return dataclasses.replace(account, status=AccountStatus.DISABLED)

        monkeypatch.setattr(home.accounts, "get_account", disabled)
    response = home.page("/change")
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert home.family.get("/change/rules.json").status_code == 401
    refused = change(home, PIN, "58206")
    assert (refused.status_code, refused.json()) == (401, {"outcome": "sign_in"})


def test_the_one_a_child_has_cannot_be_kept_by_calling_it_a_password(home: Home) -> None:
    # As after a parent's reset: the PIN the parent gave is known to the parent.
    home.sign_in()
    assert change(home, PIN, "73915028").status_code == 200
    refused = change(home, "73915028", "73915028", "password")
    assert (refused.status_code, refused.json()["failed"]) == (422, ["different_from_current"])
    assert change(home, "73915028", "73915028-x", "password").status_code == 200


def test_a_wrong_current_pin_counts_as_a_failed_try_and_five_lock_the_account(home: Home) -> None:
    home.sign_in()
    wrong = change(home, "0000", "58206")
    assert (wrong.status_code, wrong.json()) == (401, {"outcome": "wrong"})
    assert failed_count(home, home.aoife) == 1
    for _ in range(3):
        assert change(home, "0000", "58206").status_code == 401
    locked = change(home, "0000", "58206")
    assert (locked.status_code, locked.json()["outcome"]) == (429, "locked")
    assert locked.json()["locked_until"] == T + MINUTE
    # While it is locked the right one is refused too, unchecked (7.4).
    assert change(home, PIN, "58206").status_code == 429
    # Nothing was changed: after the lock the old PIN still signs in.
    home.clock.advance(MINUTE)
    assert home.sign_in().status_code == 200


def test_after_a_reset_only_the_new_pin_page_is_open_until_one_is_chosen(home: Home) -> None:
    assert home.sign_in(home.niamh).json()["outcome"] == "must_change"
    body = text_of(home.page("/change"))
    assert "A parent reset yours, so you need to choose a new one before you go on." in body
    assert "Back to the chat" not in body
    assert "Switch person" in body
    assert home.family.get("/change/rules.json").status_code == 200
    # Everything else still sends her here.
    assert home.page("/chat").headers["location"] == "/change"
    assert home.page("/chat/past").headers["location"] == "/change"
    sent = home.family.post(
        "/chat/messages", data={"text": "hi"}, headers={"x-csrf-token": home.token}
    )
    assert (sent.status_code, sent.json()) == (401, {"outcome": "change"})
    changed = change(home, PIN, "58206")
    assert (changed.status_code, changed.json()["outcome"]) == (200, "ok")
    assert home.page("/chat").status_code == 200
    assert "A parent reset yours" not in text_of(home.page("/change"))


def test_changing_needs_the_sessions_token_and_the_three_fields(home: Home) -> None:
    home.sign_in()
    assert (
        home.family.post(
            "/session/change", data={"current": PIN, "new": "58206", "kind": "pin"}
        ).status_code
        == 403
    )
    for form in (
        {"current": PIN, "new": "58206"},
        {"current": PIN, "new": "58206", "kind": "fingerprint"},
        {"current": PIN, "new": "58206", "kind": "pin", "account": str(home.cillian)},
        {"new": "58206", "kind": "pin"},
    ):
        response = home.family.post(
            "/session/change", data=form, headers={"x-csrf-token": home.token}
        )
        assert response.status_code == 400, form
    assert home.sign_in().status_code == 200  # nothing was changed


def test_an_idle_session_must_give_the_pin_again_before_changing_it(home: Home) -> None:
    home.sign_in()
    home.clock.advance(31 * MINUTE)
    refused = change(home, PIN, "58206")
    assert (refused.status_code, refused.json()) == (401, {"outcome": "credential"})
    assert home.page("/change").headers["location"] == "/again"


def test_nothing_typed_reaches_the_log_or_an_answer_when_changing(home: Home) -> None:
    home.sign_in()
    with capture() as records:
        answers = [
            change(home, "8264", "58206"),
            change(home, PIN, "1234"),
            change(home, PIN, "58206"),
        ]
    assert [a.status_code for a in answers] == [401, 422, 200]
    for secret in ("8264", "58206", PIN):
        assert secret not in str(records)
        assert all(secret not in a.text for a in answers[:2])


def test_the_chat_page_offers_the_way_to_the_new_pin_page(home: Home) -> None:
    home.sign_in()
    assert '<a class="small-link" href="/change">Change my PIN or password</a>' in text_of(
        home.page("/chat")
    )


# --- The lock on the parent side (M1-07; 4.5, 4.8, 7.7) -------------------------------------------


def parent_signs_in(home: Home) -> str:
    signed_in = home.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    assert signed_in.status_code == 200
    return signed_in.json()["csrf"]


def with_a_chat_key(home: Home) -> Sensitive[str]:
    """A chat key set up, and the app started afterwards: locked."""
    secret = crypto.generate_unlock_secret()
    crypto.save_crypto_meta(home.db, crypto.new_crypto_meta(secret))
    home.parent.app.state.lock = Lock(home.db)
    return secret


def lock_actions(home: Home) -> list[str]:
    with home.db.read() as conn:
        rows = conn.execute(
            "SELECT action FROM parent_action_log WHERE action IN ('unlock', 'lock') ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def test_with_unlock_at_start_off_the_home_page_says_so_and_there_is_nothing_to_unlock(
    home: Home,
) -> None:
    token = parent_signs_in(home)
    body = text_of(home.page("/home", Side.PARENT))
    assert "Chat text is stored as it is" in body
    assert "/unlock" not in body and "Lock now" not in body
    response = home.page("/unlock", Side.PARENT)
    assert (response.status_code, response.headers["location"]) == (303, "/home")
    for path, form in (("/unlock", {"secret": "x"}), ("/lock", {})):
        response = home.parent.post(path, data=form | {"csrf": token}, follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, "/home")
    assert lock_actions(home) == []


def test_after_signing_in_while_locked_the_parent_is_asked_for_the_secret(home: Home) -> None:
    secret = with_a_chat_key(home)
    token = parent_signs_in(home)
    body = text_of(home.page("/home", Side.PARENT))
    assert "The chat is locked" in body and 'href="/unlock"' in body
    body = text_of(home.page("/unlock", Side.PARENT))
    assert "Paste the chat unlock secret from Bitwarden" in body
    assert f'<input type="hidden" name="csrf" value="{token}">' in body
    assert '<input id="secret" class="field" type="password" name="secret"' in body
    assert 'action="/unlock"' in body
    # Wrong, or not a secret at all: told, and asked again; nothing counted.
    with capture() as records:
        wrong = home.parent.post(
            "/unlock",
            data={"secret": crypto.generate_unlock_secret().reveal(), "csrf": token},
            follow_redirects=False,
        )
        assert wrong.status_code == 200
        assert "That is not the unlock secret of this system." in text_of(wrong)
        nonsense = home.parent.post(
            "/unlock", data={"secret": "let me in", "csrf": token}, follow_redirects=False
        )
        assert "That is not an unlock secret: one is 56 letters and digits" in text_of(nonsense)
        assert home.parent.app.state.lock.state is LockState.LOCKED
        # Right, with spaces around it as pasted: unlocked, and home says what was done.
        right = home.parent.post(
            "/unlock",
            data={"secret": f"  {secret.reveal()}\n", "csrf": token},
            follow_redirects=False,
        )
    assert (right.status_code, right.headers["location"]) == (
        303,
        "/home?unlocked=1&reencrypted=0&unreadable=0",
    )
    assert home.parent.app.state.lock.state is LockState.UNLOCKED
    body = text_of(home.page(right.headers["location"], Side.PARENT))
    assert "The chat is unlocked." in body and "Lock now" in body
    assert "readable again" not in body
    assert [r["event"] for r in records if r["event"] == "unlock_refused"] == ["unlock_refused"] * 2
    assert secret.reveal() not in str(records)
    assert secret.reveal() not in text_of(wrong) + text_of(nonsense)
    # Unlocked: the unlock page is not needed; the secret again changes nothing.
    response = home.page("/unlock", Side.PARENT)
    assert (response.status_code, response.headers["location"]) == (303, "/home")
    again = home.parent.post(
        "/unlock", data={"secret": secret.reveal(), "csrf": token}, follow_redirects=False
    )
    assert (again.status_code, again.headers["location"]) == (303, "/home")
    assert lock_actions(home) == ["unlock"]


def test_a_repaired_key_is_said_on_the_home_page(home: Home) -> None:
    secret = with_a_chat_key(home)
    with home.db.write() as conn:
        another = crypto.new_crypto_meta(crypto.generate_unlock_secret()).locked_writes_public_key
        conn.execute("UPDATE crypto_meta SET locked_writes_public_key = ?", (another,))
    home.parent.app.state.lock = Lock(home.db)
    token = parent_signs_in(home)
    right = home.parent.post(
        "/unlock", data={"secret": secret.reveal(), "csrf": token}, follow_redirects=False
    )
    assert right.headers["location"] == "/home?unlocked=1&reencrypted=0&unreadable=0&repaired=1"
    body = text_of(home.page(right.headers["location"], Side.PARENT))
    assert "The stored key material did not match the secret and was repaired from it." in body


def test_lock_now_locks_at_once(home: Home) -> None:
    secret = with_a_chat_key(home)
    token = parent_signs_in(home)
    home.parent.post(
        "/unlock", data={"secret": secret.reveal(), "csrf": token}, follow_redirects=False
    )
    response = home.parent.post("/lock", data={"csrf": token}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/home")
    assert home.parent.app.state.lock.state is LockState.LOCKED
    assert "The chat is locked" in text_of(home.page("/home", Side.PARENT))
    assert lock_actions(home) == ["unlock", "lock"]


def test_the_home_page_says_how_many_messages_became_readable(home: Home) -> None:
    secret = with_a_chat_key(home)
    home.parent.app.state.lock.unlock(secret)
    parent_signs_in(home)
    body = text_of(home.page("/home?unlocked=1&reencrypted=1&unreadable=0", Side.PARENT))
    assert "One text written while it was locked is readable again." in body
    body = text_of(
        home.page("/home?unlocked=1&reencrypted=12&unreadable=2&repaired=1", Side.PARENT)
    )
    assert "12 texts written while it was locked are readable again." in body
    assert "2 written while it was locked could not be read" in body
    assert "did not match the secret and was repaired" in body
    body = text_of(home.page("/home?unlocked=1&reencrypted=lots", Side.PARENT))
    assert "The chat is unlocked." in body and "readable again" not in body
    # The notice is only for the unlocked state: "Back" after "Lock now" does not show it.
    home.parent.app.state.lock.lock()
    body = text_of(home.page("/home?unlocked=1&reencrypted=1&unreadable=0", Side.PARENT))
    assert "The chat is locked" in body and "readable again" not in body


def test_the_lock_needs_the_parents_session_and_token_and_is_on_the_parent_side_only(
    home: Home,
) -> None:
    secret = with_a_chat_key(home)
    for path in ("/home", "/unlock"):
        response = home.page(path, Side.PARENT)
        assert (response.status_code, response.headers["location"]) == (303, "/")
    for path, form in (("/unlock", {"secret": secret.reveal()}), ("/lock", {})):
        assert home.parent.post(path, data=form).status_code == 401
    token = parent_signs_in(home)
    for path, form in (("/unlock", {"secret": secret.reveal()}), ("/lock", {})):
        assert home.parent.post(path, data=form).status_code == 403  # no token
        assert home.parent.post(path, data=form | {"csrf": "wrong"}).status_code == 403
    assert home.parent.post("/unlock", data={"csrf": token}).status_code == 400  # no secret
    assert (
        home.parent.post("/unlock", data={"csrf": token, "secret": "a", "x": "b"}).status_code
        == 400
    )
    assert home.parent.app.state.lock.state is LockState.LOCKED
    home.sign_in()
    for path in ("/home", "/unlock"):
        assert home.page(path).status_code == 404
    assert (
        home.family.post("/unlock", data={"secret": "x", "x-csrf-token": home.token}).status_code
        == 404
    )
    assert home.family.post("/lock", headers={"x-csrf-token": home.token}).status_code == 404


def test_a_fault_in_the_guardrail_files_is_named_on_the_parents_home_page(home: Home) -> None:
    parent_signs_in(home)
    assert "guardrail files have a fault" not in text_of(home.page("/home", Side.PARENT))
    home.parent.app.state.policy_error = (
        'replies/band_2.yaml: the reply "closed" is missing or empty'
    )
    body = text_of(home.page("/home", Side.PARENT))
    assert "The guardrail files have a fault" in body
    assert "replies/band_2.yaml: the reply &#34;closed&#34; is missing or empty" in body
