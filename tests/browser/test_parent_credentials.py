"""The parent's forms where a PIN or password is chosen (credential.js and rules.js,
M1-16b) in a browser: add an account, reset a PIN, change the parent password. The rules
are ticked as the parent types, and the button to save is usable only when they are met,
or when the lists cannot be fetched (the server checks again)."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.browser.served import PARENT_PASSWORD, Served
from tests.browser.test_sign_in import tap

pytestmark = [pytest.mark.integration, pytest.mark.browser]

NEW_PIN = "5826"
NEW_PASSWORD = "a made-up new parent password 9"


def parent_signed_in(app: Served, parent: Page, then: str) -> Page:
    parent.goto(f"{app.parent}/")
    parent.locator("#credential").fill(PARENT_PASSWORD)
    parent.locator("#go").click()
    expect(parent).not_to_have_url(re.compile(r"/$"))
    parent.goto(f"{app.parent}{then}")
    return parent


def lists_arrived(page: Page) -> None:
    page.wait_for_load_state("networkidle")  # the rules' lists (/rules.json)


def test_adding_an_account_ticks_the_rules_and_the_child_must_choose_their_own(
    app: Served, parent: Page, child: Page
) -> None:
    parent_signed_in(app, parent, "/accounts/new")
    lists_arrived(parent)
    save = parent.locator("[data-save]")
    pin_rules = parent.locator('.for-kind[data-kind="pin"]')
    expect(pin_rules.locator("li.met, li.unmet")).to_have_count(0)
    expect(save).to_be_disabled()
    parent.locator("#name").fill("Niamh")
    parent.locator('input[name="colour"][value="teal"]').check()
    parent.locator('input[name="band"][value="2"]').check()
    parent.locator("#credential").fill("1234")
    expect(pin_rules.locator(".too-easy")).not_to_have_text("")
    expect(save).to_be_disabled()
    parent.locator("#credential").fill(NEW_PIN)
    expect(pin_rules.locator(".too-easy")).to_have_text("")
    expect(pin_rules.locator("li.unmet")).to_have_count(0)
    expect(save).to_be_enabled()
    save.click()
    expect(parent).to_have_url(re.compile(r"/accounts/\d+\?done=added$"))
    added = int(re.search(r"/accounts/(\d+)", parent.url).group(1))

    child.goto(f"{app.family}/sign-in/{added}")
    tap(child, NEW_PIN)
    child.locator("#go").click()
    expect(child).to_have_url(re.compile(r"/change$"))  # a first PIN is temporary


def test_choosing_a_password_clears_the_field_and_shows_its_rules(
    app: Served, parent: Page
) -> None:
    parent_signed_in(app, parent, "/accounts/new")
    lists_arrived(parent)
    parent.locator("#credential").fill(NEW_PIN)
    parent.locator('input[name="kind"][value="password"]').check()
    expect(parent.locator("#credential")).to_have_value("")
    expect(parent.locator('.for-kind[data-kind="password"]')).to_be_visible()
    expect(parent.locator('.for-kind[data-kind="pin"]')).to_be_hidden()
    expect(parent.locator("#credential")).to_have_attribute("inputmode", "text")
    expect(parent.locator("[data-save]")).to_be_disabled()


def test_without_the_lists_the_button_stays_usable(app: Served, parent: Page) -> None:
    parent.route("**/rules.json", lambda route: route.abort())
    parent_signed_in(app, parent, "/accounts/new")
    expect(parent.locator("[data-save]")).to_be_enabled()


def test_until_the_lists_arrive_the_button_waits(app: Served, parent: Page) -> None:
    held = []  # the request for the lists, not answered until the test says so
    parent.route("**/rules.json", lambda route: held.append(route))
    parent_signed_in(app, parent, "/accounts/new")
    parent.wait_for_function("document.readyState === 'complete'")
    parent.locator("#name").fill("Niamh")
    parent.locator("#credential").fill(NEW_PIN)
    expect(parent.locator("[data-save]")).to_be_disabled()
    assert len(held) == 1
    held[0].continue_()
    expect(parent.locator("[data-save]")).to_be_enabled()


def test_a_reset_on_the_account_page(app: Served, parent: Page) -> None:
    parent_signed_in(app, parent, f"/accounts/{app.aoife}")
    lists_arrived(parent)
    form = parent.locator(f'form[action="/accounts/{app.aoife}/reset"]')
    save = form.locator("[data-save]")
    expect(save).to_be_disabled()
    form.locator("[data-check]").fill(NEW_PIN)
    expect(save).to_be_enabled()
    save.click()
    expect(parent).to_have_url(re.compile(rf"/accounts/{app.aoife}\?done=reset$"))


def test_the_parent_password_is_saved_only_when_every_rule_is_met(
    app: Served, parent: Page
) -> None:
    parent_signed_in(app, parent, "/password")
    lists_arrived(parent)
    save = parent.locator("[data-save]")
    parent.locator("#new").fill(NEW_PASSWORD)
    parent.locator("#again").fill(NEW_PASSWORD)
    expect(save).to_be_disabled()  # the password now is not typed yet
    parent.locator("#current").fill(NEW_PASSWORD)
    expect(parent.locator('li[data-rule="different_from_current"]')).to_have_class("unmet")
    expect(save).to_be_disabled()
    parent.locator("#current").fill(PARENT_PASSWORD)
    parent.locator("#again").fill(NEW_PASSWORD + "x")
    expect(parent.locator(".same")).to_have_text("The two are not the same yet.")
    expect(save).to_be_disabled()
    parent.locator("#again").fill(NEW_PASSWORD)
    expect(parent.locator(".same")).to_have_text("✓ The two are the same.")
    expect(parent.locator(".for-kind li.unmet")).to_have_count(0)
    expect(save).to_be_enabled()
    save.click()
    expect(parent).to_have_url(re.compile(r"/password\?done=1$"))
    expect(parent.locator(".notice")).to_be_visible()
