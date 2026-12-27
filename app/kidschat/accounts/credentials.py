"""PIN and password rules, with the bundled lists of common PINs and passwords.

ARCHITECTURE.md 7.4 ("Chat-account PINs and passwords", "Rules shown before typing",
"Parent account"), decision 35 in Appendix A:

* A PIN is 4 to 8 digits. A PIN that is all one digit, a simple sequence (1234, 4321,
  2580) or on the bundled list of common PINs is rejected.
* A chat-account password is at least 8 characters, with no composition rules, and is
  rejected if it is on the bundled list of common passwords.
* The parent password is at least 12 characters, anything allowed. That is its single
  rule: it is not checked against the common list (7.4, rationale).

Every rule has a stable identifier and a plain message that a ten-year-old can read. The
pages (BACKLOG.md M1-12) show the rules before anything is typed, tick each one as it is
met, and run the same checks against the same two list files in ``data/``; the server
repeats the checks when a choice is saved. A check returns every rule that failed, not
only the first, so that a refusal always names the rules concerned.

Choices made here where 7.4 is silent:

* A PIN is made of the ASCII digits 0 to 9 only. Other characters that Unicode counts
  as digits (Arabic-Indic or full-width digits, for example), spaces and signs are
  refused by the rule "4 to 8 numbers". The other PIN rules are about digits, so they
  are checked only when the PIN is digits only.
* "A simple sequence" is a run of consecutive digits going up or down by one at each
  step, including runs that wrap round from 9 to 0 or from 0 to 9 (so 7890, 8901, 2109
  and 123456 are all sequences), and the keypad column 2580 and its reverse 0852.
* Passwords are normalised to Unicode NFC before anything else, so that the same
  password typed on two devices that compose accented letters differently is the same
  password. Length is counted in characters (code points) after that. Spaces count, and
  nothing is trimmed, except that the common-list match ignores spaces around the
  password and the difference between capital and small letters.
* A chat-account password is also "too easy to guess" — the same rule and message as
  the list — when it follows one of these patterns, which the list cannot hold (they
  are the ones zxcvbn, the source of the list, finds with its own pattern matchers).
  They are checked on the password in lower case with the spaces around it removed:
    - nothing is left (the password is all spaces);
    - a short unit of 1 to 4 characters repeated to fill it ("aaaaaaaa", "12121212",
      "12341234", "123123123", "abcabcab");
    - a run of digits or of letters a-z going up or down by one at each step
      ("abcdefgh", "87654321"), with digits wrapping round as in a PIN sequence
      ("78901234");
    - an entry of the common PIN list (its 8-digit entries, such as "11223344").
  The parent password is not checked for these: it has its single rule (7.4).
* A password may be at most 256 characters (``MAX_PASSWORD_LENGTH``), so that nobody
  can make the server hash an enormous input. That rule is enforced but is not in the
  lists of rules shown (the parent screen states a single rule, 7.4); the pages use
  it as the field's maximum length instead.

Secrets arrive as ``Sensitive[str]`` (logs.py) and are revealed only inside the checks.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from itertools import pairwise
from pathlib import Path

from kidschat.archive.schema import CredentialKind
from kidschat.logs import Sensitive

DATA_FOLDER = Path(__file__).parent / "data"
COMMON_PINS_FILE = DATA_FOLDER / "common-pins.txt"
COMMON_PASSWORDS_FILE = DATA_FOLDER / "common-passwords.txt"

PIN_MIN_LENGTH = 4
PIN_MAX_LENGTH = 8
PASSWORD_MIN_LENGTH = 8
PARENT_PASSWORD_MIN_LENGTH = 12
MAX_PASSWORD_LENGTH = 256

_ASCII_DIGITS = frozenset("0123456789")

# The keypad column of a phone (2, 5, 8, 0), from the top and from the bottom (7.4).
_KEYPAD_COLUMNS = frozenset({"2580", "0852"})

# The sentences stating the rules, shown above the field before anything is typed. The
# PIN sentence is the one 7.4 gives; the parent one is its "single rule".
PIN_SUMMARY = "4 to 8 numbers. Not all the same number, and not an easy pattern like 1234."
PASSWORD_SUMMARY = "At least 8 letters, numbers or symbols. Not one that is easy to guess."  # noqa: S105
PARENT_PASSWORD_SUMMARY = "At least 12 characters, anything allowed."  # noqa: S105

# The words 7.4 gives for a PIN or password on a common list.
TOO_EASY_MESSAGE = "That one is too easy to guess — try another."


class RuleId(StrEnum):
    """The stable identifier of each rule. The pages use these to tick the rules."""

    PIN_FORM = "pin_form"  # 4 to 8 of the digits 0-9, and nothing else
    PIN_NOT_ALL_SAME = "pin_not_all_same"
    PIN_NOT_A_PATTERN = "pin_not_a_pattern"
    PIN_NOT_COMMON = "pin_not_common"
    PASSWORD_LENGTH = "password_length"  # noqa: S105 - the name of a rule, not a password
    PASSWORD_NOT_TOO_LONG = "password_not_too_long"  # noqa: S105 - as above
    PASSWORD_NOT_COMMON = "password_not_common"  # noqa: S105 - as above
    PARENT_PASSWORD_LENGTH = "parent_password_length"  # noqa: S105 - as above
    DIFFERENT_FROM_CURRENT = "different_from_current"


@dataclass(frozen=True)
class Rule:
    """One rule: its identifier and the words shown to the person choosing."""

    id: RuleId
    message: str


PIN_FORM = Rule(RuleId.PIN_FORM, "4 to 8 numbers.")
PIN_NOT_ALL_SAME = Rule(RuleId.PIN_NOT_ALL_SAME, "Not all the same number.")
PIN_NOT_A_PATTERN = Rule(RuleId.PIN_NOT_A_PATTERN, "Not an easy pattern like 1234.")
PIN_NOT_COMMON = Rule(RuleId.PIN_NOT_COMMON, TOO_EASY_MESSAGE)
PASSWORD_LENGTH = Rule(RuleId.PASSWORD_LENGTH, "At least 8 letters, numbers or symbols.")
PASSWORD_NOT_TOO_LONG = Rule(
    RuleId.PASSWORD_NOT_TOO_LONG, f"No more than {MAX_PASSWORD_LENGTH} characters."
)
PASSWORD_NOT_COMMON = Rule(RuleId.PASSWORD_NOT_COMMON, TOO_EASY_MESSAGE)
PARENT_PASSWORD_LENGTH = Rule(
    RuleId.PARENT_PASSWORD_LENGTH, "At least 12 characters, anything allowed."
)
# Checked when a PIN or password is changed, against the one it replaces (7.4). It is not
# in the lists below because it needs the current one; the service checks it.
DIFFERENT_FROM_CURRENT = Rule(RuleId.DIFFERENT_FROM_CURRENT, "Different from the one you have now.")

# The rules of each kind, in the order the pages show them. The maximum length is
# enforced but not shown (see the top): it is the field's maximum length on the page.
PIN_RULES: tuple[Rule, ...] = (PIN_FORM, PIN_NOT_ALL_SAME, PIN_NOT_A_PATTERN, PIN_NOT_COMMON)
PASSWORD_RULES: tuple[Rule, ...] = (PASSWORD_LENGTH, PASSWORD_NOT_COMMON)
PARENT_PASSWORD_RULES: tuple[Rule, ...] = (PARENT_PASSWORD_LENGTH,)


@dataclass(frozen=True)
class CheckResult:
    """The outcome of checking a PIN or password: every rule it did not meet."""

    failed: tuple[Rule, ...]

    @property
    def ok(self) -> bool:
        """True when every rule is met."""
        return not self.failed

    @property
    def failed_ids(self) -> tuple[RuleId, ...]:
        """The identifiers of the rules that were not met, in the order of the rules."""
        return tuple(rule.id for rule in self.failed)


def rules_for(kind: CredentialKind | str, *, parent: bool = False) -> tuple[Rule, ...]:
    """Return the rules a new PIN or password of this kind must meet, for display.

    ``parent=True`` is for the parent password, which is always a password (7.4). The
    kind may be given as its plain name ("pin" or "password"); anything else raises
    ValueError.
    """
    kind = CredentialKind(kind)
    if parent:
        if kind != CredentialKind.PASSWORD:
            raise ValueError("the parent account uses a password (7.4)")
        return PARENT_PASSWORD_RULES
    return PIN_RULES if kind == CredentialKind.PIN else PASSWORD_RULES


def summary_for(kind: CredentialKind | str, *, parent: bool = False) -> str:
    """Return the sentence stating the rules, shown above the field before typing (7.4)."""
    kind = CredentialKind(kind)
    if parent:
        rules_for(kind, parent=True)  # refuses a PIN for the parent
        return PARENT_PASSWORD_SUMMARY
    return PIN_SUMMARY if kind == CredentialKind.PIN else PASSWORD_SUMMARY


def normalise(secret: str) -> str:
    """Return a PIN or password in Unicode NFC, the form in which it is counted and hashed."""
    return unicodedata.normalize("NFC", secret)


def check(
    kind: CredentialKind | str, secret: Sensitive[str], *, parent: bool = False
) -> CheckResult:
    """Check a new PIN or password of the given kind against the rules of that kind.

    The kind may be given as its plain name ("pin" or "password"), as a form sends it;
    anything else raises ValueError.
    """
    kind = CredentialKind(kind)
    if parent:
        rules_for(kind, parent=True)  # refuses a PIN for the parent
        return check_parent_password(secret)
    if kind == CredentialKind.PIN:
        return check_pin(secret)
    return check_password(secret)


def check_pin(pin: Sensitive[str]) -> CheckResult:
    """Check a new chat-account PIN (7.4). The choices are at the top of this module."""
    value = pin.reveal()
    failed: list[Rule] = []
    digits_only = bool(value) and all(character in _ASCII_DIGITS for character in value)
    if not (digits_only and PIN_MIN_LENGTH <= len(value) <= PIN_MAX_LENGTH):
        failed.append(PIN_FORM)
    if digits_only:
        if len(set(value)) == 1:
            failed.append(PIN_NOT_ALL_SAME)
        if is_simple_sequence(value):
            failed.append(PIN_NOT_A_PATTERN)
        if value in common_pins():
            failed.append(PIN_NOT_COMMON)
    return CheckResult(tuple(failed))


def is_simple_sequence(digits: str) -> bool:
    """Say whether a string of ASCII digits is a simple sequence (7.4), as decided at the top.

    Up or down by one at every step, wrapping round between 9 and 0, or the keypad
    column 2580 / 0852. A repeated digit is not a sequence: it has its own rule.
    """
    if digits in _KEYPAD_COLUMNS:
        return True
    if len(digits) < 2:
        return False
    steps = {(int(after) - int(before)) % 10 for before, after in pairwise(digits)}
    return steps == {1} or steps == {9}  # a step of 9, modulo 10, is "down by one"


def check_password(password: Sensitive[str]) -> CheckResult:
    """Check a new chat-account password (7.4): at least 8 characters, not a common one."""
    value = normalise(password.reveal())
    failed: list[Rule] = []
    if len(value) < PASSWORD_MIN_LENGTH:
        failed.append(PASSWORD_LENGTH)
    if len(value) > MAX_PASSWORD_LENGTH:
        failed.append(PASSWORD_NOT_TOO_LONG)
    if _is_too_easy(value):
        failed.append(PASSWORD_NOT_COMMON)
    return CheckResult(tuple(failed))


def check_parent_password(password: Sensitive[str]) -> CheckResult:
    """Check a new parent password (7.4): at least 12 characters, anything allowed.

    It is not checked against the common list: the parent screen states a single rule,
    so that a password generator can be set to match it.
    """
    value = normalise(password.reveal())
    failed: list[Rule] = []
    if len(value) < PARENT_PASSWORD_MIN_LENGTH:
        failed.append(PARENT_PASSWORD_LENGTH)
    if len(value) > MAX_PASSWORD_LENGTH:
        failed.append(PASSWORD_NOT_TOO_LONG)
    return CheckResult(tuple(failed))


def is_common_password(password: Sensitive[str]) -> bool:
    """Say whether a password is on the common list, ignoring case and surrounding spaces."""
    return _comparable(normalise(password.reveal())) in common_passwords()


def is_too_easy_password(password: Sensitive[str]) -> bool:
    """Say whether a chat-account password is too easy: on the list, or a pattern (top)."""
    return _is_too_easy(normalise(password.reveal()))


def _comparable(normalised: str) -> str:
    """The form in which passwords are compared with the list: trimmed, in lower case."""
    return normalised.strip().lower()


def _is_too_easy(normalised: str) -> bool:
    value = _comparable(normalised)
    return (
        value == ""
        or value in common_passwords()
        or value in common_pins()
        or is_repeated_unit(value)
        or is_run(value)
    )


def is_repeated_unit(value: str) -> bool:
    """Say whether a text is a unit of 1 to 4 characters repeated to fill it (at least twice).

    The last repeat may be cut short: "abcabcab" is "abc" repeated.
    """
    for size in range(1, 5):
        unit = value[:size]
        repeats = -(-len(value) // size)  # rounded up
        if len(value) >= 2 * size and (unit * repeats)[: len(value)] == value:
            return True
    return False


def is_run(value: str) -> bool:
    """Say whether a text is a run of digits or of letters a-z, up or down by one at each step.

    Digits wrap round between 9 and 0, as in a PIN sequence; letters do not.
    """
    if len(value) < 2:
        return False
    if all(character in _ASCII_DIGITS for character in value):
        return is_simple_sequence(value)
    if all("a" <= character <= "z" for character in value):
        steps = {ord(after) - ord(before) for before, after in pairwise(value)}
        return steps == {1} or steps == {-1}
    return False


def for_the_page() -> dict[str, object]:
    """What a page needs to show the rules and tick them as the person types (7.4):
    the words, the numbers, and the two bundled lists themselves, from the same files
    the checks above read. The page's script (pages/static/rules.js) applies them; a test
    holds the two to the same answers."""
    return {
        "summary": {"pin": PIN_SUMMARY, "password": PASSWORD_SUMMARY},
        "rules": {
            "pin": [{"id": rule.id.value, "message": rule.message} for rule in PIN_RULES],
            "password": [
                {"id": rule.id.value, "message": rule.message}
                for rule in (*PASSWORD_RULES, PASSWORD_NOT_TOO_LONG)
            ],
        },
        "different": {
            "id": DIFFERENT_FROM_CURRENT.id.value,
            "message": DIFFERENT_FROM_CURRENT.message,
        },
        "pin": {"min": PIN_MIN_LENGTH, "max": PIN_MAX_LENGTH},
        "password": {"min": PASSWORD_MIN_LENGTH, "max": MAX_PASSWORD_LENGTH},
        "parent": {"min": PARENT_PASSWORD_MIN_LENGTH, "max": MAX_PASSWORD_LENGTH},
        "keypad_columns": sorted(_KEYPAD_COLUMNS),
        "common_pins": sorted(common_pins()),
        "common_passwords": sorted(common_passwords()),
    }


@cache
def common_pins() -> frozenset[str]:
    """The bundled list of common PINs, read once."""
    return _read_list(COMMON_PINS_FILE)


@cache
def common_passwords() -> frozenset[str]:
    """The bundled list of common passwords, in lower case, read once."""
    return _read_list(COMMON_PASSWORDS_FILE)


def _read_list(path: Path) -> frozenset[str]:
    """Read a list file: one entry per line; blank lines and lines starting "#" are skipped."""
    return frozenset(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
