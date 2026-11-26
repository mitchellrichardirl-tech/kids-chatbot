"""Level A: the PIN and password rules and the bundled lists (ARCHITECTURE.md 7.4).

Every PIN and password here is made up for the test.
"""

import unicodedata

import pytest

from kidschat.accounts import credentials
from kidschat.accounts.credentials import (
    COMMON_PASSWORDS_FILE,
    COMMON_PINS_FILE,
    MAX_PASSWORD_LENGTH,
    PARENT_PASSWORD_RULES,
    PASSWORD_RULES,
    PIN_RULES,
    PIN_SUMMARY,
    TOO_EASY_MESSAGE,
    RuleId,
    check,
    check_parent_password,
    check_password,
    check_pin,
    common_passwords,
    common_pins,
    is_common_password,
    is_simple_sequence,
    normalise,
    rules_for,
    summary_for,
)
from kidschat.archive.schema import CredentialKind
from kidschat.logs import Sensitive

pytestmark = pytest.mark.unit


def pin_fails(pin: str) -> set[RuleId]:
    return set(check_pin(Sensitive(pin)).failed_ids)


def password_fails(password: str) -> set[RuleId]:
    return set(check_password(Sensitive(password)).failed_ids)


def parent_fails(password: str) -> set[RuleId]:
    return set(check_parent_password(Sensitive(password)).failed_ids)


# --- PINs ------------------------------------------------------------------------------


@pytest.mark.parametrize("pin", ["4739", "5839", "27491", "730519", "8264913", "60382751"])
def test_a_good_pin_of_4_to_8_digits_passes(pin: str) -> None:
    result = check_pin(Sensitive(pin))
    assert result.ok
    assert result.failed == ()


@pytest.mark.parametrize("pin", ["", "4", "47", "473", "472951836", "4729518360"])
def test_fewer_than_4_or_more_than_8_digits_fail_the_form_rule(pin: str) -> None:
    assert RuleId.PIN_FORM in pin_fails(pin)


def test_the_length_boundaries() -> None:
    assert pin_fails("473") == {RuleId.PIN_FORM}
    assert pin_fails("4739") == set()
    assert pin_fails("47395172") == set()
    assert pin_fails("473951726") == {RuleId.PIN_FORM}


@pytest.mark.parametrize(
    "pin",
    [
        "47a9",  # a letter
        "47 39",  # a space
        " 4739",  # a space before
        "4739\n",  # a line break after
        "-4739",  # a sign
        "+4739",
        "47.39",
        "\u0664\u0667\u0663\u0669",  # Arabic-Indic digits 4739
        "\uff14\uff17\uff13\uff19",  # full-width digits 4739
        "\u0968\u096d\u096f\u096a",  # Devanagari digits
        "4\u00b2739",  # a superscript two
    ],
)
def test_anything_but_the_ascii_digits_fails_the_form_rule(pin: str) -> None:
    assert RuleId.PIN_FORM in pin_fails(pin)


def test_unicode_digits_are_really_digits_to_python_so_the_test_above_means_something() -> None:
    assert "\u0664\u0667\u0663\u0669".isdigit()
    assert "\uff14\uff17\uff13\uff19".isdecimal()


@pytest.mark.parametrize("pin", ["0000", "1111", "99999", "777777", "3333333", "55555555"])
def test_all_one_digit_fails(pin: str) -> None:
    assert RuleId.PIN_NOT_ALL_SAME in pin_fails(pin)


def test_nearly_all_one_digit_passes_that_rule() -> None:
    assert RuleId.PIN_NOT_ALL_SAME not in pin_fails("3334")


@pytest.mark.parametrize(
    "pin",
    [
        "1234",  # the spec's own examples (7.4)
        "4321",
        "2580",
        "0852",  # the keypad column from the bottom
        "0123",
        "3456",
        "6789",
        "9876",
        "5432",
        "12345678",
        "87654321",
        "456789",
        "7890",  # wrapping round from 9 to 0
        "8901",
        "901234",
        "2109",  # wrapping round downwards
        "10987",
    ],
)
def test_simple_sequences_fail(pin: str) -> None:
    assert RuleId.PIN_NOT_A_PATTERN in pin_fails(pin)
    assert is_simple_sequence(pin)


@pytest.mark.parametrize("pin", ["1235", "1243", "2581", "1357", "2468", "4739", "1122", "0258"])
def test_near_sequences_are_not_sequences(pin: str) -> None:
    assert not is_simple_sequence(pin)
    assert RuleId.PIN_NOT_A_PATTERN not in pin_fails(pin)


def test_a_repeated_digit_is_not_counted_as_a_sequence_it_has_its_own_rule() -> None:
    assert not is_simple_sequence("4444")
    assert pin_fails("4444") >= {RuleId.PIN_NOT_ALL_SAME}
    assert RuleId.PIN_NOT_A_PATTERN not in pin_fails("4444")


@pytest.mark.parametrize("pin", ["1004", "2000", "1212", "6969", "1122", "1987", "2014", "121212"])
def test_pins_on_the_common_list_fail(pin: str) -> None:
    assert pin in common_pins()
    assert RuleId.PIN_NOT_COMMON in pin_fails(pin)


def test_every_year_from_1950_to_2030_is_on_the_list() -> None:
    for year in range(1950, 2031):
        assert str(year) in common_pins()
    assert "1949" not in common_pins()
    assert "2031" not in common_pins()


def test_every_failed_rule_is_returned_not_only_the_first() -> None:
    # 1111: all the same and on the list. 1234: a sequence and on the list.
    assert pin_fails("1111") == {RuleId.PIN_NOT_ALL_SAME, RuleId.PIN_NOT_COMMON}
    assert pin_fails("1234") == {RuleId.PIN_NOT_A_PATTERN, RuleId.PIN_NOT_COMMON}
    # Too long and all the same.
    assert pin_fails("000000000") == {RuleId.PIN_FORM, RuleId.PIN_NOT_ALL_SAME}


def test_failed_rules_come_in_the_order_the_page_shows_them() -> None:
    result = check_pin(Sensitive("123456789"))
    order = [rule.id for rule in PIN_RULES]
    assert list(result.failed_ids) == sorted(result.failed_ids, key=order.index)


def test_the_pin_rules_are_stated_in_the_words_of_the_spec() -> None:
    assert PIN_SUMMARY == (
        "4 to 8 numbers. Not all the same number, and not an easy pattern like 1234."
    )
    assert summary_for(CredentialKind.PIN) == PIN_SUMMARY
    assert [rule.id for rule in rules_for(CredentialKind.PIN)] == [
        RuleId.PIN_FORM,
        RuleId.PIN_NOT_ALL_SAME,
        RuleId.PIN_NOT_A_PATTERN,
        RuleId.PIN_NOT_COMMON,
    ]


def test_a_common_choice_is_marked_with_the_words_of_the_spec() -> None:
    assert TOO_EASY_MESSAGE == "That one is too easy to guess — try another."
    (failed,) = check_pin(Sensitive("1004")).failed
    assert failed.message == TOO_EASY_MESSAGE
    (failed,) = check_password(Sensitive("sunshine")).failed
    assert failed.message == TOO_EASY_MESSAGE


# --- Chat-account passwords -------------------------------------------------------------


def test_password_length_boundary_7_and_8() -> None:
    assert password_fails("xq7#mvb") == {RuleId.PASSWORD_LENGTH}
    assert password_fails("xq7#mvbz") == set()


def test_there_are_no_composition_rules() -> None:
    for password in ("zqxwvkpt", "93817264", "  zq x7 w", "!!??##$$", "élan vital"):
        assert password_fails(password) == set(), password


def test_spaces_count_towards_the_length() -> None:
    assert password_fails("ab cd ef") == set()
    assert password_fails(" qzx ") == {RuleId.PASSWORD_LENGTH}


@pytest.mark.parametrize(
    "password", ["password", "PASSWORD", "PassWord", "  password  ", "iloveyou"]
)
def test_a_password_on_the_common_list_fails_in_any_case_and_with_spaces_around(
    password: str,
) -> None:
    assert password_fails(password) == {RuleId.PASSWORD_NOT_COMMON}
    assert is_common_password(Sensitive(password))


def test_a_common_password_with_spaces_inside_is_not_the_common_one() -> None:
    assert not is_common_password(Sensitive("pass word"))


def test_a_short_common_password_fails_both_rules() -> None:
    assert password_fails("monkey") == {RuleId.PASSWORD_LENGTH}  # shorter ones are not listed
    assert password_fails("Qwerty1") == {RuleId.PASSWORD_LENGTH}


def test_the_maximum_length_is_enforced_but_not_among_the_rules_shown() -> None:
    for shown in (PIN_RULES, PASSWORD_RULES, PARENT_PASSWORD_RULES):
        assert credentials.PASSWORD_NOT_TOO_LONG not in shown


def no_pattern(length: int) -> str:
    """A made-up password of the given length that is no repeat and no run."""
    return "".join(chr(ord("a") + (n * 7 + n // 26) % 26) for n in range(length))


def test_the_maximum_length() -> None:
    assert password_fails(no_pattern(MAX_PASSWORD_LENGTH)) == set()
    assert password_fails(no_pattern(MAX_PASSWORD_LENGTH + 1)) == {RuleId.PASSWORD_NOT_TOO_LONG}
    assert MAX_PASSWORD_LENGTH == 256


def test_length_is_counted_after_nfc_normalisation() -> None:
    # Seven letters, one of which is "é" typed as e + a combining accent: eight code
    # points before normalisation, seven after. It is too short.
    decomposed = "caf" + "e\u0301" + "xyz"
    assert len(decomposed) == 8
    assert len(unicodedata.normalize("NFC", decomposed)) == 7
    assert password_fails(decomposed) == {RuleId.PASSWORD_LENGTH}
    assert password_fails(decomposed + "q") == set()


def test_normalise_gives_the_same_form_for_both_ways_of_typing_an_accent() -> None:
    composed = "Siobh\u00e1n-2014!"
    decomposed = "Siobha\u0301n-2014!"
    assert composed != decomposed
    assert normalise(composed) == normalise(decomposed) == composed


def test_a_common_password_typed_with_a_decomposed_accent_is_still_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(credentials, "common_passwords", lambda: frozenset({"crème brûlée"}))
    assert is_common_password(Sensitive("CRE\u0300ME BRU\u0302LE\u0301E"))


@pytest.mark.parametrize(
    "password",
    [
        "00000000",
        "aaaaaaaa",
        "zzzzzzzz",
        "ZZZZZZZZZZ",
        "        ",  # eight spaces
        "	       ",  # all white space of other kinds
        "12121212",
        "12341234",
        "123123123",
        "abcabcab",  # the last repeat cut short
        "xyzwxyzw",
        "abcdefgh",
        "ABCDEFGH",
        "hgfedcba",
        "87654321",
        "123456789",
        "78901234",  # digits wrap round as in a PIN sequence
        "11223344",  # an 8-digit entry of the PIN list
        "  12121212  ",
    ],
)
def test_obvious_patterns_are_too_easy_like_the_list(password: str) -> None:
    assert password_fails(password) == {RuleId.PASSWORD_NOT_COMMON}
    assert credentials.is_too_easy_password(Sensitive(password))


@pytest.mark.parametrize(
    "password",
    ["abcdefgi", "abab abab", "12121213", "abcde-fgh", "yzabcdef", "1357abce", "aaaaaaab"],
)
def test_near_patterns_are_not_refused(password: str) -> None:
    assert password_fails(password) == set()


def test_the_pattern_helpers() -> None:
    assert credentials.is_repeated_unit("abababab")
    assert credentials.is_repeated_unit("aaaa")
    assert not credentials.is_repeated_unit("abcdeabcde")  # a unit of 5 is not short
    assert not credentials.is_repeated_unit("a")
    assert credentials.is_run("mnopqrs")
    assert not credentials.is_run("yza")  # letters do not wrap round
    assert not credentials.is_run("a")
    assert not credentials.is_run("9:;<")  # neither digits nor letters


def test_the_parent_password_is_not_checked_for_patterns() -> None:
    for pattern in ("000000000000", "abcdefghijkl", "121212121212", "            "):
        assert parent_fails(pattern) == set()


def test_normalise_is_nfc_not_nfkc() -> None:
    # NFKC would turn these compatibility characters into others; NFC keeps them.
    for kept in ("ﬁ", "Ｈ", "①", "ℌ"):  # fi ligature, full-width H, ①, ℌ
        assert normalise(kept) == kept
    assert password_fails("ﬁrst-zq7") == set()
    assert normalise("ﬁrst-zq7") != "first-zq7"


# --- The parent password --------------------------------------------------------------


def test_parent_password_length_boundary_11_and_12() -> None:
    assert parent_fails("kq7#mvbz.Lp") == {RuleId.PARENT_PASSWORD_LENGTH}
    assert parent_fails("kq7#mvbz.Lpw") == set()


@pytest.mark.parametrize("listed", ["qwerty123456", "leavemealone", "1qaz2wsx3edc"])
def test_the_parent_password_is_not_checked_against_the_common_list(listed: str) -> None:
    # On the list, and long enough: it passes (7.4, "its single rule").
    assert listed in common_passwords()
    assert parent_fails(listed) == set()
    assert password_fails(listed) == {RuleId.PASSWORD_NOT_COMMON}  # refused for a child


def test_the_parent_password_has_a_maximum_length_too() -> None:
    assert parent_fails("p" * (MAX_PASSWORD_LENGTH + 1)) == {RuleId.PASSWORD_NOT_TOO_LONG}


def test_the_parent_rules_are_stated_as_a_single_rule() -> None:
    assert summary_for(CredentialKind.PASSWORD, parent=True) == (
        "At least 12 characters, anything allowed."
    )
    assert rules_for(CredentialKind.PASSWORD, parent=True) == PARENT_PASSWORD_RULES
    assert [rule.id for rule in PARENT_PASSWORD_RULES] == [RuleId.PARENT_PASSWORD_LENGTH]
    with pytest.raises(ValueError, match="password"):
        rules_for(CredentialKind.PIN, parent=True)
    with pytest.raises(ValueError):
        check(CredentialKind.PIN, Sensitive("47395172"), parent=True)


def test_check_picks_the_rules_by_kind() -> None:
    assert check(CredentialKind.PIN, Sensitive("4739")).ok
    assert not check(CredentialKind.PIN, Sensitive("zq7#mvbx")).ok
    assert check(CredentialKind.PASSWORD, Sensitive("zq7#mvbx")).ok
    assert not check(CredentialKind.PASSWORD, Sensitive("zq7#mvbx"), parent=True).ok
    assert rules_for(CredentialKind.PASSWORD) == PASSWORD_RULES


@pytest.mark.parametrize(
    ("plain", "member"), [("pin", CredentialKind.PIN), ("password", CredentialKind.PASSWORD)]
)
def test_a_kind_given_as_its_plain_name_works_exactly_like_the_member(
    plain: str, member: CredentialKind
) -> None:
    """A form sends "pin" or "password" as plain text."""
    assert rules_for(plain) == rules_for(member)  # type: ignore[arg-type]
    assert summary_for(plain) == summary_for(member)  # type: ignore[arg-type]
    for secret in ("4827", "48271593", "zq7#mvbx", "1234", "password"):
        assert check(plain, Sensitive(secret)) == check(member, Sensitive(secret))  # type: ignore[arg-type]
    assert check("pin", Sensitive("48271593")).ok  # type: ignore[arg-type]
    assert check("pin", Sensitive("zq7#mvbx")).failed_ids == (RuleId.PIN_FORM,)  # type: ignore[arg-type]
    assert check("password", Sensitive("4827")).failed_ids == (RuleId.PASSWORD_LENGTH,)  # type: ignore[arg-type]
    assert rules_for("password", parent=True) == PARENT_PASSWORD_RULES  # type: ignore[arg-type]


@pytest.mark.parametrize("unknown", ["PIN", "Pin", "card", "", "pin "])
def test_an_unknown_kind_is_refused(unknown: str) -> None:
    with pytest.raises(ValueError):
        check(unknown, Sensitive("4827"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        rules_for(unknown)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        summary_for(unknown)  # type: ignore[arg-type]


# --- The rules as data for the pages ---------------------------------------------------


def test_every_rule_has_a_unique_identifier_and_a_short_plain_message() -> None:
    every_rule = {*PIN_RULES, *PASSWORD_RULES, *PARENT_PASSWORD_RULES}
    every_rule.add(credentials.DIFFERENT_FROM_CURRENT)
    every_rule.add(credentials.PASSWORD_NOT_TOO_LONG)
    ids = [rule.id for rule in every_rule]
    assert len(ids) == len(set(ids)) == len(RuleId)
    for rule in every_rule:
        assert 0 < len(rule.message) <= 60
        assert rule.message[0].isupper() or rule.message[0].isdigit()
        assert rule.message.rstrip().endswith((".", "another."))


def test_checking_reveals_nothing_when_printed() -> None:
    result = check_pin(Sensitive("1004"))
    assert "1004" not in repr(result)
    assert "1004" not in str(result)


# --- The list files ---------------------------------------------------------------------


def entries(path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def test_the_common_password_file_says_where_it_came_from_and_its_licence() -> None:
    text = COMMON_PASSWORDS_FILE.read_text(encoding="utf-8")
    header = "\n".join(line for line in text.splitlines() if line.startswith("#"))
    assert "zxcvbn" in header
    assert "4.5.0" in header
    assert "MIT" in header
    assert "Copyright (c) 2016 Daniel Wolf" in header


def test_the_common_password_file_is_lower_case_8_or_more_characters_without_repeats() -> None:
    listed = entries(COMMON_PASSWORDS_FILE)
    assert len(listed) > 10_000
    assert len(listed) == len(set(listed))
    for entry in listed:
        assert len(entry) >= 8
        assert entry == entry.lower() == entry.strip()
        assert entry == unicodedata.normalize("NFC", entry)
    assert common_passwords() == frozenset(listed)


def test_the_common_password_file_is_small_enough_to_send_to_a_browser() -> None:
    assert COMMON_PASSWORDS_FILE.stat().st_size < 150_000


def test_the_common_password_list_holds_the_well_known_ones() -> None:
    for known in ("password", "12345678", "iloveyou", "sunshine", "football", "qwertyuiop"):
        assert known in common_passwords()


def test_the_common_pin_file_says_how_it_was_made_and_holds_digits_only() -> None:
    text = COMMON_PINS_FILE.read_text(encoding="utf-8")
    assert text.startswith("# Common PINs")
    assert "How it was made" in text
    listed = entries(COMMON_PINS_FILE)
    assert len(listed) == len(set(listed))
    for entry in listed:
        assert entry.isascii() and entry.isdigit()
        assert 4 <= len(entry) <= 8
    for known in ("1234", "1111", "0000", "1212", "7777", "1004", "2000", "4444", "2222", "6969"):
        assert known in common_pins()
    for known in ("123456", "654321", "121212", "112233"):
        assert known in common_pins()
