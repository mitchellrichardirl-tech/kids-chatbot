"""Level B: the parent's pages for changing accounts, and the parent password
(ARCHITECTURE.md 4.4, 7.4, 7.5, 7.6).

BACKLOG.md M1-16b. Both sides as `main` builds them, through test browsers, against a real
database file (the ``home`` fixture of test_parent_pages.py). Every name, PIN and
password here is made up for the test.
"""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from kidschat.accounts.lockout import PARENT_DELAY_MS
from kidschat.accounts.service import SignInOutcome, SignInResult
from kidschat.clock import MINUTE, SECOND
from kidschat.logs import capture
from kidschat.pages import manage
from kidschat.pages.forgery import TOKEN_HEADER
from kidschat.pages.session import COOKIE_NAMES
from kidschat.sides import Side
from kidschat.web import EVERY_ANSWER
from tests.integration.parent_home import (
    AS_A_BROWSER,
    PARENT_PASSWORD,
    PIN,
    Home,
    parent_home,
    text_of,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    with parent_home(tmp_path) as made:
        yield made


NEW_PIN = "5820"
TEMPORARY_PIN = "3917"
TEMPORARY_PASSWORD = "lantern-otter-41"  # noqa: S105 - made up for the test
NEW_PARENT_PASSWORD = "another made-up parent password"  # noqa: S105
SECRETS = (PIN, NEW_PIN, TEMPORARY_PIN, TEMPORARY_PASSWORD, PARENT_PASSWORD, NEW_PARENT_PASSWORD)


def pages(home: Home) -> tuple[str, ...]:
    return ("/accounts/new", f"/accounts/{home.aoife}", "/password", "/rules.json")


def actions(home: Home) -> dict[str, dict[str, str]]:
    """Every request that changes something, with a form that would be accepted."""
    a = home.aoife
    return {
        "/accounts/new": {
            "name": "Brídín", "colour": "teal", "band": "2", "kind": "pin", "credential": NEW_PIN,
        },
        f"/accounts/{a}/disable": {},
        f"/accounts/{a}/enable": {},
        f"/accounts/{a}/lift-lock": {},
        f"/accounts/{a}/end-sessions": {},
        f"/accounts/{a}/band": {"band": "3"},
        f"/accounts/{a}/reset": {"kind": "pin", "credential": TEMPORARY_PIN},
        "/password": {
            "current": PARENT_PASSWORD, "new": NEW_PARENT_PASSWORD, "again": NEW_PARENT_PASSWORD,
        },
    }  # fmt: skip


def log_rows(home: Home) -> list[tuple[str, str | None, str | None]]:
    with home.db.read() as conn:
        return conn.execute(
            "SELECT action, target, detail FROM parent_action_log ORDER BY id"
        ).fetchall()


def new_entries(home: Home, before: int) -> list[tuple[str, str | None, str | None]]:
    return [row for row in log_rows(home)[before:] if row[0] not in ("sign_in",)]


def account_row(home: Home, account: int) -> tuple:
    with home.db.read() as conn:
        return conn.execute(
            "SELECT display_name, colour, band, credential_kind, credential_hash, must_change, "
            "status, failed_count, locked_until FROM account WHERE id = ?",
            (account,),
        ).fetchone()


def everything(home: Home) -> tuple:
    """What the actions could change: the accounts, the sessions and the log."""
    with home.db.read() as conn:
        return (
            conn.execute("SELECT * FROM account ORDER BY id").fetchall(),
            conn.execute("SELECT id_hash, ended_at FROM session ORDER BY id_hash").fetchall(),
            conn.execute("SELECT count(*) FROM parent_action_log").fetchone(),
        )


def post(home: Home, path: str, data: dict[str, str], token: str | None) -> httpx.Response:
    form = dict(data)
    if token is not None:
        form["csrf"] = token
    return home.parent.post(path, data=form, headers=AS_A_BROWSER, follow_redirects=False)


def credential_field(body: str) -> str:
    """The field the PIN or password is typed in."""
    found = re.search(r'<input[^>]*name="credential"[^>]*>', body)
    assert found
    return found.group(0)


def child_can_sign_in(home: Home, account: int, credential: str) -> bool:
    answer = home.family.post(
        "/session/sign-in", data={"account": str(account), "credential": credential}
    )
    return answer.status_code == 200


# --- Who may use these pages (4.3 C2, 7.5, 7.6) ---------------------------------------------------


def test_the_new_pages_and_actions_do_not_exist_on_the_family_port(home: Home) -> None:
    for signed_in in (False, True):
        if signed_in:
            home.child_signs_in()
        for path in pages(home):
            assert home.page(path, Side.FAMILY).status_code == 404
        for path, data in actions(home).items():
            assert home.family.post(path, data=data).status_code == 404


def test_without_the_parents_session_nothing_is_shown_or_changed(home: Home) -> None:
    before = everything(home)
    for path in pages(home):
        response = home.page(path)
        assert (response.status_code, response.headers["location"]) == (303, "/")
    for path, data in actions(home).items():
        response = home.parent.post(path, data=data)
        assert (response.status_code, response.json()) == (401, {"outcome": "sign_in"})
    assert everything(home) == before


def test_after_30_minutes_idle_nothing_is_shown_or_changed(home: Home) -> None:
    token = home.parent_signs_in()
    home.clock.advance(30 * MINUTE)
    for path in pages(home):
        assert home.page(path).headers["location"] == "/"
    before = everything(home)  # the session is marked ended at the first refusal
    for path, data in actions(home).items():
        assert post(home, path, data, token).status_code == 401
    assert everything(home) == before


def test_a_childs_session_identifier_reaches_nothing(home: Home) -> None:
    home.child_signs_in()
    child_cookie = home.family.cookies.get(COOKIE_NAMES[Side.FAMILY])
    assert child_cookie
    before = everything(home)
    for name in COOKIE_NAMES.values():
        home.parent.cookies.clear()
        home.parent.cookies.set(name, child_cookie)
        for path in pages(home):
            assert home.page(path).headers["location"] == "/"
        for path, data in actions(home).items():
            assert home.parent.post(path, data=data).status_code == 401
    assert everything(home) == before


def test_without_the_token_or_with_a_foreign_origin_nothing_is_changed(home: Home) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    for path, data in actions(home).items():
        assert post(home, path, data, None).status_code == 403
        assert post(home, path, data, "0" * 43).status_code == 403
        foreign = home.parent.post(
            path,
            data={**data, "csrf": token},
            headers={"origin": "https://evil.example", TOKEN_HEADER: token},
        )
        assert foreign.status_code == 403
    assert everything(home) == before


def test_every_new_page_is_sent_with_no_store_and_has_the_bar(home: Home) -> None:
    home.parent_signs_in()
    for path in pages(home):
        response = home.page(path)
        assert response.status_code == 200
        for header, value in EVERY_ANSWER.items():
            assert response.headers[header] == value
        if path != "/rules.json":
            bar = response.text.split('<nav class="parent-bar"', 1)[1].split("</nav>", 1)[0]
            assert 'href="/password"' in bar and 'href="/accounts"' in bar


def test_the_bar_on_the_older_pages_links_to_the_password_page(home: Home) -> None:
    home.parent_signs_in()
    for path in ("/home", "/accounts", "/conversations"):
        assert 'href="/password">Change password</a>' in text_of(home.page(path))


def test_the_accounts_list_links_to_each_accounts_page_and_to_add_one(home: Home) -> None:
    home.parent_signs_in()
    body = text_of(home.page("/accounts"))
    assert 'href="/accounts/new"' in body
    for account in (home.aoife, home.cillian):
        assert f'href="/accounts/{account}"' in body


# --- Adding an account (4.4, 7.4) -----------------------------------------------------------------


def test_the_rules_are_stated_before_anything_is_typed(home: Home) -> None:
    home.parent_signs_in()
    body = text_of(home.page("/accounts/new"))
    assert "4 to 8 numbers. Not all the same number, and not an easy pattern like 1234." in body
    assert '<li data-rule="pin_not_a_pattern">Not an easy pattern like 1234.</li>' in body
    assert "At least 8 letters, numbers or symbols. Not one that is easy to guess." in body
    assert 'data-words="That one is too easy to guess — try another."' in body
    assert body.count('name="colour"') == 8
    for colour in ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink"):
        assert f'value="{colour}"' in body
    assert (
        '<script src="/static/rules.js"' in body and '<script src="/static/credential.js"' in body
    )
    assert 'autocomplete="off"' in body


def test_adding_an_account_writes_one_entry_and_the_child_must_choose_their_own(home: Home) -> None:
    token = home.parent_signs_in()
    before = len(log_rows(home))
    response = post(home, "/accounts/new", actions(home)["/accounts/new"], token)
    assert response.status_code == 303
    location = response.headers["location"]
    found = re.fullmatch(r"/accounts/(\d+)\?done=added", location)
    assert found
    new = int(found.group(1))
    assert NEW_PIN not in location
    assert new_entries(home, before) == [
        (
            "account_change",
            f"chat account {new}, Brídín",
            "created, band 2, PIN, to be changed at the first sign-in",
        )
    ]
    assert account_row(home, new)[:3] == ("Brídín", "teal", 2)
    assert account_row(home, new)[5] == 1  # the child chooses their own (choice 6)
    body = text_of(home.page(location))
    assert manage.DONE["added"] in body
    assert "must choose a new PIN at the next sign-in" in body
    answer = home.family.post("/session/sign-in", data={"account": str(new), "credential": NEW_PIN})
    assert answer.json()["outcome"] == "must_change"


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"name": "aoife"}, manage.NAME_WORDS[manage.NameProblem.TAKEN]),
        ({"name": "   "}, manage.NAME_WORDS[manage.NameProblem.EMPTY]),
        ({"name": "x" * 31}, manage.NAME_WORDS[manage.NameProblem.TOO_LONG]),
        ({"credential": "1234"}, "Not an easy pattern like 1234."),
        ({"credential": "0000"}, "Not all the same number."),
        ({"credential": "12a"}, "4 to 8 numbers."),
        ({"credential": "2020"}, "That one is too easy to guess — try another."),
        ({"kind": "password", "credential": "short"}, "At least 8 letters, numbers or symbols."),
        ({"kind": "password", "credential": "password"}, "That one is too easy to guess"),
    ],
)
def test_a_refused_new_account_names_the_problem_and_changes_nothing(
    home: Home, change: dict[str, str], words: str
) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    data = {**actions(home)["/accounts/new"], **change}
    response = post(home, "/accounts/new", data, token)
    assert response.status_code == 400
    assert words in response.text
    assert "value=" not in credential_field(response.text)  # never sent back
    assert 'value="teal" checked' in response.text  # the rest kept
    assert everything(home) == before


@pytest.mark.parametrize(
    "change",
    [
        {"colour": "black"},
        {"colour": ""},
        {"band": "4"},
        {"band": "0"},
        {"band": "1.0"},
        {"kind": "fingerprint"},
    ],
)
def test_a_form_that_did_not_come_from_the_page_is_refused_bare(
    home: Home, change: dict[str, str]
) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    response = post(home, "/accounts/new", {**actions(home)["/accounts/new"], **change}, token)
    assert response.status_code == 400
    assert not response.headers["content-type"].startswith("text/html")
    assert everything(home) == before


def test_a_field_too_many_or_too_few_is_refused(home: Home) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    form = actions(home)["/accounts/new"]
    assert post(home, "/accounts/new", {**form, "picture": "cat"}, token).status_code == 400
    assert (
        post(home, "/accounts/new", {k: form[k] for k in list(form)[:-1]}, token).status_code == 400
    )
    path = f"/accounts/{home.aoife}/disable"
    assert post(home, path, {"band": "1"}, token).status_code == 400
    assert everything(home) == before


# --- The actions on one account (4.4, 7.4, 7.5) ---------------------------------------------------


def test_the_account_page_offers_the_actions_of_4_4(home: Home) -> None:
    home.child_signs_in()
    home.parent_signs_in()
    body = text_of(home.page(f"/accounts/{home.aoife}"))
    for action in ("disable", "band", "end-sessions", "reset"):
        assert f'action="/accounts/{home.aoife}/{action}"' in body
    assert "Disable (ends 1 session)" in body
    assert "lift-lock" not in body  # no failures, nothing to lift
    assert "enable" not in body.replace("disable", "")


def test_disabling_ends_the_sessions_and_enabling_lets_the_child_in_again(home: Home) -> None:
    home.child_signs_in()
    token = home.parent_signs_in()
    before = len(log_rows(home))
    response = post(home, f"/accounts/{home.aoife}/disable", {}, token)
    assert response.headers["location"] == f"/accounts/{home.aoife}?done=disabled"
    target = f"chat account {home.aoife}, Aoife"
    assert new_entries(home, before) == [
        ("account_change", target, "disabled"),
        ("sessions_ended", target, "1 session ended"),
    ]
    assert home.family.get("/chat", headers=AS_A_BROWSER, follow_redirects=False).status_code == 303
    assert not child_can_sign_in(home, home.aoife, PIN)
    body = text_of(home.page(f"/accounts/{home.aoife}"))
    assert f'action="/accounts/{home.aoife}/enable"' in body
    middle = len(log_rows(home))
    post(home, f"/accounts/{home.aoife}/enable", {}, token)
    assert new_entries(home, middle) == [("account_change", target, "enabled")]
    assert child_can_sign_in(home, home.aoife, PIN)


def test_lifting_a_lock_lets_the_child_try_at_once(home: Home) -> None:
    for _ in range(5):
        assert not child_can_sign_in(home, home.cillian, "8642")
    assert not child_can_sign_in(home, home.cillian, PIN)  # locked: refused unchecked
    token = home.parent_signs_in()
    body = text_of(home.page(f"/accounts/{home.cillian}"))
    assert f'action="/accounts/{home.cillian}/lift-lock"' in body
    before = len(log_rows(home))
    post(home, f"/accounts/{home.cillian}/lift-lock", {}, token)
    assert new_entries(home, before) == [
        ("account_change", f"chat account {home.cillian}, Cillian", "sign-in lock lifted")
    ]
    assert account_row(home, home.cillian)[7:] == (0, None)
    assert child_can_sign_in(home, home.cillian, PIN)


def test_changing_the_band_writes_one_entry(home: Home) -> None:
    token = home.parent_signs_in()
    before = len(log_rows(home))
    response = post(home, f"/accounts/{home.aoife}/band", {"band": "3"}, token)
    assert response.headers["location"] == f"/accounts/{home.aoife}?done=band"
    assert new_entries(home, before) == [
        ("account_change", f"chat account {home.aoife}, Aoife", "band 1 to 3")
    ]
    assert account_row(home, home.aoife)[2] == 3
    assert post(home, f"/accounts/{home.aoife}/band", {"band": "4"}, token).status_code == 400
    assert account_row(home, home.aoife)[2] == 3


def test_ending_the_sessions_signs_the_child_out(home: Home) -> None:
    home.child_signs_in()
    token = home.parent_signs_in()
    before = len(log_rows(home))
    post(home, f"/accounts/{home.aoife}/end-sessions", {}, token)
    assert new_entries(home, before) == [
        ("sessions_ended", f"chat account {home.aoife}, Aoife", "1 session ended")
    ]
    assert home.family.get("/chat", headers=AS_A_BROWSER, follow_redirects=False).status_code == 303


@pytest.mark.parametrize(
    ("kind", "temporary", "word"),
    [("pin", TEMPORARY_PIN, "PIN"), ("password", TEMPORARY_PASSWORD, "password")],
)
def test_a_reset_sets_a_temporary_one_the_child_must_change(
    home: Home, kind: str, temporary: str, word: str
) -> None:
    home.child_signs_in()
    token = home.parent_signs_in()
    before = len(log_rows(home))
    response = post(
        home, f"/accounts/{home.aoife}/reset", {"kind": kind, "credential": temporary}, token
    )
    assert response.headers["location"] == f"/accounts/{home.aoife}?done=reset"
    target = f"chat account {home.aoife}, Aoife"
    assert new_entries(home, before) == [
        ("reset", target, f"{word} reset; to be changed at the next sign-in"),
        ("sessions_ended", target, "1 session ended"),
    ]
    row = account_row(home, home.aoife)
    assert (row[3], row[5]) == (kind, 1)
    body = text_of(home.page(response.headers["location"]))
    assert temporary not in body
    assert manage.DONE["reset"] in body
    answer = home.family.post(
        "/session/sign-in", data={"account": str(home.aoife), "credential": temporary}
    )
    assert answer.json()["outcome"] == "must_change"


def test_a_refused_reset_names_the_rule_and_changes_nothing(home: Home) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    response = post(
        home, f"/accounts/{home.aoife}/reset", {"kind": "pin", "credential": "1111"}, token
    )
    assert response.status_code == 400
    assert "Not all the same number." in response.text
    assert "value=" not in credential_field(response.text)
    assert everything(home) == before


def test_the_parent_account_has_no_actions_here(home: Home) -> None:
    token = home.parent_signs_in()
    parent = asyncio.run(home.accounts.parent_account_id())
    body = text_of(home.page(f"/accounts/{parent}"))
    assert 'href="/password"' in body
    assert f"/accounts/{parent}/" not in body
    before = everything(home)
    for action, data in (
        ("disable", {}), ("enable", {}), ("lift-lock", {}), ("end-sessions", {}),
        ("band", {"band": "2"}), ("reset", {"kind": "password", "credential": TEMPORARY_PASSWORD}),
    ):  # fmt: skip
        assert post(home, f"/accounts/{parent}/{action}", data, token).status_code == 404
    assert everything(home) == before


@pytest.mark.parametrize("number", ["999", "0", "-1", "abc", "1" * 11, "１"])
def test_an_account_that_does_not_exist_is_not_found(home: Home, number: str) -> None:
    token = home.parent_signs_in()
    assert home.page(f"/accounts/{number}").status_code == 404
    assert post(home, f"/accounts/{number}/disable", {}, token).status_code == 404


def test_an_account_removed_meanwhile_is_not_found(home: Home) -> None:
    token = home.parent_signs_in()
    with home.db.write(erasing=True) as conn:
        conn.execute("DELETE FROM account WHERE id = ?", (home.cillian,))
    for action, data in actions(home).items():
        if action.startswith(f"/accounts/{home.aoife}/"):
            path = action.replace(f"/{home.aoife}/", f"/{home.cillian}/")
            assert post(home, path, data, token).status_code == 404


def test_the_done_words_come_only_from_the_page_itself(home: Home) -> None:
    home.parent_signs_in()
    body = text_of(home.page(f"/accounts/{home.aoife}?done=<script>alert(1)</script>"))
    assert "<script>alert" not in body and 'role="status"' not in body


# --- The parent password (7.4, 7.5) ---------------------------------------------------------------


def test_the_password_page_states_its_one_rule(home: Home) -> None:
    home.parent_signs_in()
    body = text_of(home.page("/password"))
    assert "At least 12 characters, anything allowed." in body
    assert 'data-rule="parent_password_length"' in body
    assert 'data-rule="different_from_current"' in body
    assert body.count('type="password"') == 3


def test_changing_the_parent_password_keeps_this_session_and_ends_the_others(
    home: Home,
) -> None:
    token = home.parent_signs_in()
    second = home.parent.__class__(
        home.parent.app, base_url="https://testserver", headers=dict(home.parent.headers)
    )
    assert second.post("/session/sign-in", data={"credential": PARENT_PASSWORD}).status_code == 200
    before = len(log_rows(home))
    response = post(home, "/password", actions(home)["/password"], token)
    assert response.headers["location"] == "/password?done=1"
    assert new_entries(home, before) == [
        ("account_change", f"parent account {home_parent(home)}, Parent", "password changed"),
        ("sessions_ended", f"parent account {home_parent(home)}, Parent", "1 session ended"),
    ]
    assert manage.PASSWORD_CHANGED in text_of(home.page("/password?done=1"))
    assert second.get("/accounts", headers=AS_A_BROWSER, follow_redirects=False).status_code == 303
    home.parent.post("/session/sign-out")
    assert (
        home.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD}).status_code
        != 200
    )
    assert (
        home.parent.post("/session/sign-in", data={"credential": NEW_PARENT_PASSWORD}).status_code
        == 200
    )


def home_parent(home: Home) -> int:
    parent = asyncio.run(home.accounts.parent_account_id())
    assert parent is not None
    return parent


def test_a_wrong_current_password_is_a_failed_sign_in(home: Home) -> None:
    token = home.parent_signs_in()
    before = len(log_rows(home))
    data = {**actions(home)["/password"], "current": "not the password at all"}
    response = post(home, "/password", data, token)
    assert response.status_code == 400
    assert manage.WRONG_CURRENT in response.text
    assert new_entries(home, before) == [
        (
            "failed_sign_in",
            f"parent account {home_parent(home)}, Parent",
            "wrong current password when changing it",
        )
    ]
    assert home.parent.post("/session/sign-out").status_code == 204
    assert (
        home.parent.post("/session/sign-in", data={"credential": PARENT_PASSWORD}).status_code
        == 200
    )


def test_after_five_wrong_ones_each_waits_the_parent_delay(home: Home) -> None:
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    home.accounts._sleep = fake_sleep  # noqa: SLF001 - the service's delay, faked for the test
    token = home.parent_signs_in()
    data = {**actions(home)["/password"], "current": "not the password at all"}
    for _ in range(5):
        assert post(home, "/password", data, token).status_code == 400
    assert waited == []
    assert post(home, "/password", data, token).status_code == 400
    assert waited == [PARENT_DELAY_MS / SECOND]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"again": NEW_PARENT_PASSWORD + "x"}, manage.NOT_THE_SAME),
        (
            {"new": "eleven char", "again": "eleven char"},
            "At least 12 characters, anything allowed.",
        ),
        (
            {"new": PARENT_PASSWORD, "again": PARENT_PASSWORD},
            "Different from the one you have now.",
        ),
    ],
)
def test_a_refused_new_password_names_the_problem_and_is_not_counted(
    home: Home, change: dict[str, str], words: str
) -> None:
    token = home.parent_signs_in()
    before = everything(home)
    response = post(home, "/password", {**actions(home)["/password"], **change}, token)
    assert response.status_code == 400
    assert words in response.text
    assert everything(home) == before  # no failed sign-in, nothing changed


def test_the_rules_json_is_the_same_data_the_family_page_gets(home: Home) -> None:
    home.parent_signs_in()
    sent = home.parent.get("/rules.json").json()
    assert sent["parent"] == {"min": 12, "max": 256}
    assert set(sent) >= {"rules", "pin", "password", "common_pins", "common_passwords"}


# --- Nothing secret is kept or logged (5.3, 7.8) --------------------------------------------------


def test_no_pin_or_password_reaches_the_log_or_an_address(home: Home) -> None:
    home.child_signs_in()
    with capture() as records:
        token = home.parent_signs_in()
        locations = []
        for path, data in actions(home).items():
            if path == "/password":
                continue
            response = post(home, path, data, token)
            locations.append(response.headers.get("location", ""))
        response = post(home, "/password", actions(home)["/password"], token)
        locations.append(response.headers.get("location", ""))
        post(home, f"/accounts/{home.aoife}/reset", {"kind": "pin", "credential": "1111"}, token)
    written = repr(records) + repr(log_rows(home)) + repr(locations)
    for secret in (*SECRETS, "1111"):
        assert secret not in written
    with home.db.read() as conn:
        stored = repr(conn.execute("SELECT * FROM account").fetchall())
    for secret in SECRETS:
        assert secret not in stored  # hashes only


def test_when_too_many_tries_wait_the_parent_is_told_to_wait(home: Home) -> None:
    """At most three delayed attempts wait at once (7.4); a fourth is answered "busy"
    by the service, unchecked. The page says so, and nothing changes."""

    parent = home_parent(home)

    async def busy(*_args: object, **_kwargs: object) -> SignInResult:
        return SignInResult(SignInOutcome.BUSY, parent)

    token = home.parent_signs_in()
    home.accounts.change_parent_password = busy  # type: ignore[method-assign]
    before = everything(home)
    response = post(home, "/password", actions(home)["/password"], token)
    assert response.status_code == 400
    assert manage.BUSY in response.text
    assert everything(home) == before


def test_an_account_removed_while_the_action_is_on_its_way_is_not_found(home: Home) -> None:
    token = home.parent_signs_in()
    stale = asyncio.run(home.accounts.get_account(home.cillian))
    with home.db.write(erasing=True) as conn:
        conn.execute("DELETE FROM account WHERE id = ?", (home.cillian,))

    real = home.accounts.get_account

    async def as_it_was(account_id: int) -> object:
        return stale if account_id == home.cillian else await real(account_id)

    home.accounts.get_account = as_it_was  # type: ignore[method-assign]
    before = everything(home)
    for action, data in (
        ("disable", {}), ("enable", {}), ("lift-lock", {}), ("end-sessions", {}),
        ("band", {"band": "3"}), ("reset", {"kind": "pin", "credential": TEMPORARY_PIN}),
    ):  # fmt: skip
        assert post(home, f"/accounts/{home.cillian}/{action}", data, token).status_code == 404
    assert everything(home) == before


def test_every_form_carries_the_token_and_no_field_may_be_saved_by_the_browser(
    home: Home,
) -> None:
    """Each form that changes something sends the session's token (7.6), and each field
    where a PIN or password is typed is marked so that browsers do not save it (7.5)."""
    for _ in range(5):  # a lock, so that "lift the lock" is offered too
        child_can_sign_in(home, home.aoife, "8642")
    home.child_signs_in(home.cillian)
    token = home.parent_signs_in()
    seen = set()
    for path in (
        "/accounts/new",
        f"/accounts/{home.aoife}",
        f"/accounts/{home.cillian}",
        "/password",
    ):
        body = text_of(home.page(path))
        for form in re.findall(r'<form[^>]*method="post".*?</form>', body.replace("\n", " ")):
            action = re.search(r'action="([^"]+)"', form)
            assert action
            seen.add(action.group(1).rsplit("/", 1)[-1])
            if action.group(1) != "/session/sign-out":
                assert f'<input type="hidden" name="csrf" value="{token}">' in form, action
        for field in re.findall(r"<input[^>]*>", body.replace("\n", " ")):
            if re.search(r'name="(credential|current|new|again)"', field):
                assert 'autocomplete="off"' in field, field
    assert {"disable", "lift-lock", "end-sessions", "band", "reset", "new", "password"} <= seen
