"""The sign-in page's script (sign-in.js, M1-12) in a browser: the keypad, a keyboard,
and what the child is told when the PIN is wrong."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.browser.served import PIN, Served

pytestmark = [pytest.mark.integration, pytest.mark.browser]


def tap(page: Page, digits: str) -> None:
    for digit in digits:
        page.locator(f'.keypad button[data-digit="{digit}"]').click()


def test_a_child_signs_in_with_the_keypad(app: Served, child: Page) -> None:
    child.goto(f"{app.family}/sign-in/{app.aoife}")
    tap(child, PIN)
    expect(child.locator("#dots")).to_have_text("●●●●")
    child.locator("#go").click()
    expect(child).to_have_url(re.compile(r"/chat$"))
    expect(child.locator("h1.name")).to_have_text("Aoife")


def test_a_wrong_pin_is_told_and_cleared(app: Served, child: Page) -> None:
    child.goto(f"{app.family}/sign-in/{app.aoife}")
    tap(child, "8051")
    child.locator("#go").click()
    expect(child.locator("#message")).to_have_text("That's not right. Try again.")
    expect(child.locator("#dots")).to_have_text("")
    expect(child.locator("#go")).to_be_enabled()
    expect(child).to_have_url(re.compile(rf"/sign-in/{app.aoife}$"))


def test_a_keyboard_types_rubs_out_and_sends(app: Served, child: Page) -> None:
    child.goto(f"{app.family}/sign-in/{app.aoife}")
    child.keyboard.type(PIN + "9")
    expect(child.locator("#dots")).to_have_text("●●●●●")
    child.keyboard.press("Backspace")
    expect(child.locator("#dots")).to_have_text("●●●●")
    child.keyboard.press("Enter")
    expect(child).to_have_url(re.compile(r"/chat$"))
