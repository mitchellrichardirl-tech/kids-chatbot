"""Level A: the page's rules and the server's rules agree (ARCHITECTURE.md 7.4).

"The checks run in the page, against the same bundled lists the server uses; the server
repeats them on saving. A choice is never rejected after saving with a message that does
not name the rule." So a PIN or password that the page ticks must be one the server
takes, and the other way round. The page's checks are JavaScript
(app/kidschat/pages/static/rules.js); they are run here in a JavaScript engine (the
`quickjs` package) on the same PINs and passwords as the server's checks
(kidschat.accounts.credentials), with the same two list files, and every answer is
compared.
"""

import json
import random
from pathlib import Path

import pytest
import quickjs

from kidschat.accounts import credentials
from kidschat.accounts.service import _same
from kidschat.logs import Sensitive

pytestmark = pytest.mark.unit

RULES_JS = Path(credentials.__file__).parents[1] / "pages" / "static" / "rules.js"


@pytest.fixture(scope="module")
def page() -> quickjs.Context:
    """The page's rules, with the two lists read from the server's own files."""
    context = quickjs.Context()
    context.eval(RULES_JS.read_text(encoding="utf-8"))
    context.set("pinsText", credentials.COMMON_PINS_FILE.read_text(encoding="utf-8"))
    context.set("passwordsText", credentials.COMMON_PASSWORDS_FILE.read_text(encoding="utf-8"))
    context.eval(
        "var lists = { pins: kidschatRules.readList(pinsText),"
        " passwords: kidschatRules.readList(passwordsText) };"
        "function checkAll(kind, values) {"
        "  return JSON.stringify(JSON.parse(values).map(function (value) {"
        "    return kidschatRules.check(kind, value, lists); })); }"
        "function sameAll(pairs) {"
        "  return JSON.stringify(JSON.parse(pairs).map(function (pair) {"
        "    return kidschatRules.same(pair[0], pair[1]); })); }"
    )
    return context


def by_the_page(page: quickjs.Context, kind: str, values: list[str]) -> list[list[str]]:
    return json.loads(page.eval(f"checkAll({json.dumps(kind)}, {json.dumps(json.dumps(values))})"))


def by_the_server(kind: str, values: list[str]) -> list[list[str]]:
    return [list(credentials.check(kind, Sensitive(value)).failed_ids) for value in values]


def differences(kind: str, values: list[str], page: quickjs.Context) -> list[tuple]:
    pairs = zip(values, by_the_page(page, kind, values), by_the_server(kind, values), strict=True)
    return [(value, seen, expected) for value, seen, expected in pairs if seen != expected]


def test_the_page_reads_the_lists_as_the_server_does(page: quickjs.Context) -> None:
    assert page.eval("lists.pins.size") == len(credentials.common_pins())
    assert page.eval("lists.passwords.size") == len(credentials.common_passwords())
    assert page.eval('lists.pins.has("1234") && lists.passwords.has("password")') is True
    assert page.eval('lists.pins.has("# Common PINs") || lists.passwords.has("")') is False


def test_a_list_file_with_other_line_endings_is_still_read_alike(
    page: quickjs.Context, tmp_path: Path
) -> None:
    """The two files end their lines with a plain new line; if one ever does not, the
    page must still find in it what the server finds."""
    text = "# made up\n1357\r\n2468\r\r# not this\n\n9753\x0b8642\x0c31\x1c32\x1d33\x1e34\x8535"
    text += "\u202836\u202937 38\t39\n #40\n41\x1f42\u300043\u180e44\n"  # the last: one entry
    (tmp_path / "list.txt").write_text(text, encoding="utf-8", newline="")
    by_the_server = credentials._read_list(tmp_path / "list.txt")
    page.set("madeUp", text)
    by_the_page = json.loads(
        page.eval("JSON.stringify(Array.from(kidschatRules.readList(madeUp)))")
    )
    assert sorted(by_the_page) == sorted(by_the_server)
    assert len(by_the_server) == 13
    for file in (credentials.COMMON_PINS_FILE, credentials.COMMON_PASSWORDS_FILE):
        assert not file.read_bytes().startswith(b"\xef\xbb\xbf")  # a browser would drop the mark


def test_every_pin_of_four_digits_is_judged_alike(page: quickjs.Context) -> None:
    pins = [f"{number:04d}" for number in range(10_000)]
    assert differences("pin", pins, page) == []
    refused = sum(1 for failed in by_the_server("pin", pins) if failed)
    assert 100 < refused < 1000  # the rules refuse some and take most


def test_pins_of_other_lengths_and_things_that_are_not_pins_are_judged_alike(
    page: quickjs.Context,
) -> None:
    chance = random.Random(20261126)  # noqa: S311 - made-up test data, not a secret
    pins = ["", "1", "12", "123", "123456789", "12345678", "87654321", "78901234", "09876"]
    pins += sorted(credentials.common_pins())
    pins += [
        "".join(chance.choice("0123456789") for _ in range(n)) for n in range(9) for _ in range(300)
    ]
    pins += [digit * n for digit in "0123456789" for n in range(1, 10)]
    pins += ["12 34", " 1234", "1234 ", "12a4", "１２３４", "٤٣٢١", "12.4", "-123", "+1234", "1e10"]
    pins += ["1234\n", "\n1234", "12\x0034", "😀😀😀😀", "abcd", "2580", "0852", "25800", "5802"]
    assert differences("pin", pins, page) == []


def test_every_common_password_and_its_variants_are_judged_alike(page: quickjs.Context) -> None:
    common = sorted(credentials.common_passwords())
    variants = common + [entry.upper() for entry in common[::7]]
    variants += [f"  {entry}  " for entry in common[::11]] + [entry + "x" for entry in common[::13]]
    variants += [entry.title() for entry in common[::17]] + [
        f"\t{entry}\n" for entry in common[::19]
    ]
    assert differences("password", variants, page) == []
    assert all(failed == ["password_not_common"] for failed in by_the_server("password", common))
    # Every kind of space that the server takes off before looking in the list, and letters
    # of another width that it does not take for the same (it normalises to NFC, no further).
    spaces = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    spaces += "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
    around = [f"{space}password{space}" for space in spaces]
    around += [f"{space}password" for space in spaces] + [f"password{space}" for space in spaces]
    around += ["\u200bpassword\u200b", "\ufeffpassword", "\u180epassword", "pass\u2003word"]
    around += [
        "ｐａｓｓｗｏｒｄ",
        "ＡＢＣＤＥＦＧＨ",
        "１２３４５６７８",
        "ﬁreﬁghter",
        "pa\u00adssword",
    ]
    assert differences("password", around, page) == []
    on_the_list = [
        failed == ["password_not_common"] for failed in by_the_server("password", around)
    ]
    assert on_the_list[: 3 * len(spaces)] == [True] * (3 * len(spaces))
    assert not any(on_the_list[3 * len(spaces) :])
    # A common PIN is no better for being called a password (both lists are looked at).
    pins = sorted(credentials.common_pins())
    assert differences("password", pins + [f" {pin} " for pin in pins], page) == []
    assert all("password_not_common" in failed for failed in by_the_server("password", pins))


def test_lengths_patterns_and_odd_characters_are_judged_alike(page: quickjs.Context) -> None:
    chance = random.Random(20261126)  # noqa: S311 - made-up test data, not a secret
    letters = "abcdefghijklmnopqrstuvwxyzABCXYZ0123456789 _-!é😀ßİΣσ"
    passwords = [
        "",
        " ",
        "        ",
        "\t\n\r\x0b\x0c",
        "\x1c\x1d\x1e\x1f\x85\xa0",
        "\u2003" * 9,
        "\ufeff" * 8,
    ]
    passwords += ["a" * n for n in (1, 7, 8, 9, 255, 256, 257, 300)]
    passwords += [
        "é" * 8,
        "e\u0301" * 4,
        "e\u0301" * 8,
        "😀" * 7,
        "😀" * 8,
        "😀a" * 4,
        "İ" * 8,
        "ΣΣΣΣΣΣΣΣ",
        "ὈΔΥΣΣΕΎΣ",
    ]
    passwords += [
        "abcdefgh",
        "hgfedcba",
        "ABCDEFGH",
        "abcdefgi",
        "stuvwxyz",
        "yzabcdef",
        "xyzabcde",
    ]
    passwords += [
        "12345678",
        "87654321",
        "78901234",
        "21098765",
        "11223344",
        "12121212",
        "12341234",
    ]
    passwords += [
        "123123123",
        "abcabcab",
        "abcdabcdabcd",
        "abcdeabcde",
        "ab ab ab ab",
        "Aa" * 4,
        "aA" * 4,
    ]
    passwords += [
        " abcdefgh ",
        "\u00a0abcdefgh\u00a0",
        "\x85abcdefgh\x85",
        "\ufeffabcdefgh",
        "\u200babcdefgh",
    ]
    passwords += [
        "quiet-harbour-lamp",
        "correct horse battery staple",
        "Tr0ub4dor&3",
        "pässwörd",
        "PASSWORD",
        " Password ",
    ]
    for _ in range(4000):
        length = chance.choice((0, 1, 4, 7, 8, 8, 9, 12, 20))
        passwords.append("".join(chance.choice(letters) for _ in range(length)))
    for _ in range(1000):
        unit = "".join(chance.choice(letters) for _ in range(chance.randint(1, 5)))
        passwords.append((unit * 10)[: chance.randint(2, 14)])
    assert differences("password", passwords, page) == []


def test_the_same_as_the_one_you_have_now_is_judged_alike(page: quickjs.Context) -> None:
    pairs = [
        ("1234", "1234"), ("1234", "1235"), ("é", "e\u0301"), ("e\u0301x", "éx"), ("A", "a"),
        (" a", "a"), ("😀", "😀"), ("", ""), ("ﬁ", "fi"), ("Å", "\u212b"),
    ]  # fmt: skip
    seen = json.loads(page.eval(f"sameAll({json.dumps(json.dumps(pairs))})"))
    assert seen == [_same(Sensitive(first), Sensitive(second)) for first, second in pairs]
