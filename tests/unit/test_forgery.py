"""Level A: the Origin allowlist and the CSRF token (ARCHITECTURE.md 7.6, 7.3)."""

import hashlib

import pytest

from kidschat.config import parse_config
from kidschat.logs import Sensitive
from kidschat.pages.forgery import allowed_origins, csrf_token
from kidschat.sides import Side

pytestmark = pytest.mark.unit

ADDRESS = "192.168.1.50"


def config(**groups: dict[str, object]) -> object:
    return parse_config({"host": {"address": ADDRESS}, **groups})


def test_the_family_entrance_is_the_host_pcs_address_on_the_home_network() -> None:
    assert allowed_origins(config(), Side.FAMILY) == {"https://192.168.1.50"}


def test_the_local_name_is_allowed_too_when_there_is_one() -> None:
    named = parse_config({"host": {"address": ADDRESS, "local_name": "chat.home.arpa"}})
    assert allowed_origins(named, Side.FAMILY) == {
        "https://192.168.1.50",
        "https://chat.home.arpa",
    }


def test_the_parent_entrance_is_the_host_pc_itself() -> None:
    assert allowed_origins(config(), Side.PARENT) == {
        "https://localhost:8443",
        "https://127.0.0.1:8443",
    }


def test_a_port_other_than_443_is_part_of_the_address() -> None:
    moved = config(ports={"family": 8444, "parent": 443})
    assert allowed_origins(moved, Side.FAMILY) == {"https://192.168.1.50:8444"}
    assert allowed_origins(moved, Side.PARENT) == {"https://localhost", "https://127.0.0.1"}


def test_neither_entrance_allows_the_others_addresses() -> None:
    assert not allowed_origins(config(), Side.FAMILY) & allowed_origins(config(), Side.PARENT)


def test_development_adds_the_apps_own_ports_and_nothing_else_does() -> None:
    ports = config(app={"family_port": 9100, "parent_port": 9200})
    for side, port in ((Side.FAMILY, 9100), (Side.PARENT, 9200)):
        in_production = allowed_origins(ports, side)
        in_development = allowed_origins(ports, side, development=True)
        assert in_development - in_production == {
            f"http://localhost:{port}",
            f"http://127.0.0.1:{port}",
        }
        assert all(origin.startswith("https://") for origin in in_production)


def test_the_token_follows_from_the_identifier_alone() -> None:
    one, other = Sensitive("A" * 43), Sensitive("B" * 43)
    token = csrf_token(one).reveal()
    assert token == csrf_token(Sensitive("A" * 43)).reveal()
    assert token != csrf_token(other).reveal()
    assert str(csrf_token(one)) == "[sensitive]"
    assert len(token) == 43
    assert set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def test_the_token_is_not_the_hash_the_database_keeps() -> None:
    """That hash is stored and not a secret (5.3); the token must not follow from it."""
    identifier = Sensitive("A" * 43)
    stored = hashlib.sha256(identifier.reveal().encode()).hexdigest()
    token = csrf_token(identifier).reveal()
    assert token != stored
    assert token != csrf_token(Sensitive(stored)).reveal()
    # Pinned, so that a change to how it is worked out is noticed.
    assert token == "wAVffg8fNCUkrW-0n439S9RANN2UmriUUfMEofs1zdw"
