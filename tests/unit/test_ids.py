"""Level A: random identifiers (ARCHITECTURE.md 5.1, "Identifiers")."""

import re

import pytest

from kidschat.ids import ID_BYTES, ID_LENGTH, is_id, new_id

pytestmark = pytest.mark.unit


def test_an_identifier_is_128_bits_as_32_lowercase_hex_characters() -> None:
    assert ID_BYTES * 8 == 128
    assert ID_LENGTH == 32
    for _ in range(100):
        value = new_id()
        assert isinstance(value, str)
        assert re.fullmatch(r"[0-9a-f]{32}", value)


def test_a_new_identifier_is_valid() -> None:
    for _ in range(100):
        assert is_id(new_id())


def test_ten_thousand_identifiers_are_all_different() -> None:
    values = [new_id() for _ in range(10_000)]
    assert len(set(values)) == 10_000


def test_identifiers_use_all_sixteen_hex_digits() -> None:
    # A weak check that the output is not constant or badly skewed.
    seen = set("".join(new_id() for _ in range(200)))
    assert seen == set("0123456789abcdef")


def test_identifiers_come_from_the_secure_random_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """new_id() asks the ``secrets`` module for 16 bytes and returns what it is given."""
    asked_for: list[int] = []

    def token_hex(nbytes: int) -> str:
        asked_for.append(nbytes)
        return "0123456789abcdef" * 2

    monkeypatch.setattr("kidschat.ids.secrets.token_hex", token_hex)
    assert new_id() == "0123456789abcdef0123456789abcdef"
    assert asked_for == [16]


def test_every_position_of_an_identifier_varies() -> None:
    """No character is fixed or drawn from a few values, as a version digit or a time would be.

    Over 4,000 identifiers each of the 32 positions shows all sixteen digits. (The chance of a
    truly random digit missing from one position is about one in 10 to the power 109.)
    """
    values = [new_id() for _ in range(4_000)]
    for position in range(ID_LENGTH):
        seen = {value[position] for value in values}
        assert seen == set("0123456789abcdef"), position


@pytest.mark.parametrize(
    "value",
    [
        "0" * 32,
        "f" * 32,
        "0123456789abcdef0123456789abcdef",
    ],
)
def test_good_values_are_accepted(value: str) -> None:
    assert is_id(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0" * 31,
        "0" * 33,
        "0123456789ABCDEF0123456789ABCDEF",  # upper case
        "g" * 32,  # not hexadecimal
        "0" * 32 + "\n",  # a line end after a good value
        " " + "0" * 31,
        "0" * 16 + "-" + "0" * 15,
        "01234567-89ab-cdef-0123-456789abcdef",  # the dashed form is not ours
        "../" + "0" * 29,
        "\u0660" * 32,  # digits, but not the ASCII ones
        None,
        0,
        int("1" * 32),
        b"0" * 32,
        ["0" * 32],
    ],
)
def test_bad_values_are_rejected(value: object) -> None:
    assert not is_id(value)
