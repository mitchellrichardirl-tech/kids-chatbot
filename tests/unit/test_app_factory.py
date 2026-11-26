"""Level A: the application factory (ARCHITECTURE.md 4.3, C2)."""

import json
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from kidschat import web
from kidschat.archive.db import Database
from kidschat.logs import capture
from kidschat.web import Side, create_app, routers_for

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("side", list(Side))
def test_each_side_reports_itself(side: Side) -> None:
    client = TestClient(create_app(side))
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "side": side.value}


def test_sides_are_separate_applications() -> None:
    family, parent = create_app(Side.FAMILY), create_app(Side.PARENT)
    assert family is not parent
    assert family.state.side is Side.FAMILY
    assert parent.state.side is Side.PARENT


# --- Routes belong to one side (4.3, C2: parent routes are absent on the family port) ---


def router_with(path: str) -> APIRouter:
    """A router with one page, made up for a test."""
    router = APIRouter()

    @router.get(path)
    async def page() -> dict[str, str]:
        return {"page": path}

    return router


def test_a_parent_route_is_not_found_on_the_family_side(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "PARENT_ROUTERS", (router_with("/accounts"),))
    ours = {"origin": "https://192.168.1.50"}
    family = TestClient(create_app(Side.FAMILY, origins=frozenset(ours.values())), headers=ours)
    parent = TestClient(create_app(Side.PARENT))
    assert parent.get("/accounts").status_code == 200
    on_family = family.get("/accounts")
    assert on_family.status_code == 404
    # The same answer as for an address that exists on neither side.
    unknown = family.get("/no-such-page")
    assert (on_family.status_code, on_family.content) == (unknown.status_code, unknown.content)
    for method in ("post", "put", "delete", "head"):
        assert getattr(family, method)("/accounts").status_code == 404


def test_a_family_route_is_not_found_on_the_parent_side(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "FAMILY_ROUTERS", (router_with("/chat"),))
    family, parent = TestClient(create_app(Side.FAMILY)), TestClient(create_app(Side.PARENT))
    assert family.get("/chat").status_code == 200
    assert parent.get("/chat").status_code == 404


def test_each_side_gets_its_own_list_of_routers(monkeypatch: pytest.MonkeyPatch) -> None:
    for_family, for_parent = router_with("/chat"), router_with("/accounts")
    monkeypatch.setattr(web, "FAMILY_ROUTERS", (for_family,))
    monkeypatch.setattr(web, "PARENT_ROUTERS", (for_parent,))
    assert routers_for(Side.FAMILY) == (for_family,)
    assert routers_for(Side.PARENT) == (for_parent,)
    assert routers_for("parent") == (for_parent,)
    with pytest.raises(ValueError):
        routers_for("both")


def test_no_router_is_listed_for_both_sides() -> None:
    assert web.FAMILY_ROUTERS and web.PARENT_ROUTERS
    for family_router in web.FAMILY_ROUTERS:
        assert not any(family_router is parent_router for parent_router in web.PARENT_ROUTERS)


def test_the_open_database_is_kept_for_the_routes(tmp_path: Path) -> None:
    assert create_app(Side.FAMILY).state.db is None
    with Database(tmp_path / "chat.db") as db:
        assert create_app(Side.FAMILY, db).state.db is db
        assert create_app(Side.PARENT, db).state.db is db


def test_no_interactive_api_pages() -> None:
    client = TestClient(create_app(Side.FAMILY))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# --- Errors (ARCHITECTURE.md 7.6: error pages are generic; details go to the log only) ---

# Made up for the test: a marker, then words such as a child might type.
TAGGED_TEXT = "TAGGED-SECRET what the child typed"


@pytest.mark.parametrize("side", list(Side))
def test_an_unhandled_error_gives_a_generic_page_and_is_logged_without_its_text(
    side: Side,
) -> None:
    app = create_app(side)

    @app.get("/fails")
    async def fails() -> None:
        raise ValueError(TAGGED_TEXT)

    client = TestClient(app, raise_server_exceptions=False)
    with capture() as records:
        response = client.get("/fails", params={"q": TAGGED_TEXT})

    assert response.status_code == 500
    assert response.text == "Something went wrong."
    assert response.headers["content-type"].startswith("text/plain")
    assert "TAGGED" not in response.text

    assert len(records) == 1
    assert records[0]["event"] == "request_failed"
    assert records[0]["level"] == "error"
    assert records[0]["fields"] == {"side": side.value}
    assert records[0]["exception"]["type"] == "ValueError"
    assert records[0]["exception"]["module"] == __name__
    written = json.dumps(records)
    assert "TAGGED" not in written
    assert "child typed" not in written


def test_an_error_in_a_route_that_is_not_async_is_handled_the_same_way() -> None:
    app = create_app(Side.PARENT)

    @app.get("/fails")
    def fails() -> None:
        raise KeyError(TAGGED_TEXT)

    client = TestClient(app, raise_server_exceptions=False)
    with capture() as records:
        response = client.get("/fails")
    assert response.status_code == 500
    assert response.text == "Something went wrong."
    assert [record["exception"]["type"] for record in records] == ["KeyError"]
    assert "TAGGED" not in json.dumps(records)


def test_a_page_that_does_not_exist_is_not_an_error_in_the_log() -> None:
    client = TestClient(create_app(Side.FAMILY), raise_server_exceptions=False)
    with capture() as records:
        response = client.get("/no-such-page")
    assert response.status_code == 404
    assert records == []
