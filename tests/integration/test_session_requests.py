"""Level B: sessions as a browser meets them (ARCHITECTURE.md 7.5) — part 2 of M1-06.

The app of each side is built as `main` builds it and is used through a test browser,
against a real database file and real Argon2id (with the cheap parameters that only
tests use) and with a fake clock. Two made-up routes, /page and /poll, stand for the
pages to come: they use the check that every later route will use.
Every PIN and password here is made up.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService, SignInOutcome, SignInResult
from kidschat.archive.db import Database
from kidschat.clock import DAY, HOUR, MINUTE, FakeClock, use_clock
from kidschat.config import parse_config
from kidschat.logs import Sensitive, capture
from kidschat.pages import forms as forms_module
from kidschat.pages.forgery import TOKEN_HEADER, allowed_origins, csrf_token
from kidschat.pages.session import COOKIE_NAMES, SignedIn, signed_in, signed_in_polling
from kidschat.sides import Side
from kidschat.startup import open_archive
from kidschat.web import create_app

pytestmark = pytest.mark.integration

T = 1_800_000_000_000
PIN, WRONG_PIN = "4739", "8264"
PASSWORD = "quiet-harbour-lamp"
PARENT_PASSWORD = "made-up parent password 7"
FAMILY_COOKIE, PARENT_COOKIE = COOKIE_NAMES[Side.FAMILY], COOKIE_NAMES[Side.PARENT]
CONFIG = parse_config({"host": {"address": "192.168.1.50", "local_name": "chat.home.arpa"}})
ORIGIN = {Side.FAMILY: "https://192.168.1.50", Side.PARENT: "https://localhost:8443"}
TABLET = (
    "Mozilla/5.0 (Linux; Android 13; SM-X200) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class House:
    db: Database
    accounts: AccountService
    clock: FakeClock
    family: TestClient
    parent: TestClient
    parent_id: int
    aoife: int  # signs in with PIN
    cillian: int  # signs in with PASSWORD
    niamh: int  # her PIN was reset by the parent: it must be changed
    token: str = ""  # the CSRF token of the family browser's session, as a page would hold it

    def browser(self, side: Side = Side.FAMILY) -> TestClient:
        """Another browser, with no cookies, on the same side."""
        app = (self.family if side is Side.FAMILY else self.parent).app
        return TestClient(
            app,
            base_url="https://testserver",
            headers={"origin": ORIGIN[side]},
            raise_server_exceptions=False,
        )

    def _keep_token(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 200:
            self.token = response.json()["csrf"]
        return response

    def sign_in(self, account_id: int | None = None, credential: str = PIN) -> httpx.Response:
        account = self.aoife if account_id is None else account_id
        return self._keep_token(
            self.family.post(
                "/session/sign-in", data={"account": str(account), "credential": credential}
            )
        )

    def again(self, credential: str = PIN) -> httpx.Response:
        """The PIN or password again, from the page: the form carries the token."""
        return self._keep_token(
            self.family.post("/session/again", data={"credential": credential, "csrf": self.token})
        )

    def sign_out(self) -> httpx.Response:
        return self.family.post("/session/sign-out", data={"csrf": self.token})

    def sessions(self) -> list[dict[str, object]]:
        with self.db.read() as conn:
            cursor = conn.execute("SELECT * FROM session ORDER BY created_at, rowid")
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor]

    def account_row(self, account_id: int) -> tuple[int, int | None]:
        with self.db.read() as conn:
            return conn.execute(
                "SELECT failed_count, locked_until FROM account WHERE id = ?", (account_id,)
            ).fetchone()

    def parent_log(self) -> list[str]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT action FROM parent_action_log ORDER BY id").fetchall()
        return [row[0] for row in rows]


def with_test_pages(app):  # noqa: ANN001, ANN201 - a FastAPI app, returned as it came
    @app.get("/page")
    async def page(who: SignedIn = Depends(signed_in)) -> dict[str, object]:  # noqa: B008
        return {"account": who.account.id, "name": who.account.display_name}

    @app.get("/poll")
    async def poll(who: SignedIn = Depends(signed_in_polling)) -> dict[str, object]:  # noqa: B008
        return {"account": who.account.id}

    async def change(who: SignedIn = Depends(signed_in)) -> dict[str, object]:  # noqa: B008
        return {"changed_by": who.account.id}

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        app.add_api_route("/change", change, methods=[method])

    @app.post("/change-by-script")
    async def change_by_script(request: Request, who: SignedIn = Depends(signed_in)) -> dict:  # noqa: B008
        return {"changed_by": who.account.id, "sent": await request.json()}

    @app.get("/fails")
    async def fails() -> None:
        raise ValueError("made up")

    return app


@pytest.fixture
def house(tmp_path: Path) -> Iterator[House]:
    fake = FakeClock(T)
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    with use_clock(fake), open_archive(tmp_path) as db:
        accounts = AccountService(db, hasher)

        async def make_accounts() -> tuple[int, int, int, int]:
            parent = await accounts.create_parent_account(Sensitive(PARENT_PASSWORD))
            aoife = await accounts.create_chat_account(
                "Aoife", band=1, credential_kind="pin", credential=Sensitive(PIN)
            )
            cillian = await accounts.create_chat_account(
                "Cillian", band=2, credential_kind="password", credential=Sensitive(PASSWORD)
            )
            niamh = await accounts.create_chat_account(
                "Niamh", band=3, credential_kind="pin", credential=Sensitive("9153")
            )
            await accounts.reset_credential(niamh, Sensitive(PIN))
            return parent, aoife, cillian, niamh

        parent_id, aoife, cillian, niamh = asyncio.run(make_accounts())
        clients = [
            TestClient(
                with_test_pages(create_app(side, db, accounts, allowed_origins(CONFIG, side))),
                base_url="https://testserver",
                headers={"user-agent": TABLET, "origin": ORIGIN[side]},
                raise_server_exceptions=False,
            )
            for side in (Side.FAMILY, Side.PARENT)
        ]
        try:
            yield House(db, accounts, fake, *clients, parent_id, aoife, cillian, niamh)
        finally:
            hasher.close()


def cookie_set_by(response: httpx.Response) -> dict[str, str | bool]:
    """The one Set-Cookie header of an answer, taken apart: name, value and attributes."""
    [header] = response.headers.get_list("set-cookie")
    first, *attributes = [part.strip() for part in header.split(";")]
    name, _, value = first.partition("=")
    cookie: dict[str, str | bool] = {"name": name, "value": value}
    for attribute in attributes:
        key, separator, attribute_value = attribute.partition("=")
        cookie[key.lower()] = attribute_value if separator else True
    return cookie


def outcome(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["outcome"]


# --- The cookie (7.5) ----------------------------------------------------------------------


def test_the_family_cookie_has_the_flags_of_7_5(house: House) -> None:
    response = house.sign_in()
    assert outcome(response) == (200, "ok")
    cookie = cookie_set_by(response)
    value = cookie.pop("value")
    assert cookie == {
        "name": "__Host-kidschat-family",
        "secure": True,
        "httponly": True,
        "path": "/",
        "samesite": "lax",
        "max-age": str(30 * 24 * 60 * 60),
    }
    assert len(value) == 43


def test_the_parent_cookie_has_the_flags_of_7_5(house: House) -> None:
    response = house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    assert outcome(response) == (200, "ok")
    cookie = cookie_set_by(response)
    cookie.pop("value")
    # No lifetime: the browser drops it when it is closed.
    assert cookie == {
        "name": "__Host-kidschat-parent",
        "secure": True,
        "httponly": True,
        "path": "/",
        "samesite": "strict",
    }


def test_the_cookie_holds_the_identifier_and_the_database_only_its_hash(house: House) -> None:
    value = cookie_set_by(house.sign_in())["value"]
    [session] = house.sessions()
    assert session["id_hash"] == hashlib.sha256(value.encode()).hexdigest()
    assert (session["account_id"], session["side"]) == (house.aoife, "family")
    on_disk = b"".join(path.read_bytes() for path in house.db.path.parent.iterdir())
    assert value.encode() not in on_disk


def test_the_session_records_what_kind_of_device_it_is(house: House) -> None:
    house.sign_in()
    house.browser().post(
        "/session/sign-in",
        data={"account": str(house.cillian), "credential": PASSWORD},
        headers={"user-agent": "<b>made up</b>"},
    )
    labels = [session["device_label"] for session in house.sessions()]
    assert labels == ["Android tablet · Chrome", "Unknown · Unknown"]


# --- Signing in (7.4, 7.5) -----------------------------------------------------------------


def test_signing_in_lets_the_browser_reach_a_page(house: House) -> None:
    assert outcome(house.family.get("/page")) == (401, "sign_in")
    house.sign_in()
    response = house.family.get("/page")
    assert response.status_code == 200
    assert response.json() == {"account": house.aoife, "name": "Aoife"}


def test_a_password_with_signs_and_spaces_arrives_whole(house: House) -> None:
    awkward = "p&ss=wörd + 100% ✓"
    asyncio.run(house.accounts.reset_credential(house.cillian, Sensitive(awkward)))
    assert outcome(house.sign_in(house.cillian, awkward)) == (200, "must_change")


def test_a_wrong_pin_starts_no_session(house: House) -> None:
    response = house.sign_in(credential=WRONG_PIN)
    assert outcome(response) == (401, "wrong")
    assert "set-cookie" not in response.headers
    assert house.sessions() == []
    assert house.account_row(house.aoife) == (1, None)
    assert outcome(house.family.get("/page")) == (401, "sign_in")


def test_the_fifth_wrong_pin_locks_and_says_until_when(house: House) -> None:
    for _ in range(4):
        assert outcome(house.sign_in(credential=WRONG_PIN)) == (401, "wrong")
    fifth = house.sign_in(credential=WRONG_PIN)
    assert fifth.status_code == 429
    assert fifth.json() == {"outcome": "locked", "locked_until": T + MINUTE}
    # The right PIN is refused too while the lock lasts, and starts no session.
    locked = house.sign_in()
    assert locked.json() == {"outcome": "locked", "locked_until": T + MINUTE}
    assert house.sessions() == []
    house.clock.advance(MINUTE)
    assert outcome(house.sign_in()) == (200, "ok")


@pytest.mark.parametrize("who", ["nobody", "disabled", "the parent account"])
def test_an_account_that_cannot_sign_in_here_is_only_told_refused(who: str, house: House) -> None:
    account = {"nobody": 999, "disabled": house.cillian, "the parent account": house.parent_id}[who]
    credential = PARENT_PASSWORD if who == "the parent account" else PASSWORD
    asyncio.run(house.accounts.disable(house.cillian))
    response = house.sign_in(account, credential)
    assert outcome(response) == (401, "refused")
    assert response.json() == {"outcome": "refused"}
    assert "set-cookie" not in response.headers
    assert house.sessions() == []


def test_every_sign_in_gets_a_new_identifier_and_ends_the_one_before(house: House) -> None:
    first = cookie_set_by(house.sign_in())["value"]
    house.clock.advance(MINUTE)
    second = cookie_set_by(house.sign_in())["value"]
    assert first != second
    assert [session["ended_at"] for session in house.sessions()] == [T + MINUTE, None]
    old = house.browser().get("/page", headers={"cookie": f"{FAMILY_COOKIE}={first}"})
    assert outcome(old) == (401, "sign_in")
    assert house.family.get("/page").status_code == 200


def test_another_child_signing_in_on_the_same_browser_replaces_the_first(house: House) -> None:
    house.sign_in()
    assert outcome(house.sign_in(house.cillian, PASSWORD)) == (200, "ok")
    assert house.family.get("/page").json()["name"] == "Cillian"
    first, second = house.sessions()
    assert (first["account_id"], first["ended_at"]) == (house.aoife, T)
    assert (second["account_id"], second["ended_at"]) == (house.cillian, None)


def test_a_failed_sign_in_also_ends_the_session_the_browser_had(house: House) -> None:
    """Choice 2: signing in always starts from signed out."""
    house.sign_in()
    response = house.sign_in(house.cillian, "not his password")
    assert outcome(response) == (401, "wrong")
    assert cookie_set_by(response)["max-age"] == "0"
    assert house.sessions()[0]["ended_at"] == T
    assert outcome(house.family.get("/page")) == (401, "sign_in")


def test_after_a_parent_reset_the_pin_signs_in_but_must_be_changed_first(house: House) -> None:
    response = house.sign_in(house.niamh)
    assert outcome(response) == (200, "must_change")
    assert cookie_set_by(response)["name"] == FAMILY_COOKIE
    assert outcome(house.family.get("/page")) == (401, "change")
    assert outcome(house.family.get("/poll")) == (401, "change")


def test_an_idle_session_is_asked_for_its_pin_before_anything_else(house: House) -> None:
    """Even "choose a new PIN" comes second: an idle session is signed in to nothing."""
    house.sign_in(house.niamh)
    house.clock.advance(HOUR)
    assert outcome(house.family.get("/page")) == (401, "credential")
    assert outcome(house.family.get("/poll")) == (401, "credential")
    again = house.again(PIN)
    assert outcome(again) == (200, "must_change")
    assert outcome(house.family.get("/page")) == (401, "change")


def test_signing_in_on_a_browser_with_an_idle_session_ends_that_session(house: House) -> None:
    house.sign_in()
    house.clock.advance(HOUR)
    assert outcome(house.sign_in(house.cillian, PASSWORD)) == (200, "ok")
    first, second = house.sessions()
    assert (first["account_id"], first["ended_at"]) == (house.aoife, T + HOUR)
    assert (second["account_id"], second["ended_at"]) == (house.cillian, None)


def test_an_account_disabled_while_its_pin_is_checked_gets_no_session(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = house.accounts.sign_in

    async def accept_then_disable(account_id: int, *rest: object) -> SignInResult:
        result = await real(account_id, *rest)
        await house.accounts.disable(account_id)
        return result

    monkeypatch.setattr(house.accounts, "sign_in", accept_then_disable)
    response = house.sign_in()
    assert outcome(response) == (401, "refused")
    assert "set-cookie" not in response.headers
    assert house.sessions() == []


@pytest.mark.parametrize("path", ["/session/sign-in", "/session/again"])
def test_too_many_attempts_waiting_is_told_busy(
    path: str, house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    house.sign_in()

    async def busy(account_id: int, *rest: object) -> SignInResult:
        return SignInResult(SignInOutcome.BUSY, account_id)

    monkeypatch.setattr(house.accounts, "sign_in", busy)
    response = house.sign_in() if path == "/session/sign-in" else house.again()
    assert response.status_code == 429
    assert response.json() == {"outcome": "busy"}


# --- The parent side -----------------------------------------------------------------------


def test_the_parent_signs_in_with_the_password_alone(house: House) -> None:
    wrong = house.parent.post("/session/sign-in", data={"credential": "not the password!"})
    assert outcome(wrong) == (401, "wrong")
    assert outcome(house.parent.get("/page")) == (401, "sign_in")
    right = house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    assert outcome(right) == (200, "ok")
    assert house.parent.get("/page").json() == {"account": house.parent_id, "name": "Parent"}
    assert house.parent_log()[-2:] == ["failed_sign_in", "sign_in"]
    [session] = house.sessions()
    assert (session["side"], session["expires_at"]) == ("parent", T + 8 * HOUR)


def test_the_parent_side_takes_no_account_number(house: House) -> None:
    response = house.parent.post(
        "/session/sign-in", data={"account": str(house.aoife), "credential": PIN}
    )
    assert response.status_code == 400
    assert house.sessions() == []


def test_a_parent_session_idle_for_30_minutes_is_over(house: House) -> None:
    """ARCHITECTURE.md 9.6, row T6."""
    house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    house.clock.advance(30 * MINUTE - 1)
    assert house.parent.get("/poll").status_code == 200
    house.clock.advance(1)
    assert outcome(house.parent.get("/page")) == (401, "sign_in")
    assert (
        house.parent.post("/session/again", data={"credential": PARENT_PASSWORD}).status_code == 404
    )


# --- A session is valid only on its own side (7.5, 4.3 C2) -----------------------------------


def test_a_family_session_is_nothing_on_the_parent_side_and_the_reverse(house: House) -> None:
    family_value = cookie_set_by(house.sign_in())["value"]
    parent_value = cookie_set_by(
        house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    )["value"]
    on_parent, on_family = house.browser(Side.PARENT), house.browser(Side.FAMILY)
    for cookies in (
        f"{FAMILY_COOKIE}={family_value}",  # the family cookie as it is
        f"{PARENT_COOKIE}={family_value}",  # its value under the parent cookie's name
        f"{FAMILY_COOKIE}={parent_value}",
    ):
        assert outcome(on_parent.get("/page", headers={"cookie": cookies})) == (401, "sign_in")
    for cookies in (
        f"{PARENT_COOKIE}={parent_value}",
        f"{FAMILY_COOKIE}={parent_value}",
        f"{PARENT_COOKIE}={family_value}",
    ):
        assert outcome(on_family.get("/page", headers={"cookie": cookies})) == (401, "sign_in")
    # Neither session was harmed by being tried on the other side.
    assert house.family.get("/page").status_code == 200
    assert house.parent.get("/page").status_code == 200


# --- Who is asking: the check every route uses ---------------------------------------------


@pytest.mark.parametrize("value", ["x", "A" * 43, "A" * 5000, "", "é", '"quoted"'])
def test_a_made_up_cookie_is_not_a_session(value: str, house: House) -> None:
    house.sign_in()
    header = f"{FAMILY_COOKIE}={value}".encode()
    response = house.browser().get("/page", headers={"cookie": header})
    assert outcome(response) == (401, "sign_in")


def test_an_idle_chat_session_is_signed_in_to_nothing_until_the_pin_again(house: House) -> None:
    """ARCHITECTURE.md 9.6, row T14."""
    house.sign_in()
    house.clock.advance(30 * MINUTE - 1)
    assert house.family.get("/poll").status_code == 200
    house.clock.advance(1)
    assert outcome(house.family.get("/page")) == (401, "credential")
    assert outcome(house.family.get("/poll")) == (401, "credential")
    house.clock.advance(DAY)
    assert outcome(house.family.get("/page")) == (401, "credential")


def test_pages_count_as_activity_and_polling_does_not(house: House) -> None:
    house.sign_in()
    for _ in range(5):
        house.clock.advance(20 * MINUTE)
        assert house.family.get("/page").status_code == 200
    for _ in range(29):
        house.clock.advance(MINUTE)
        assert house.family.get("/poll").status_code == 200
    house.clock.advance(MINUTE)
    assert outcome(house.family.get("/poll")) == (401, "credential")


def test_a_chat_session_is_over_after_30_days(house: House) -> None:
    house.sign_in()
    house.clock.advance(30 * DAY)
    assert outcome(house.family.get("/page")) == (401, "sign_in")
    assert outcome(house.again(PIN)) == (
        401,
        "sign_in",
    )


def test_sessions_ended_by_the_parent_are_over_at_once(house: House) -> None:
    house.sign_in()
    assert asyncio.run(house.accounts.end_sessions(house.aoife)) == 1
    assert outcome(house.family.get("/page")) == (401, "sign_in")


def test_disabling_an_account_ends_its_use_at_once(house: House) -> None:
    house.sign_in()
    asyncio.run(house.accounts.disable(house.aoife))
    assert outcome(house.family.get("/page")) == (401, "sign_in")
    assert outcome(house.family.get("/poll")) == (401, "sign_in")


# --- The PIN or password again -------------------------------------------------------------


def test_the_pin_again_renews_the_session_under_a_new_identifier(house: House) -> None:
    before = cookie_set_by(house.sign_in())["value"]
    house.clock.advance(45 * MINUTE)
    assert outcome(house.family.get("/page")) == (401, "credential")

    response = house.again(PIN)
    assert outcome(response) == (200, "ok")
    after = cookie_set_by(response)
    assert after["value"] != before
    assert (after["name"], after["samesite"], after["secure"]) == (FAMILY_COOKIE, "lax", True)
    assert house.family.get("/page").status_code == 200
    old = house.browser().get("/page", headers={"cookie": f"{FAMILY_COOKIE}={before}"})
    assert outcome(old) == (401, "sign_in")
    # The same session: its 30 days still run from the first sign-in.
    [session] = house.sessions()
    assert (session["created_at"], session["expires_at"]) == (T, T + 30 * DAY)


def test_a_wrong_pin_again_counts_as_a_failed_sign_in(house: House) -> None:
    house.sign_in()
    house.clock.advance(HOUR)
    for count in range(1, 5):
        response = house.again(WRONG_PIN)
        assert outcome(response) == (401, "wrong")
        assert "set-cookie" not in response.headers
        assert house.account_row(house.aoife)[0] == count
    fifth = house.again(WRONG_PIN)
    assert fifth.json() == {"outcome": "locked", "locked_until": T + HOUR + MINUTE}
    assert outcome(house.again(PIN))[1] == "locked"
    assert outcome(house.family.get("/page")) == (401, "credential")
    house.clock.advance(MINUTE)
    assert outcome(house.again(PIN)) == (200, "ok")


def test_a_wrong_pin_again_does_not_count_as_activity(house: House) -> None:
    house.sign_in()
    house.clock.advance(20 * MINUTE)
    assert outcome(house.again(WRONG_PIN))[1] == "wrong"
    house.clock.advance(10 * MINUTE)
    assert outcome(house.family.get("/page")) == (401, "credential")


def test_the_pin_again_is_that_of_the_sessions_own_account(house: House) -> None:
    """On a shared tablet, a sibling's password does not reopen Aoife's idle session."""
    house.sign_in()
    house.clock.advance(HOUR)
    theirs = house.again(PASSWORD)
    assert outcome(theirs) == (401, "wrong")
    named = house.family.post(
        "/session/again",
        data={"account": str(house.cillian), "credential": PASSWORD, "csrf": house.token},
    )
    assert named.status_code == 400
    assert outcome(house.family.get("/page")) == (401, "credential")


def test_the_pin_again_sent_twice_at_once_does_not_sign_the_child_out(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A double tap: the second request finds the session already renewed by the first."""
    house.sign_in()
    house.clock.advance(HOUR)
    sessions = house.family.app.state.sessions
    real = sessions.renew
    held_by_the_first_request = []

    def renewed_a_moment_ago(*args: object) -> None:
        held_by_the_first_request.append(real(*args))
        return None

    monkeypatch.setattr(sessions, "renew", renewed_a_moment_ago)
    second = house.again(PIN)
    assert outcome(second) == (401, "sign_in")
    # It must not tell the browser to forget its cookie: by now that is the new one.
    assert "set-cookie" not in second.headers
    [(new_identifier, _)] = held_by_the_first_request
    kept = house.browser().get(
        "/page", headers={"cookie": f"{FAMILY_COOKIE}={new_identifier.reveal()}"}
    )
    assert kept.status_code == 200


def test_an_account_disabled_between_two_steps_of_the_check_is_not_signed_in(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    house.sign_in()
    real = house.accounts.get_account

    async def disabled_just_now(account_id: int) -> object:
        with house.db.write() as conn:
            conn.execute("UPDATE account SET status = 'disabled' WHERE id = ?", (account_id,))
        return await real(account_id)

    monkeypatch.setattr(house.accounts, "get_account", disabled_just_now)
    assert outcome(house.family.get("/page")) == (401, "sign_in")


def test_the_pin_again_without_a_session_says_sign_in(house: House) -> None:
    assert outcome(house.again(PIN)) == (
        401,
        "sign_in",
    )
    house.sign_in()
    house.sign_out()
    assert outcome(house.again(PIN)) == (
        401,
        "sign_in",
    )
    assert house.account_row(house.aoife) == (0, None)


def test_an_active_session_can_be_renewed_too(house: House) -> None:
    before = cookie_set_by(house.sign_in())["value"]
    response = house.again(PIN)
    assert outcome(response) == (200, "ok")
    assert cookie_set_by(response)["value"] != before
    assert len(house.sessions()) == 1


# --- Signing out, and "Switch person" --------------------------------------------------------


def test_signing_out_ends_the_session_on_the_server_and_in_the_browser(house: House) -> None:
    value = cookie_set_by(house.sign_in())["value"]
    house.clock.advance(MINUTE)
    response = house.sign_out()
    assert (response.status_code, response.content) == (204, b"")
    cleared = cookie_set_by(response)
    assert (cleared["name"], cleared["value"], cleared["max-age"]) == (FAMILY_COOKIE, '""', "0")
    assert (cleared["secure"], cleared["httponly"], cleared["path"]) == (True, True, "/")
    assert house.sessions()[0]["ended_at"] == T + MINUTE
    assert outcome(house.family.get("/page")) == (401, "sign_in")
    # The identifier is dead on the server, not only forgotten by this browser.
    kept = house.browser().get("/page", headers={"cookie": f"{FAMILY_COOKIE}={value}"})
    assert outcome(kept) == (401, "sign_in")


def test_signing_out_twice_or_without_a_session_is_harmless(house: House) -> None:
    assert house.sign_out().status_code == 204
    house.sign_in()
    assert house.sign_out().status_code == 204
    assert house.sign_out().status_code == 204
    assert house.parent.post("/session/sign-out").status_code == 204


def test_an_idle_session_can_be_signed_out(house: House) -> None:
    house.sign_in()
    house.clock.advance(2 * HOUR)
    assert house.sign_out().status_code == 204
    assert house.sessions()[0]["ended_at"] == T + 2 * HOUR


# --- Requests made by another website (7.6, T10) ----------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        None,  # no Origin header at all
        "https://made-up.example",
        "null",
        "http://192.168.1.50",  # the right address over plain http
        "https://192.168.1.50:8443",  # the right address, another port
        "https://192.168.1.50.made-up.example",
        "https://localhost:8443",  # the parent entrance's address, on the family side
        "HTTPS://192.168.1.50/",
    ],
)
def test_a_sign_in_from_any_other_site_is_refused_unchecked(
    origin: str | None, house: House
) -> None:
    stranger = TestClient(house.family.app, base_url="https://testserver")
    headers = {} if origin is None else {"origin": origin}
    with capture() as records:
        response = stranger.post(
            "/session/sign-in",
            data={"account": str(house.aoife), "credential": WRONG_PIN},
            headers=headers,
        )
    assert (response.status_code, response.json()) == (403, {"outcome": "forbidden"})
    assert response.headers["cache-control"] == "no-store"
    assert house.account_row(house.aoife) == (0, None)  # the PIN was not even looked at
    assert [(r["event"], r["fields"]) for r in records] == [
        ("request_refused", {"side": "family", "reason": "origin"})
    ]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "MADEUP"])
def test_no_method_that_could_change_something_gets_past_without_an_origin(
    method: str, house: House
) -> None:
    house.sign_in()
    stranger = TestClient(house.family.app, base_url="https://testserver")
    for path in ("/change", "/session/sign-out", "/no-such-page"):
        assert stranger.request(method, path).status_code == 403
        wrong = stranger.request(method, path, headers={"origin": "https://made-up.example"})
        assert wrong.status_code == 403


def test_two_origin_headers_are_refused_even_if_one_is_ours(house: House) -> None:
    stranger = TestClient(house.family.app, base_url="https://testserver")
    ours, theirs = ("origin", ORIGIN[Side.FAMILY]), ("origin", "https://made-up.example")
    for headers in ([ours, theirs], [theirs, ours], [ours, ours]):
        assert stranger.post("/session/sign-out", headers=headers).status_code == 403
    assert stranger.post("/session/sign-out", headers=[ours]).status_code == 204


def test_each_entrance_accepts_its_own_addresses_only(house: House) -> None:
    family, parent = house.browser(Side.FAMILY), house.browser(Side.PARENT)
    by_name = {"origin": "https://chat.home.arpa"}
    form = {"account": str(house.aoife), "credential": PIN}
    assert outcome(family.post("/session/sign-in", data=form, headers=by_name)) == (200, "ok")
    for address in ("https://localhost:8443", "https://127.0.0.1:8443"):
        response = parent.post(
            "/session/sign-in", data={"credential": PARENT_PASSWORD}, headers={"origin": address}
        )
        assert outcome(response) == (200, "ok")
    for address in ("https://192.168.1.50", "https://chat.home.arpa", "https://localhost"):
        response = parent.post(
            "/session/sign-in", data={"credential": PARENT_PASSWORD}, headers={"origin": address}
        )
        assert response.status_code == 403


def test_another_site_cannot_sign_a_child_out(house: House) -> None:
    """The browser would add the cookie; the Origin check refuses the request."""
    value = cookie_set_by(house.sign_in())["value"]
    forged = TestClient(house.family.app, base_url="https://testserver").post(
        "/session/sign-out",
        headers={"origin": "https://made-up.example", "cookie": f"{FAMILY_COOKIE}={value}"},
    )
    assert forged.status_code == 403
    assert "set-cookie" not in forged.headers
    assert house.sessions()[0]["ended_at"] is None
    assert house.family.get("/page").status_code == 200


def test_reading_a_page_needs_no_origin(house: House) -> None:
    """A browser sends none when a page is simply opened."""
    value = cookie_set_by(house.sign_in())["value"]
    plain = TestClient(house.family.app, base_url="https://testserver")
    assert plain.get("/page", headers={"cookie": f"{FAMILY_COOKIE}={value}"}).status_code == 200
    assert plain.get("/healthz").status_code == 200


def test_the_token_comes_with_the_sign_in_and_is_not_stored(house: House) -> None:
    response = house.sign_in()
    value, token = cookie_set_by(response)["value"], response.json()["csrf"]
    assert response.json() == {"outcome": "ok", "csrf": token}
    assert token == csrf_token(Sensitive(value)).reveal()
    assert len(token) == 43
    [session] = house.sessions()
    assert token not in (value, session["id_hash"])
    on_disk = b"".join(path.read_bytes() for path in house.db.path.parent.iterdir())
    assert token.encode() not in on_disk


def test_a_request_that_changes_something_needs_the_sessions_token(house: House) -> None:
    """ARCHITECTURE.md 9.6, row T2: "replay a request without its CSRF token"."""
    house.sign_in()
    with capture() as records:
        assert outcome(house.family.post("/change")) == (403, "forbidden")
        assert outcome(house.family.post("/change", data={"csrf": "made-up"})) == (403, "forbidden")
        assert outcome(house.family.post("/change", data={"csrf": ""})) == (403, "forbidden")
        not_ascii = house.family.post("/change", data={"csrf": "é" * 43})
        assert outcome(not_ascii) == (403, "forbidden")
    assert {r["fields"]["reason"] for r in records} == {"token"}
    in_the_form = house.family.post("/change", data={"csrf": house.token})
    assert in_the_form.json() == {"changed_by": house.aoife}
    in_a_header = house.family.post("/change", headers={TOKEN_HEADER: house.token})
    assert in_a_header.json() == {"changed_by": house.aoife}
    # Reading a page needs none.
    assert house.family.get("/page").status_code == 200


def test_one_sessions_token_is_no_use_in_another(house: House) -> None:
    house.sign_in()
    aoifes = house.token
    other = house.browser()
    theirs = other.post(
        "/session/sign-in", data={"account": str(house.cillian), "credential": PASSWORD}
    ).json()["csrf"]
    assert theirs != aoifes
    assert other.post("/change", data={"csrf": aoifes}).status_code == 403
    assert house.family.post("/change", data={"csrf": theirs}).status_code == 403
    assert other.post("/change", data={"csrf": theirs}).status_code == 200


def test_the_token_changes_when_the_pin_is_entered_again(house: House) -> None:
    house.sign_in()
    before = house.token
    assert outcome(house.again()) == (200, "ok")
    assert house.token != before
    assert house.family.post("/change", data={"csrf": before}).status_code == 403
    assert house.family.post("/change", data={"csrf": house.token}).status_code == 200


def test_who_is_asking_is_settled_before_the_token(house: House) -> None:
    """Not signed in is 401 whatever token is sent; 403 is for a signed-in request without it."""
    assert outcome(house.family.post("/change", data={"csrf": "x"})) == (401, "sign_in")
    house.sign_in()
    house.clock.advance(HOUR)
    assert outcome(house.family.post("/change", data={"csrf": house.token})) == (401, "credential")
    house.sign_in(house.niamh)
    assert outcome(house.family.post("/change", data={"csrf": house.token})) == (401, "change")


def test_the_pin_again_needs_the_token_and_without_it_is_not_an_attempt(house: House) -> None:
    house.sign_in()
    house.clock.advance(HOUR)
    for data in ({"credential": PIN}, {"credential": WRONG_PIN, "csrf": "made-up"}):
        response = house.family.post("/session/again", data=data)
        assert outcome(response) == (403, "forbidden")
        assert "set-cookie" not in response.headers
    assert house.account_row(house.aoife) == (0, None)
    assert outcome(house.family.get("/page")) == (401, "credential")
    assert outcome(house.again()) == (200, "ok")


def test_signing_out_needs_no_token(house: House) -> None:
    """A second tab still holds the old token after the PIN was entered again in the first.

    Its "Switch person" must still work: refusing it would leave a child signed in on a
    shared device. Another website cannot do the same: see the Origin tests above.
    """
    house.sign_in()
    old_token = house.token
    house.again()
    response = house.family.post("/session/sign-out", data={"csrf": old_token})
    assert response.status_code == 204
    assert house.sessions()[0]["ended_at"] == T
    house.sign_in()
    assert house.family.post("/session/sign-out").status_code == 204
    assert [session["ended_at"] for session in house.sessions()] == [T, T]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_method_that_changes_something_needs_the_token(method: str, house: House) -> None:
    house.sign_in()
    assert house.family.request(method, "/change").status_code == 403
    with_token = house.family.request(method, "/change", headers={TOKEN_HEADER: house.token})
    assert with_token.json() == {"changed_by": house.aoife}


def test_a_token_that_is_nearly_right_is_wrong(house: House) -> None:
    house.sign_in()
    token = house.token
    for near_miss in (token[:-1], token[:8], token + "A", token.swapcase(), " " + token):
        assert house.family.post("/change", data={"csrf": near_miss}).status_code == 403
        assert house.family.post("/change", headers={TOKEN_HEADER: near_miss}).status_code == 403
    # Not in the address either: only the header or the form.
    assert house.family.post("/change", params={"csrf": token}).status_code == 403
    assert house.family.post("/change?X-CSRF-Token=" + token).status_code == 403
    # A header that is wrong is not rescued by a form that is right.
    both = house.family.post("/change", data={"csrf": token}, headers={TOKEN_HEADER: "made-up"})
    assert both.status_code == 403


def test_with_the_token_in_the_header_the_body_need_not_be_a_form(house: House) -> None:
    """What the page's script will send: for one, a message of up to 1,000 characters."""
    house.sign_in()
    message = {"text": "é" * 1000}
    by_script = house.family.post(
        "/change-by-script", json=message, headers={TOKEN_HEADER: house.token}
    )
    assert by_script.json() == {"changed_by": house.aoife, "sent": message}
    # Without the header the token is looked for in a form, and this body is not one.
    assert house.family.post("/change-by-script", json=message).status_code == 415


def test_a_refused_request_does_not_count_as_activity(house: House) -> None:
    house.sign_in()
    house.clock.advance(20 * MINUTE)
    assert house.family.post("/change").status_code == 403
    assert house.sessions()[0]["last_activity_at"] == T
    assert house.family.post("/change", data={"csrf": house.token}).status_code == 200
    assert house.sessions()[0]["last_activity_at"] == T + 20 * MINUTE


def test_the_pin_again_says_sign_in_before_it_looks_at_the_body(house: House) -> None:
    response = house.family.post("/session/again", json={"credential": PIN})
    assert outcome(response) == (401, "sign_in")


def test_there_are_no_websockets(house: House) -> None:
    """The checks look at ordinary requests; a WebSocket route would slip past them."""
    app = house.family.app

    @app.websocket("/made-up-socket")
    async def socket(websocket: WebSocket) -> None:
        await websocket.accept()

    with pytest.raises(WebSocketDisconnect), house.family.websocket_connect("/made-up-socket"):
        pass


def test_the_token_never_reaches_the_log(house: House) -> None:
    with capture() as records:
        house.sign_in()
        first = house.token
        house.again()
        house.family.post("/change", data={"csrf": house.token})
        house.family.post("/change", data={"csrf": "TAGGED-made-up-token"})
        house.sign_out()
    written = json.dumps(records)
    assert "request_refused" in written
    for secret in (first, house.token, "TAGGED"):
        assert secret not in written


# --- The parent ends an account's sessions (7.5) ---------------------------------------------


def test_ending_an_accounts_sessions_counts_only_those_still_alive(house: House) -> None:
    house.sign_in()  # this one will be 30 days old, and over, by the time the parent looks
    house.clock.advance(30 * DAY)
    house.browser().post("/session/sign-in", data={"account": str(house.aoife), "credential": PIN})
    house.browser().post(
        "/session/sign-in", data={"account": str(house.cillian), "credential": PASSWORD}
    )
    assert asyncio.run(house.accounts.end_sessions(house.aoife)) == 1
    with house.db.read() as conn:
        details = conn.execute(
            "SELECT detail FROM parent_action_log WHERE action = 'sessions_ended'"
        ).fetchall()
    assert details == [("1 session ended",)]
    assert [session["ended_at"] is None for session in house.sessions()] == [False, False, True]
    assert house.family.app.state.sessions.list_for_account(house.aoife) == []


def test_disabling_an_account_counts_only_the_sessions_still_alive(house: House) -> None:
    house.sign_in()
    house.clock.advance(30 * DAY)
    house.sign_in()
    asyncio.run(house.accounts.disable(house.aoife))
    with house.db.read() as conn:
        details = conn.execute(
            "SELECT detail FROM parent_action_log WHERE action = 'sessions_ended'"
        ).fetchall()
    assert details == [("1 session ended",)]
    assert [session["ended_at"] for session in house.sessions()] == [T + 30 * DAY] * 2


def test_the_parents_list_is_what_the_browsers_would_find(house: House) -> None:
    house.sign_in()
    house.clock.advance(45 * MINUTE)
    house.browser().post("/session/sign-in", data={"account": str(house.aoife), "credential": PIN})
    listed = house.family.app.state.sessions.list_for_account(house.aoife)
    assert [(s.device_label, s.active) for s in listed] == [
        ("Unknown · Unknown", True),
        ("Android tablet · Chrome", False),  # idle: waiting for its PIN
    ]


# --- Forms (7.6: every field checked; nothing sent is repeated) --------------------------------

MARKER = "TAGGED-SECRET"


def test_a_body_that_is_not_a_form_is_refused(house: House) -> None:
    response = house.family.post(
        "/session/sign-in", json={"account": house.aoife, "credential": PIN}
    )
    assert response.status_code == 415
    assert house.family.post("/session/sign-in").status_code == 400  # nothing sent at all
    assert house.sessions() == []


def test_a_form_that_is_too_large_is_refused(house: House) -> None:
    response = house.sign_in(credential=MARKER + "x" * 70_000)
    assert response.status_code == 413
    assert MARKER not in response.text
    assert house.account_row(house.aoife) == (0, None)


@pytest.mark.parametrize(
    "body",
    [
        "",
        "credential=4739",  # no account
        "account=2",  # no credential
        "account=2&credential=4739&extra=1",
        "account=2&password=4739",  # the right number of fields, one under another name
        "account=2&account=3&credential=4739",
        "account=2&credential=4739&credential=4739",
        f"account={MARKER}&credential=4739",
        "account=-2&credential=4739",
        "account=2.0&credential=4739",
        "account=%D9%A2&credential=4739",  # a digit that is not 0 to 9
        "account=12345678901&credential=4739",
        "account=2&credential=%ff%fe",  # not UTF-8
        f"{MARKER}",
    ],
)
def test_a_form_with_the_wrong_fields_is_refused_and_not_repeated(body: str, house: House) -> None:
    response = house.family.post(
        "/session/sign-in",
        content=body.encode(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 400
    assert MARKER not in response.text
    assert house.sessions() == []
    assert house.account_row(house.aoife) == (0, None)


def test_a_refused_form_changes_nothing(house: House) -> None:
    house.sign_in()
    bad = house.family.post("/session/sign-in", data={"account": "abc", "credential": PIN})
    assert bad.status_code == 400
    assert "set-cookie" not in bad.headers
    assert house.sessions()[0]["ended_at"] is None
    assert house.family.get("/page").status_code == 200


class Chunks:
    """A request body that arrives in pieces, and counts how many were asked for."""

    def __init__(self, pieces: list[dict[str, object]]) -> None:
        self.pieces = pieces
        self.asked = 0

    async def __call__(self) -> dict[str, object]:
        self.asked += 1
        return self.pieces[min(self.asked, len(self.pieces)) - 1]


def a_long_body(pieces: int) -> Chunks:
    more = {"type": "http.request", "body": b"x" * 1000, "more_body": True}
    return Chunks([more] * (pieces - 1) + [{"type": "http.request", "body": b"x" * 1000}])


def form_request(chunks: Chunks) -> Request:
    headers = [(b"content-type", b"application/x-www-form-urlencoded")]
    return Request({"type": "http", "method": "POST", "headers": headers}, chunks)


def test_reading_stops_as_soon_as_a_form_is_too_large() -> None:
    body = a_long_body(pieces=200)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(forms_module._read_form(form_request(body)))
    assert refused.value.status_code == 413
    assert body.asked == 66  # the 66th piece took it past 64 KB; the rest was not read


def test_a_browser_that_goes_away_mid_form_is_not_a_fault(house: House) -> None:
    gone = Chunks(
        [
            {"type": "http.request", "body": b"credential=47", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    with capture() as records, pytest.raises(HTTPException) as refused:
        asyncio.run(forms_module._read_form(form_request(gone)))
    assert refused.value.status_code == 400
    assert records == []


@pytest.mark.parametrize("path", ["/session/sign-in", "/session/again", "/session/sign-out"])
def test_the_session_requests_cannot_be_made_by_following_a_link(path: str, house: House) -> None:
    house.sign_in()
    assert house.family.get(path).status_code == 405
    assert house.family.get("/page").status_code == 200


# --- Nothing is kept by the browser (7.5, 7.6) -------------------------------------------------


@pytest.mark.parametrize("path", ["/session/sign-in/", "/healthz/", "/page/"])
def test_an_address_with_a_slash_added_is_not_found_rather_than_redirected(
    path: str, house: House
) -> None:
    """A redirect would repeat the address it was sent, and make the browser re-send a form."""
    for answer in (
        house.family.get(path + "?q=" + MARKER, headers={"host": "made-up.example"}),
        house.family.post(path, data={"account": str(house.aoife), "credential": PIN}),
    ):
        assert answer.status_code == 404
        assert "location" not in answer.headers
        assert MARKER not in answer.text
        assert answer.headers["cache-control"] == "no-store"
    assert house.sessions() == []


def test_no_route_forgets_to_ask_who_is_there(house: House) -> None:
    """Every route but the ones named here answers 401 to a browser with no session.

    A route added by a later story without the check fails this test, unless it is added
    here on purpose. (The list of routes is FastAPI's own description of the app, which
    leaves out only routes marked as hidden: today that is /healthz.)
    """
    open_to_all = {
        "/session/sign-in",
        "/session/again",
        "/session/sign-out",
        "/fails",
        # The pages of M1-12 that come before a session: who are you, the PIN or password
        # (for an account, or again), too many tries.
        "/",
        "/sign-in/{account}",
        "/again",
        "/too-many-tries",
    }
    for client in (house.family, house.parent):
        described = client.app.openapi()["paths"]
        assert {"/page", "/poll", "/session/sign-in"} <= set(described)
        for path, methods in described.items():
            if path in open_to_all:
                continue
            asked = re.sub(r"\{[^}]+\}", "made-up", path)  # a value for each parameter
            for method in methods:
                answer = house.browser(client.app.state.side).request(method, asked)
                assert answer.status_code == 401, (method, path)


def test_every_answer_says_it_must_not_be_stored(house: House) -> None:
    answers = [
        house.family.get("/healthz"),  # 200
        house.family.get("/no-such-page"),  # 404
        house.family.get("/page"),  # 401
        house.family.get("/session/sign-in"),  # 405
        house.family.post("/session/sign-in", json={}),  # 415
        house.sign_in(credential=WRONG_PIN),  # 401
        house.sign_in(),  # 200
        house.family.get("/page"),  # 200
        house.family.get("/fails"),  # 500
        house.sign_out(),  # 204
        house.parent.get("/healthz"),
        house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD}),
    ]
    assert [a.status_code for a in answers] == [
        200,
        404,
        401,
        405,
        415,
        401,
        200,
        200,
        500,
        204,
        200,
        200,
    ]
    for answer in answers:
        assert answer.headers["cache-control"] == "no-store"


# --- The technical log (7.8) -------------------------------------------------------------------


def test_no_pin_password_or_identifier_reaches_the_log(house: House) -> None:
    with capture() as records:
        house.sign_in(credential=WRONG_PIN)
        first = cookie_set_by(house.sign_in())["value"]
        house.clock.advance(HOUR)
        second = cookie_set_by(house.again(PIN))
        house.sign_in(house.cillian, PASSWORD)
        house.sign_out()
        house.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD})
    written = json.dumps(records)
    assert "session_started" in written
    for secret in (PIN, WRONG_PIN, PASSWORD, PARENT_PASSWORD, first, second["value"]):
        assert secret not in written
