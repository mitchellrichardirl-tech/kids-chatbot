"""Fixtures for the browser tests: the pages' own scripts, run in a headless Chromium
against the app (level B, ARCHITECTURE.md 9.2, decision 84; backlog OQ-41, M0-09).

Where no browser is installed (``uv run playwright install --only-shell chromium``,
which the dev container does when it is created), every test here is skipped and says
why.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.browser.served import Served, served
from tests.standin import StandIn

try:
    from playwright.sync_api import Browser, Error, Page, sync_playwright
except ImportError:  # pragma: no cover - playwright is a development dependency
    sync_playwright = None

WAIT_MS = 5000
NO_BROWSER = "needs a headless Chromium: run `uv run playwright install --only-shell chromium`"


@pytest.fixture(scope="session")
def _chromium() -> Iterator["Browser"]:
    """One browser for the whole run (one per process when the tests run in parallel)."""
    if sync_playwright is None:
        pytest.skip(NO_BROWSER)
    with sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except Error:
            pytest.skip(NO_BROWSER)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def app(tmp_path: Path, standin: StandIn) -> Iterator[Served]:
    with served(tmp_path, standin) as running:
        yield running


def _page(browser: "Browser", size: dict) -> Iterator["Page"]:
    context = browser.new_context(viewport=size)
    context.set_default_timeout(WAIT_MS)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        yield page
    finally:
        context.close()
    assert errors == [], f"the page's script failed: {errors}"


@pytest.fixture
def child(_chromium: "Browser") -> Iterator["Page"]:
    """A child's browser: a phone-sized window (M1-12, M1-14a), its own cookies."""
    yield from _page(_chromium, {"width": 390, "height": 844})


@pytest.fixture
def parent(_chromium: "Browser") -> Iterator["Page"]:
    """The parent's browser at the host PC: its own cookies, apart from the child's."""
    yield from _page(_chromium, {"width": 1280, "height": 800})
