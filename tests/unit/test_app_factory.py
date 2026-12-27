"""Level A: the application factory (ARCHITECTURE.md 4.3, C2)."""

import pytest
from fastapi.testclient import TestClient

from kidschat.web import Side, create_app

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


def test_no_interactive_api_pages() -> None:
    client = TestClient(create_app(Side.FAMILY))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
