"""Fixtures shared by the level B tests of the chat."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from kidschat.clock import FakeClock, use_clock
from kidschat.logs import Sensitive
from tests.integration.homes import PIN, Home, T
from tests.standin import CHAT_MODEL, StandIn


@pytest.fixture
async def home(tmp_path: Path, standin: StandIn) -> AsyncIterator[Home]:
    fake = FakeClock(T)
    with use_clock(fake):
        home = Home(tmp_path, standin, fake)
        await home.start()
        home.set_model(CHAT_MODEL)
        for name, band in (("Aoife", 1), ("Cillian", 2)):
            account = await home.accounts.create_chat_account(
                name, band=band, credential_kind="pin", credential=Sensitive(PIN)
            )
            setattr(home, name.lower(), account)
        await home.stop()  # the model is read at start
        await home.start()
        await home.sign_in()
        try:
            yield home
        finally:
            await home.stop()
