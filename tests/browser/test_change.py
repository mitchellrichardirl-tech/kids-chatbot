"""The page where a child chooses a new PIN or password (change.js and rules.js, M1-13)
in a browser: the rules ticked as the child types, a PIN too easy to guess, Save only
when everything is met, the change saved, and a wrong current PIN."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.browser.served import PIN, Served
from tests.browser.test_chat import signed_in
from tests.browser.test_sign_in import tap

pytestmark = [pytest.mark.integration, pytest.mark.browser]

NEW_PIN = "5826"


def on_the_change_page(app: Served, child: Page) -> Page:
    signed_in(app, child)
    child.locator("a", has_text="Change my PIN or password").click()
    expect(child).to_have_url(re.compile(r"/change$"))
    expect(child.locator("#keypad")).to_be_visible()
    return child


def slot(child: Page, name: str) -> None:
    child.locator(f'.for-kind:not([hidden]) button.slot[data-slot="{name}"]').click()


def test_the_rules_are_ticked_as_the_child_types(app: Served, child: Page) -> None:
    on_the_change_page(app, child)
    rules = child.locator('.for-kind[data-kind="pin"] li[data-rule]')
    expect(rules.first).to_have_attribute("class", "")  # nothing typed: nothing ticked
    tap(child, PIN)  # the keypad starts on the PIN now
    slot(child, "new")
    tap(child, "1234")
    expect(child.locator('.for-kind[data-kind="pin"] .too-easy')).not_to_have_text("")
    expect(child.locator('.for-kind[data-kind="pin"] li.unmet')).not_to_have_count(0)
    expect(child.locator("#save")).to_be_disabled()
    for _ in range(4):
        child.locator(".keypad button[data-delete]").click()
    tap(child, NEW_PIN)
    expect(child.locator('.for-kind[data-kind="pin"] .too-easy')).to_have_text("")
    expect(child.locator('.for-kind[data-kind="pin"] li.unmet')).to_have_count(0)
    expect(child.locator("#save")).to_be_disabled()  # not typed again yet
    slot(child, "again")
    tap(child, NEW_PIN[:3] + "0")
    expect(child.locator('.for-kind[data-kind="pin"] .same')).to_have_text(
        "The two are not the same yet."
    )
    child.locator(".keypad button[data-delete]").click()
    tap(child, NEW_PIN[3])
    expect(child.locator('.for-kind[data-kind="pin"] .same')).to_have_text(
        "✓ The two are the same."
    )
    expect(child.locator("#save")).to_be_enabled()


def test_a_new_pin_is_saved_and_signs_in(app: Served, child: Page) -> None:
    on_the_change_page(app, child)
    tap(child, PIN)
    slot(child, "new")
    tap(child, NEW_PIN)
    slot(child, "again")
    tap(child, NEW_PIN)
    child.locator("#save").click()
    expect(child).to_have_url(re.compile(r"/chat$"))
    child.locator("button", has_text="Switch person").click()
    child.goto(f"{app.family}/sign-in/{app.aoife}")
    tap(child, NEW_PIN)
    child.locator("#go").click()
    expect(child).to_have_url(re.compile(r"/chat$"))


def test_a_wrong_current_pin_is_told_beside_it(app: Served, child: Page) -> None:
    on_the_change_page(app, child)
    tap(child, "8051")
    slot(child, "new")
    tap(child, NEW_PIN)
    slot(child, "again")
    tap(child, NEW_PIN)
    child.locator("#save").click()
    expect(child.locator("#not-right")).to_have_text("That's not the one you have now. Try again.")
    expect(child.locator('button.slot[data-slot="current"]')).to_have_text("")
    expect(child).to_have_url(re.compile(r"/change$"))


def test_choosing_a_password_shows_its_rules(app: Served, child: Page) -> None:
    on_the_change_page(app, child)
    tap(child, PIN)
    child.locator('input[name="kind"][value="password"]').check()
    expect(child.locator('.for-kind[data-kind="password"]')).to_be_visible()
    expect(child.locator('.for-kind[data-kind="pin"]')).to_be_hidden()
    child.locator('.for-kind[data-kind="password"] input[data-slot="new"]').fill("password1")
    expect(child.locator('.for-kind[data-kind="password"] .too-easy')).not_to_have_text("")
    expect(child.locator("#save")).to_be_disabled()
