"""Level B: the two listeners (ARCHITECTURE.md 4.3, C2).

M1-05: the app listens on two ports, and the port a request arrives on decides which
side's routes exist for it. A parent route requested on the family port is not found.
The routers here are made up for the test; the real pages come with later stories.
"""

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter

from kidschat import __main__ as entry_point
from kidschat import web
from kidschat.__main__ import SideServer
from kidschat.config import parse_config
from kidschat.startup import open_archive

pytestmark = pytest.mark.integration


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def router_with(path: str) -> APIRouter:
    router = APIRouter()

    @router.get(path)
    async def page() -> dict[str, str]:
        return {"page": path}

    return router


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    """The app started as `main` starts it, on two free ports; gives each side's address."""
    monkeypatch.setattr(web, "FAMILY_ROUTERS", (*web.FAMILY_ROUTERS, router_with("/family-only")))
    monkeypatch.setattr(web, "PARENT_ROUTERS", (*web.PARENT_ROUTERS, router_with("/parent-only")))
    servers: list[SideServer] = []

    class RememberedServer(SideServer):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            servers.append(self)

    monkeypatch.setattr(entry_point, "SideServer", RememberedServer)
    ports = {"family_port": free_port(), "parent_port": free_port()}
    config = parse_config({"host": {"address": "192.168.1.50"}, "app": ports})
    with open_archive(tmp_path / "data") as db:
        thread = threading.Thread(
            target=lambda: asyncio.run(entry_point.serve(config, db)), daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 5.0
            while len(servers) < 2 or not all(server.started for server in servers):
                assert thread.is_alive() and time.monotonic() < deadline, "the app did not start"
                time.sleep(0.002)
            yield {
                "family": f"http://127.0.0.1:{ports['family_port']}",
                "parent": f"http://127.0.0.1:{ports['parent_port']}",
            }
        finally:
            for server in servers:
                server.should_exit = True
            thread.join(timeout=5.0)
            assert not thread.is_alive()


def get(address: str, path: str) -> httpx.Response:
    return httpx.get(address + path, timeout=5.0)


def test_each_port_answers_as_its_own_side(running: dict[str, str]) -> None:
    assert get(running["family"], "/healthz").json() == {"status": "ok", "side": "family"}
    assert get(running["parent"], "/healthz").json() == {"status": "ok", "side": "parent"}


def test_a_parent_route_on_the_family_port_is_not_found(running: dict[str, str]) -> None:
    assert get(running["parent"], "/parent-only").status_code == 200
    on_family = get(running["family"], "/parent-only")
    unknown = get(running["family"], "/no-such-page")
    assert on_family.status_code == 404
    assert on_family.content == unknown.content


def test_each_port_takes_changes_only_from_its_own_entrances_pages(
    running: dict[str, str],
) -> None:
    """The Origin allowlists of 7.6, as `main` sets them up from the configuration."""

    def sign_out(side: str, origin: str | None) -> int:
        headers = {} if origin is None else {"origin": origin}
        return httpx.post(
            running[side] + "/session/sign-out", headers=headers, timeout=5.0
        ).status_code

    assert sign_out("family", "https://192.168.1.50") == 204
    assert sign_out("parent", "https://localhost:8443") == 204
    assert sign_out("parent", "https://127.0.0.1:8443") == 204
    for side, origin in (
        ("family", None),
        ("family", "https://made-up.example"),
        ("family", "https://localhost:8443"),
        ("parent", "https://192.168.1.50"),
        ("parent", None),
    ):
        assert sign_out(side, origin) == 403
    # Not started for development here, so a page served by the app's own port may not ask.
    assert sign_out("family", running["family"]) == 403


def test_a_family_route_on_the_parent_port_is_not_found(running: dict[str, str]) -> None:
    assert get(running["family"], "/family-only").status_code == 200
    assert get(running["parent"], "/family-only").status_code == 404
