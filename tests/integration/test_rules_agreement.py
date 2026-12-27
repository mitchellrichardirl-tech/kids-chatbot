"""Level B: the rules in the page and the rules on the server give the same answers
(ARCHITECTURE.md 7.4: "The checks run in the page, against the same bundled lists the
server uses; the server repeats them on saving") — BACKLOG.md M1-13.

The page's own script, ``pages/static/rules.js``, is run with Node.js over the data the
server sends the page (``credentials.for_the_page``) and thousands of candidate PINs and
passwords; each answer is compared with ``credentials.check``. The test is skipped where
there is no ``node`` (the dev container has one from its next rebuild on). Every PIN
and password here is made up or taken from the bundled lists.
"""

import itertools
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from kidschat.accounts import credentials
from kidschat.logs import Sensitive

pytestmark = pytest.mark.integration

RULES_JS = Path(__file__).parents[2] / "app/kidschat/pages/static/rules.js"
NODE = shutil.which("node")

RUNNER = """
const fs = require("fs");
const rules = require(process.argv[2]);
const lists = rules.prepare(JSON.parse(fs.readFileSync(process.argv[3], "utf8")));
const cases = JSON.parse(fs.readFileSync(process.argv[4], "utf8"));
const answers = cases.map(([kind, secret]) => rules.check(kind, secret, lists));
fs.writeFileSync(process.argv[5], JSON.stringify(answers));
"""


def by_the_page(cases: list[tuple[str, str]], folder: Path) -> list[list[str]]:
    """The answers of rules.js for these cases, run as the page runs it."""
    assert NODE is not None
    (folder / "runner.js").write_text(RUNNER, encoding="utf-8")
    (folder / "data.json").write_text(json.dumps(credentials.for_the_page()), encoding="utf-8")
    (folder / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    subprocess.run(  # noqa: S603 - node, on files this test has just written
        [
            NODE,
            str(folder / "runner.js"),
            str(RULES_JS),
            str(folder / "data.json"),
            str(folder / "cases.json"),
            str(folder / "answers.json"),
        ],
        check=True,
        timeout=120,
    )
    return json.loads((folder / "answers.json").read_text(encoding="utf-8"))


def by_the_server(kind: str, secret: str) -> list[str]:
    if kind == "parent":  # the parent password (M1-16b): its single rule (7.4)
        checked = credentials.check("password", Sensitive(secret), parent=True)
    else:
        checked = credentials.check(kind, Sensitive(secret))
    return [rule_id.value for rule_id in checked.failed_ids]


def pins() -> list[str]:
    every_short_one = [
        "".join(d) for n in range(6) for d in itertools.product("0123456789", repeat=n)
    ]
    chosen = random.Random(7)
    longer = [
        "".join(chosen.choices("0123456789", k=n)) for n in (6, 7, 8, 9, 12) for _ in range(400)
    ]
    shaped = [
        "123456", "654321", "7890123", "0987654", "12345678", "87654321", "123456789", "2580",
        "0852", "25800", "111111", "00000000", "121212", "20262026", "19901990", "5683", "1357",
        "12 34", " 1234", "1234 ", "12a4", "١٢٣٤", "１２３４", "12.4", "-1234", "+1234", "1e10",
    ]  # fmt: skip
    return every_short_one + longer + shaped + sorted(credentials.common_pins())


def passwords() -> list[str]:
    chosen = random.Random(11)
    from_the_list = chosen.sample(sorted(credentials.common_passwords()), 1500)
    letters = "abcdefghijklmnopqrstuvwxyz0123456789 -_!é"
    made_up = ["".join(chosen.choices(letters, k=chosen.randint(0, 14))) for _ in range(1500)]
    shaped = [
        "", " ", "        ", "\t\n", "password", "Password", " PASSWORD ", "password1", "passw0rd!",
        "abcdefgh", "hgfedcba", "abcdefghijklmnopqrstuvwxyz", "zyxwvuts", "bcdefghi", "abcdefgi",
        "ABCDEFGH", "12345678", "87654321", "90123456", "01234567", "12121212", "abcabcab",
        "abcdabcd", "abcdeabcde", "aaaaaaaa", "aaaaaaab", "éééééééé", "ééééééé",
        "é" * 7 + "e\u0301",
        "e\u0301" * 8, "e\u0301" * 4, "quiet-harbour-lamp", "correct horse battery", "20262026",
        "19901990", "11111111", "1234567", "x" * 255, "x" * 256, "x" * 257, "xy" * 128, "xy" * 129,
        "😀" * 8, "😀" * 7, "😀😃" * 4, "😀😃😄" * 3, "😀😃😄🙂" * 2 + "😀",
        "İstanbul1", "STRASSE ß", "ǅungla12", "pass word", "p",
        "qwertyui", "qwerty123", "letmein1", "iloveyou", "İİİİİİİİ", "ＡＢＣＤＥＦＧＨ",
        "a\u00a0b\u00a0c\u00a0d", "\u00a0password\u00a0", "\u3000password\u3000", "password\n",
        "\ufeffpassword", "password\ufeff", "\u200bpassword", "\x1fpassword\x1c", "\x85password",
        "\u2028password\u2029", "\u1680password\u205f", "\u180epassword", "\x0bpassword\x0c",
    ]  # fmt: skip
    spaces = [
        chr(code) for code in range(0x3100) if chr(code).isspace() or code in (0xFEFF, 0x200B)
    ]
    shaped += [space + "password" + space for space in spaces]
    as_long_as_a_password = [p for p in sorted(credentials.common_pins()) if len(p) >= 8]
    made_up += ["".join(chosen.choices("0123456789", k=8)) for _ in range(300)]
    return (
        from_the_list
        + [p.upper() for p in from_the_list[:200]]
        + made_up
        + shaped
        + as_long_as_a_password
    )


def parent_passwords() -> list[str]:
    """Around the parent password's one rule: 12 characters, counted after NFC (7.4)."""
    return [
        "x" * 11, "x" * 12, "e\u0301" * 11 + "e", "e\u0301" * 12, "é" * 12, "😀" * 11, "😀" * 12,
        " " * 12, "password1234", "x" * 256, "x" * 257, "\t" * 12,
    ]  # fmt: skip


@pytest.mark.skipif(NODE is None, reason="needs Node.js to run the page's script (rules.js)")
def test_the_page_and_the_server_give_the_same_answers(tmp_path: Path) -> None:
    cases = [("pin", pin) for pin in pins()] + [("password", word) for word in passwords()]
    cases += [("parent", word) for word in passwords() + parent_passwords()]
    assert len(cases) > 100_000
    answers = by_the_page(cases, tmp_path)
    differ = [
        (kind, secret, page, by_the_server(kind, secret))
        for (kind, secret), page in zip(cases, answers, strict=True)
        if page != by_the_server(kind, secret)
    ]
    assert differ == []


def test_what_the_page_is_sent_is_what_the_server_uses() -> None:
    """One source for the lists and the words (7.4)."""
    sent = credentials.for_the_page()
    assert set(sent["common_pins"]) == credentials.common_pins()
    assert set(sent["common_passwords"]) == credentials.common_passwords()
    assert [rule["id"] for rule in sent["rules"]["pin"]] == [r.id for r in credentials.PIN_RULES]
    assert [rule["message"] for rule in sent["rules"]["pin"]] == [
        "4 to 8 numbers.",
        "Not all the same number.",
        "Not an easy pattern like 1234.",
        "That one is too easy to guess — try another.",
    ]
    assert sent["summary"]["pin"] == (
        "4 to 8 numbers. Not all the same number, and not an easy pattern like 1234."
    )
    assert sent["pin"] == {"min": 4, "max": 8}
    assert sent["password"] == {"min": 8, "max": 256}
    assert sent["parent"] == {"min": 12, "max": 256}
    assert sent["different"]["message"] == "Different from the one you have now."
    # Every rule the server can name when it refuses has its words in what the page is sent.
    named = {rule["id"] for kind in ("pin", "password") for rule in sent["rules"][kind]}
    named.add(sent["different"]["id"])
    for kind in ("pin", "password"):
        for secret in ("", "1", "1111", "1234", "x" * 300, "password"):
            assert set(by_the_server(kind, secret)) <= named
