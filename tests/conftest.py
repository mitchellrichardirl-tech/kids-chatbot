"""Fixtures shared by the test levels (ARCHITECTURE.md 9.2)."""

from collections.abc import Iterator

import pytest

from tests.standin import StandIn


@pytest.fixture(scope="session")
def _standin_server() -> Iterator[StandIn]:
    """One stand-in model server for the whole run (one per process when the tests run
    in parallel): starting and stopping one for each test cost a tenth of a second a time."""
    server = StandIn()
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def standin(_standin_server: StandIn) -> Iterator[StandIn]:
    """A running stand-in model server, fresh for this test (level B); see
    tests/standin/README.md. A test that stops it need not start it again."""
    server = _standin_server
    server.reset()
    if not server.running:
        server.start()
    yield server
