"""The chat page's script (chat.js, M1-14a) in a browser: sending a message, waiting
for the answer, the answer's formatting, a child's own words kept as text, and the
words of 4.8 when no answer comes."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.browser.served import PIN, Served
from tests.browser.test_sign_in import tap
from tests.standin import CHAT_MODEL, StandIn

pytestmark = [pytest.mark.integration, pytest.mark.browser]


def signed_in(app: Served, child: Page) -> Page:
    child.goto(f"{app.family}/sign-in/{app.aoife}")
    tap(child, PIN)
    child.locator("#go").click()
    expect(child).to_have_url(re.compile(r"/chat$"))
    return child


def send(child: Page, text: str) -> None:
    child.locator("#text").fill(text)
    child.locator("#send").click()


def test_a_message_is_sent_and_its_answer_shown(app: Served, child: Page, standin: StandIn) -> None:
    standin.slow(CHAT_MODEL, 1.5, "Owls can turn their heads a **long** way.")
    signed_in(app, child)
    send(child, "How far can an owl turn its head?")
    expect(child.locator(".bubble.mine")).to_have_text("How far can an owl turn its head?")
    expect(child.locator(".bubble.waiting .status")).to_have_text(re.compile("…$"))
    expect(child.locator("#send")).to_be_disabled()
    reply = child.locator(".bubble.reply").last
    expect(reply).to_have_text("Owls can turn their heads a long way.")
    expect(reply.locator("strong")).to_have_text("long")
    expect(child.locator("#send")).to_be_enabled()
    expect(child.locator("#text")).to_have_value("")


def test_enter_sends_and_a_script_in_a_message_stays_text(app: Served, child: Page) -> None:
    dialogs: list[str] = []
    child.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
    signed_in(app, child)
    words = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
    child.locator("#text").fill(words)
    child.locator("#text").press("Enter")
    expect(child.locator(".bubble.mine")).to_have_text(words)
    expect(child.locator(".bubble.reply").last).to_have_text(
        "This is the stand-in model's default answer."
    )
    assert child.locator(".bubble.mine img, .bubble.mine script").count() == 0
    assert dialogs == []


def test_the_child_is_told_when_the_model_server_is_down(
    app: Served, child: Page, standin: StandIn
) -> None:
    signed_in(app, child)
    standin.stop()
    send(child, "Are you there?")
    expect(child.locator(".bubble.failed")).to_have_text(re.compile("resting", re.I))
    expect(child.locator("#send")).to_be_enabled()


def test_the_child_is_told_when_the_answer_fails(
    app: Served, child: Page, standin: StandIn
) -> None:
    standin.fail(CHAT_MODEL, 500)
    signed_in(app, child)
    send(child, "Tell me about volcanoes")
    expect(child.locator(".bubble.failed")).to_have_text("Something went wrong, try again")
