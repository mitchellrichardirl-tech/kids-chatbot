"""Level A: the technical log and its filter (ARCHITECTURE.md 7.8 "Technical logs", 7.7).

The backlog's test for M0-06 is here: a tagged secret never reaches the log.
No real secret or conversation text is used; the "secrets" below are made-up markers.
"""

import dataclasses
import io
import json
import sys
import traceback
from collections.abc import Iterator
from enum import Enum, IntEnum, StrEnum

import pytest

from kidschat import logs
from kidschat.clock import FakeClock, to_display, to_iso_utc, use_clock
from kidschat.ids import new_id
from kidschat.logs import (
    HIDDEN,
    REFUSED,
    Ident,
    Label,
    LogFieldRefused,
    Sensitive,
    capture,
    is_token,
    log,
)

pytestmark = pytest.mark.unit

# A marker that is also a valid short token, as a PIN or a session identifier would be.
TAG = "TAGGED-SECRET-12345"
# A marker shaped like something a child might type.
TAG_TEXT = "TAGGED SECRET 67890, what is the capital of France?"


@pytest.fixture
def production() -> Iterator[None]:
    """Run one test with the log in production mode, then switch back."""
    logs.set_production(True)
    try:
        yield
    finally:
        logs.set_production(False)


class Handling(StrEnum):
    ANSWER = "answer"
    REFUSE = "refuse"


class Band(IntEnum):
    YOUNGER = 1
    OLDER = 2


class Switch(Enum):
    ON = True
    OFF = False


class Wordy(Enum):
    GREETING = "hello there, this is a sentence"
    RATIO = 0.5


def raise_value_error(message: str) -> None:
    raise ValueError(message)


def caught(message: str) -> ValueError:
    """Return a ValueError that has really been raised, so that it carries a traceback."""
    try:
        raise_value_error(message)
    except ValueError as exc:
        return exc
    raise AssertionError("unreachable")


# --- The form of a record ----------------------------------------------------------------


def test_the_log_is_not_in_production_mode_unless_switched() -> None:
    assert not logs.is_production()


def test_a_record_has_time_level_event_and_fields() -> None:
    with use_clock(FakeClock(1_795_376_700_123)), capture() as records:
        log.event("answer_done", duration_ms=812)
    assert records == [
        {
            "time": "2026-11-22T19:45:00.123Z",
            "level": "info",
            "event": "answer_done",
            "fields": {"duration_ms": 812},
        }
    ]


def test_a_record_without_fields_has_an_empty_fields_object() -> None:
    with capture() as records:
        log.event("started")
    assert records[0]["fields"] == {}


def test_each_kind_of_record_has_its_level() -> None:
    with capture() as records:
        log.event("one")
        log.warning("two")
        log.error("three")
        log.exception("four", caught("x"))
    assert [(r["event"], r["level"]) for r in records] == [
        ("one", "info"),
        ("two", "warning"),
        ("three", "error"),
        ("four", "error"),
    ]


def test_records_go_to_standard_output_as_one_json_object_per_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.event("first", count=1)
    log.warning("second", stage=Label("safety_model"))
    log.exception("third", caught("x"), conversation=Ident(new_id()))
    output = capsys.readouterr()
    assert output.err == ""
    assert output.out.endswith("\n")
    lines = output.out.splitlines()
    assert len(lines) == 3
    records = [json.loads(line) for line in lines]
    assert [set(r) for r in records] == [
        {"time", "level", "event", "fields"},
        {"time", "level", "event", "fields"},
        {"time", "level", "event", "fields", "exception"},
    ]
    assert [r["event"] for r in records] == ["first", "second", "third"]
    for record in records:
        assert record["time"].endswith("Z")
        assert len(record["time"]) == len("2026-11-22T19:45:00.123Z")


def test_capture_keeps_records_off_standard_output(capsys: pytest.CaptureFixture[str]) -> None:
    with capture() as records:
        log.event("quiet")
    assert len(records) == 1
    assert capsys.readouterr().out == ""


def test_capture_can_be_nested_and_ends_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    with capture() as outer:
        log.event("a")
        with capture() as inner:
            log.event("b")
        log.event("c")
    log.event("d")
    assert [r["event"] for r in outer] == ["a", "c"]
    assert [r["event"] for r in inner] == ["b"]
    assert [json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()] == ["d"]


def test_a_field_may_be_called_name_or_exc() -> None:
    with capture() as records:
        log.event("named", name=1, exc=2, level=3, event=4, time=5)
    assert records[0]["event"] == "named"
    assert records[0]["level"] == "info"
    assert records[0]["fields"] == {"name": 1, "exc": 2, "level": 3, "event": 4, "time": 5}


# --- Safe kinds pass ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (0, 0),
        (812, 812),
        (-3, -3),
        (2**63, 2**63),
        (-(2**63), -(2**63)),
        (1.5, 1.5),
        (True, True),
        (False, False),
        (None, None),
        (Handling.REFUSE, "refuse"),
        (Band.OLDER, 2),
        (Switch.ON, True),
        (Switch.OFF, False),
        (Ident("0123456789abcdef0123456789abcdef"), "0123456789abcdef0123456789abcdef"),
        (Ident("rule:self-harm.v2"), "rule:self-harm.v2"),
        (Label("safety_model"), "safety_model"),
    ],
)
def test_every_safe_kind_is_written(value: object, written: object) -> None:
    with capture() as records:
        log.event("kinds", field=value)
    assert records[0]["fields"] == {"field": written}
    assert type(records[0]["fields"]["field"]) is type(written)


def test_an_enum_whose_value_is_not_a_token_or_whole_number_is_written_by_name() -> None:
    with capture() as records:
        log.event("kinds", greeting=Wordy.GREETING, ratio=Wordy.RATIO)
    assert records[0]["fields"] == {"greeting": "GREETING", "ratio": "RATIO"}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_number_json_cannot_write_becomes_null(
    value: float, capsys: pytest.CaptureFixture[str]
) -> None:
    log.event("kinds", field=value)
    line = capsys.readouterr().out.strip()
    assert "NaN" not in line
    assert "Infinity" not in line
    assert json.loads(line)["fields"] == {"field": None}


# --- Tokens: Ident, Label, event names and field names ------------------------------------


@pytest.mark.parametrize(
    "value",
    ["a", "answer_done", "A-Z_0.9:x", "a" * 64, "0123456789abcdef0123456789abcdef", "1234"],
)
def test_short_tokens_are_accepted(value: str) -> None:
    assert is_token(value)
    assert Ident(value).value == value
    assert Label(value).value == value


BAD_TOKENS = [
    "",
    "a" * 65,
    "two words",
    "line\nbreak",
    "ends-with-line-break\n",
    "tab\there",
    "caf\u00e9",
    "a/b",
    "a,b",
    '"quoted"',
    "{braces}",
    "[refused]",
    None,
    1234,
    b"bytes",
    ["a"],
    Sensitive("abc"),
]


@pytest.mark.parametrize("value", BAD_TOKENS)
def test_anything_else_is_not_a_token_and_cannot_become_an_ident_or_label(value: object) -> None:
    assert not is_token(value)
    with pytest.raises(LogFieldRefused, match="Ident is not a short token"):
        Ident(value)  # type: ignore[arg-type]
    with pytest.raises(LogFieldRefused, match="Label is not a short token"):
        Label(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", BAD_TOKENS)
def test_in_production_a_bad_ident_or_label_holds_the_refused_marker(
    value: object, production: None
) -> None:
    before = logs.refusal_count()
    ident = Ident(value)  # type: ignore[arg-type]
    label = Label(value)  # type: ignore[arg-type]
    assert ident.value == REFUSED
    assert label.value == REFUSED
    assert logs.refusal_count() == before + 2
    with capture() as records:
        log.event("kinds", a=ident, b=label)
    assert records[0]["fields"] == {"a": REFUSED, "b": REFUSED}
    assert logs.refusal_count() == before + 2  # counted when they were made, not again


def test_an_ident_or_label_cannot_be_changed_after_it_was_checked() -> None:
    ident = Ident("abc")
    with pytest.raises(AttributeError):
        ident.value = "free text"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        ident.other = "free text"  # type: ignore[attr-defined]
    assert repr(ident) == "Ident('abc')"
    assert repr(Label("abc")) == "Label('abc')"


@pytest.mark.parametrize("name", ["", "two words", "a" * 65, "line\nbreak", TAG_TEXT])
def test_a_bad_event_name_is_refused(name: str) -> None:
    with capture() as records, pytest.raises(LogFieldRefused, match="the event name") as refusal:
        log.event(name)
    assert records == []
    assert name == "" or name not in str(refusal.value)


def test_in_production_a_bad_event_name_is_replaced_and_counted(production: None) -> None:
    before = logs.refusal_count()
    with capture() as records:
        log.event(TAG_TEXT, count=1)
    assert records[0]["event"] == REFUSED
    assert records[0]["fields"] == {"count": 1}
    assert logs.refusal_count() == before + 1


def test_a_bad_field_name_is_refused() -> None:
    with capture() as records, pytest.raises(LogFieldRefused, match="a field name") as refusal:
        log.event("named", **{TAG_TEXT: 1})
    assert records == []
    assert TAG_TEXT not in str(refusal.value)


def test_in_production_a_bad_field_name_is_replaced_and_counted(production: None) -> None:
    before = logs.refusal_count()
    with capture() as records:
        log.event("named", **{TAG_TEXT: 1, "good": 2})
    assert records[0]["fields"] == {REFUSED: 1, "good": 2}
    assert logs.refusal_count() == before + 1


# --- Unsafe kinds are refused --------------------------------------------------------------


class TextSubclass(str):
    pass


class LooseIdent(Ident):
    """An Ident whose ``value`` is not the text that was checked."""

    __slots__ = ()

    @property
    def value(self) -> str:
        return TAG_TEXT


class SpecialLabel(Label):
    """A subclass that changes nothing. Only an exact Ident or Label is accepted."""

    __slots__ = ()


def with_text_swapped(token: Ident | Label) -> Ident | Label:
    """Return the Ident or Label with the text it holds replaced after it was checked."""
    token._value = TAG_TEXT
    return token


# An Enum whose names are sentences: one with a value that is not written, one with a
# value that is a sentence too.
Sentences = Enum("Sentences", {TAG_TEXT: 1.5, "another name with spaces": TAG_TEXT})

Huge = Enum("Huge", {"NUMBER": 10**5000})


UNSAFE_VALUES = [
    "plain",
    "",
    "a sentence with spaces",
    TextSubclass("subclass"),
    b"bytes",
    ["list"],
    ("tuple",),
    {"key": "value"},
    {"set"},
    object(),
    ValueError("error"),
    Sensitive("wrapped"),
    Sensitive(1234),
    [Ident("inside-a-list")],
    pytest.param(2**63 + 1, id="a whole number just too large"),
    pytest.param(-(2**63) - 1, id="a whole number just too far below zero"),
    pytest.param(10**5000, id="a whole number of 5000 digits"),
    pytest.param(Huge.NUMBER, id="an Enum member whose value is a number of 5000 digits"),
    pytest.param(Sentences[TAG_TEXT], id="an Enum member whose name is a sentence"),
    pytest.param(
        Sentences["another name with spaces"],
        id="an Enum member whose name and value are sentences",
    ),
    pytest.param(LooseIdent("abc"), id="an Ident subclass that gives out other text"),
    pytest.param(SpecialLabel("abc"), id="a Label subclass"),
    pytest.param(with_text_swapped(Ident("abc")), id="an Ident whose text was swapped"),
    pytest.param(with_text_swapped(Label("abc")), id="a Label whose text was swapped"),
]


@pytest.mark.parametrize("value", UNSAFE_VALUES)
def test_an_unsafe_value_raises_and_nothing_is_written(
    value: object, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(LogFieldRefused) as refusal:
        log.event("kinds", count=1, the_field=value)
    message = str(refusal.value)
    assert "'the_field'" in message  # the field is named ...
    assert type(value).__name__ in message  # ... with its type ...
    if isinstance(value, str) and value:
        assert value not in message  # ... but not its value
    assert_tag_absent(TAG_TEXT, message)
    assert "00000" not in message  # nor the digits of a number that is too large
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("value", UNSAFE_VALUES)
def test_in_production_an_unsafe_value_is_replaced_and_counted(
    value: object, production: None
) -> None:
    before = logs.refusal_count()
    with capture() as records:
        log.event("kinds", count=1, the_field=value)
    assert records[0]["fields"] == {"count": 1, "the_field": REFUSED}
    assert logs.refusal_count() == before + 1
    assert_tag_absent(TAG_TEXT, json.dumps(records))


def test_production_mode_never_raises_for_a_record_that_is_wrong_everywhere(
    production: None,
) -> None:
    before = logs.refusal_count()
    with capture() as records:
        log.exception(TAG_TEXT, ValueError(TAG_TEXT), **{TAG_TEXT: TAG_TEXT, "other": TAG_TEXT})
    assert records[0]["event"] == REFUSED
    assert records[0]["fields"] == {REFUSED: REFUSED, "other": REFUSED}
    assert logs.refusal_count() == before + 4


def test_refusals_are_not_counted_outside_production() -> None:
    before = logs.refusal_count()
    with pytest.raises(LogFieldRefused):
        log.event("kinds", field="plain")
    assert logs.refusal_count() == before


@pytest.mark.parametrize("not_an_exception", [TAG_TEXT, None, 5, ValueError])
def test_something_that_is_not_an_exception_is_refused_as_the_exception(
    not_an_exception: object,
) -> None:
    with capture() as records, pytest.raises(LogFieldRefused, match="the exception") as refusal:
        log.exception("answer_failed", not_an_exception)  # type: ignore[arg-type]
    assert records == []
    assert type(not_an_exception).__name__ in str(refusal.value)
    assert_tag_absent(TAG_TEXT, str(refusal.value))


@pytest.mark.parametrize("not_an_exception", [TAG_TEXT, None, 5, ValueError])
def test_in_production_something_that_is_not_an_exception_is_replaced_and_counted(
    not_an_exception: object, production: None
) -> None:
    before = logs.refusal_count()
    with capture() as records:
        log.exception("answer_failed", not_an_exception, count=1)  # type: ignore[arg-type]
    assert records[0]["event"] == "answer_failed"
    assert records[0]["fields"] == {"count": 1}
    assert records[0]["exception"] == {
        "type": REFUSED,
        "module": None,
        "line": None,
        "app_module": None,
        "app_line": None,
    }
    assert logs.refusal_count() == before + 1
    assert_tag_absent(TAG_TEXT, json.dumps(records))


# Times that no date can show: the year 10000, the year 0, and far beyond either.
UNWRITABLE_TIMES = [253_402_300_800_000, -62_135_596_800_001, 10**30, -(10**30)]


@pytest.mark.parametrize("ms", UNWRITABLE_TIMES)
def test_a_clock_outside_the_years_1_to_9999_is_refused_as_the_time(ms: int) -> None:
    with use_clock(FakeClock(ms)), capture() as records:
        with pytest.raises(LogFieldRefused, match="the time"):
            log.event("answer_done", count=1)
    assert records == []


@pytest.mark.parametrize("ms", UNWRITABLE_TIMES)
def test_in_production_a_clock_outside_the_years_1_to_9999_is_replaced_and_counted(
    ms: int, production: None
) -> None:
    before = logs.refusal_count()
    with use_clock(FakeClock(ms)), capture() as records:
        log.event("answer_done", count=1)
    assert records == [
        {"time": REFUSED, "level": "info", "event": "answer_done", "fields": {"count": 1}}
    ]
    assert logs.refusal_count() == before + 1


class BrokenClock:
    """A clock that fails in a way nobody foresaw, with free text in its error."""

    def now_ms(self) -> int:
        raise RuntimeError(TAG_TEXT)


def test_outside_production_an_unforeseen_failure_is_raised_as_it_is() -> None:
    with use_clock(BrokenClock()), capture() as records:
        with pytest.raises(RuntimeError):
            log.event("answer_done", count=1)
    assert records == []


def test_in_production_an_unforeseen_failure_is_counted_and_a_bare_record_written(
    production: None,
) -> None:
    before = logs.refusal_count()
    with use_clock(BrokenClock()), capture() as records:
        log.event("answer_done", count=1)
        log.exception(TAG_TEXT, caught(TAG_TEXT), stage=Label("chat_model"))
    assert records == [
        {"time": None, "level": "info", "event": "answer_done", "fields": REFUSED},
        {"time": None, "level": "error", "event": REFUSED, "fields": REFUSED},
    ]
    assert logs.refusal_count() == before + 2
    assert_tag_absent(TAG_TEXT, json.dumps(records))


def test_in_production_the_log_does_not_raise_when_standard_output_has_failed(
    production: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdout", closed)
    before = logs.refusal_count()
    log.event("answer_done", count=1)
    log.exception("answer_failed", caught(TAG_TEXT))
    assert logs.refusal_count() == before + 2


def test_outside_production_a_failure_of_standard_output_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdout", closed)
    with pytest.raises(ValueError):
        log.event("answer_done", count=1)


# --- Sensitive -------------------------------------------------------------------------------


@dataclasses.dataclass
class SignInForm:
    who: int
    pin: Sensitive[str]


def test_sensitive_gives_the_value_only_through_reveal() -> None:
    assert Sensitive(TAG).reveal() == TAG
    assert Sensitive(b"\x00\x01").reveal() == b"\x00\x01"


def test_sensitive_does_not_leak_through_str_repr_or_formatting() -> None:
    secret = Sensitive(TAG)
    shown = [
        str(secret),
        repr(secret),
        ascii(secret),
        f"{secret}",
        f"{secret!s}",
        f"{secret!r}",
        f"{secret!a}",
        f"{secret:>40}",
        f"{secret=}",
        "{}".format(secret),  # noqa: UP032 - the old way of formatting is the point
        "{!r:10}".format(secret),  # noqa: UP032
        format(secret),
        format(secret, "s"),
        "%s" % secret,  # noqa: UP031
        "%r" % (secret,),  # noqa: UP031
        "%a" % (secret,),  # noqa: UP031
        "%(pin)s" % {"pin": secret},  # noqa: UP031
        str([secret]),
        str((secret,)),
        str({"pin": secret}),
        repr({secret}),
        repr(SignInForm(who=1, pin=secret)),
    ]
    for text in shown:
        assert TAG not in text
        assert HIDDEN in text


def test_sensitive_does_not_leak_through_print(capsys: pytest.CaptureFixture[str]) -> None:
    print(Sensitive(TAG), [Sensitive(TAG)])
    output = capsys.readouterr()
    assert TAG not in output.out + output.err
    assert output.out.count(HIDDEN) == 2


def test_sensitive_does_not_leak_through_json() -> None:
    secret = Sensitive(TAG)
    assert json.dumps({"pin": secret}, default=str) == '{"pin": "[sensitive]"}'
    assert TAG not in json.dumps({"pin": secret}, default=repr)
    with pytest.raises(TypeError) as refusal:
        json.dumps({"pin": secret})
    assert TAG not in str(refusal.value)
    with pytest.raises(TypeError) as refusal:
        json.dumps(secret, default=vars)  # there are no attributes to dump
    assert TAG not in str(refusal.value)


def test_sensitive_does_not_leak_through_exception_messages() -> None:
    secret = Sensitive(TAG)
    errors: list[BaseException] = [
        ValueError(secret),
        ValueError(f"bad PIN {secret}"),
        ValueError("bad PIN %s" % secret),  # noqa: UP031
        KeyError(secret),
        RuntimeError("sign-in failed", secret, {"pin": secret}),
    ]
    for error in errors:
        assert TAG not in str(error)
        assert TAG not in repr(error)
        assert TAG not in "".join(traceback.format_exception(error))


def test_sensitive_does_not_leak_when_misused_as_text_or_number() -> None:
    secret = Sensitive(TAG)
    misuses = [
        lambda: "PIN: " + secret,  # type: ignore[operator]
        lambda: secret + "!",  # type: ignore[operator]
        lambda: ", ".join([secret]),  # type: ignore[list-item]
        lambda: int(secret),  # type: ignore[call-overload]
        lambda: len(secret),  # type: ignore[arg-type]
        lambda: bytes(secret),  # type: ignore[call-overload]
        lambda: "%d" % secret,  # type: ignore[str-format]  # noqa: UP031
        lambda: vars(secret),
        lambda: list(secret),  # type: ignore[call-overload]
    ]
    for misuse in misuses:
        with pytest.raises(TypeError) as refusal:
            misuse()
        assert TAG not in str(refusal.value)


def test_sensitive_does_not_leak_through_a_traceback_that_shows_local_variables() -> None:
    def sign_in(pin: Sensitive[str]) -> None:
        form = SignInForm(who=1, pin=pin)
        raise RuntimeError("sign-in failed", form)

    try:
        sign_in(Sensitive(TAG))
    except RuntimeError as exc:
        detail = traceback.TracebackException.from_exception(exc, capture_locals=True)
        text = "".join(detail.format())
    assert HIDDEN in text
    assert TAG not in text


def test_two_sensitive_values_do_not_compare_equal_by_content() -> None:
    # Comparing secrets is done on purpose, with reveal(), at the place that checks them.
    assert Sensitive(TAG) != Sensitive(TAG)
    assert Sensitive(TAG) != TAG


# --- Exceptions ------------------------------------------------------------------------------


def test_an_exception_is_logged_by_class_module_and_line_only() -> None:
    exc = caught(TAG_TEXT)
    raised_at = traceback.extract_tb(exc.__traceback__)[-1]
    assert raised_at.name == "raise_value_error"
    with capture() as records:
        log.exception("answer_failed", exc, stage=Label("chat_model"))
    record = records[0]
    assert record["event"] == "answer_failed"
    assert record["level"] == "error"
    assert record["fields"] == {"stage": "chat_model"}
    assert record["exception"] == {
        "type": "ValueError",
        "module": __name__,
        "line": raised_at.lineno,
        "app_module": None,  # it did not pass through the kidschat package
        "app_line": None,
    }
    assert TAG_TEXT not in json.dumps(record)


def test_the_place_recorded_is_where_the_exception_was_raised_not_where_it_was_caught() -> None:
    try:
        json.loads("{")
    except json.JSONDecodeError as exc:
        with capture() as records:
            log.exception("bad_json", exc)
    assert records[0]["exception"]["type"] == "JSONDecodeError"
    assert records[0]["exception"]["module"] == "json.decoder"
    assert isinstance(records[0]["exception"]["line"], int)


def test_an_exception_that_was_never_raised_has_no_place() -> None:
    with capture() as records:
        log.exception("made_not_raised", KeyError(TAG))
    assert records[0]["exception"] == {
        "type": "KeyError",
        "module": None,
        "line": None,
        "app_module": None,
        "app_line": None,
    }


def line_of(exc: BaseException, function: str) -> int:
    """Return the line the traceback of ``exc`` gives for the function of that name."""
    (line,) = [
        frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.name == function
    ]
    assert line is not None
    return line


def test_an_error_raised_inside_a_library_is_also_placed_in_our_own_code() -> None:
    # The time-zone library raises; the call that led there is in kidschat.clock.
    with pytest.raises(LookupError) as raised:
        to_display(0, tz="No/Such_Zone")
    exc = raised.value
    with capture() as records:
        log.exception("display_failed", exc)
    described = records[0]["exception"]
    assert described["type"] == "ZoneInfoNotFoundError"
    assert described["module"].startswith("zoneinfo")
    assert described["app_module"] == "kidschat.clock"
    assert described["app_line"] == line_of(exc, "to_display")
    assert set(described) == {"type", "module", "line", "app_module", "app_line"}
    assert "Such_Zone" not in json.dumps(records)


def test_the_place_in_our_own_code_is_the_innermost_one() -> None:
    # to_iso_utc calls _to_utc_datetime, where the error is raised: both are ours.
    with pytest.raises(OverflowError) as raised:
        to_iso_utc(10**30)
    exc = raised.value
    assert line_of(exc, "_to_utc_datetime") != line_of(exc, "to_iso_utc")
    with capture() as records:
        log.exception("time_failed", exc)
    assert records[0]["exception"] == {
        "type": "OverflowError",
        "module": "kidschat.clock",
        "line": line_of(exc, "_to_utc_datetime"),
        "app_module": "kidschat.clock",
        "app_line": line_of(exc, "_to_utc_datetime"),
    }


def test_a_module_whose_name_only_begins_like_ours_is_not_ours() -> None:
    namespace: dict[str, object] = {"__name__": "kidschat_lookalike.tools"}
    exec("def fail():\n    raise KeyError('x')\n", namespace)
    with pytest.raises(KeyError) as raised:
        namespace["fail"]()  # type: ignore[operator]
    with capture() as records:
        log.exception("lookalike", raised.value)
    assert records[0]["exception"]["module"] == "kidschat_lookalike.tools"
    assert records[0]["exception"]["app_module"] is None
    assert records[0]["exception"]["app_line"] is None


def test_the_cause_and_notes_of_an_exception_are_not_logged() -> None:
    try:
        try:
            raise_value_error(TAG_TEXT)
        except ValueError as inner:
            outer = RuntimeError(TAG)
            outer.add_note(TAG_TEXT)
            raise outer from inner
    except RuntimeError as exc:
        with capture() as records:
            log.exception("chained", exc)
    text = json.dumps(records)
    assert records[0]["exception"]["type"] == "RuntimeError"
    assert TAG not in text
    assert "TAGGED" not in text


def test_an_exception_class_with_an_odd_name_is_not_written() -> None:
    odd = type("not a token!", (Exception,), {})
    with capture() as records:
        log.exception("odd", odd())
    assert records[0]["exception"]["type"] == REFUSED


# --- The backlog's test: a tagged secret never reaches the log (M0-06) -------------------


def push_tag_through_the_log(tag: str) -> int:
    """Offer ``tag`` to every public function of the log, in every wrong way.

    Returns how many attempts were refused by raising. Works in both modes.
    """
    secret = Sensitive(tag)
    attempts = [
        # As a field value: plain, wrapped, and inside other things.
        lambda: log.event("try", field=tag),
        lambda: log.event("try", field=secret),
        lambda: log.event("try", field=[tag]),
        lambda: log.event("try", field={"text": tag}),
        lambda: log.event("try", field=tag.encode()),
        lambda: log.event("try", field=ValueError(tag)),
        lambda: log.warning("try", field=tag),
        lambda: log.warning("try", field=secret),
        lambda: log.error("try", field=tag),
        lambda: log.error("try", field=secret),
        lambda: log.exception("try", ValueError("x"), field=tag),
        lambda: log.exception("try", ValueError("x"), field=secret),
        # Wrapped, as an event name, an Ident and a Label.
        lambda: log.event(secret),  # type: ignore[arg-type]
        lambda: log.exception(secret, ValueError("x")),  # type: ignore[arg-type]
        lambda: log.event("try", field=Ident(secret)),  # type: ignore[arg-type]
        lambda: log.event("try", field=Label(secret)),  # type: ignore[arg-type]
        lambda: log.event("try", field=Ident(f"id {secret} {tag}")),
    ]
    refused = 0
    for attempt in attempts:
        try:
            attempt()
        except LogFieldRefused as refusal:
            refused += 1
            assert tag not in str(refusal)
            assert tag not in repr(refusal)

    # As the message of an exception, which is never refused: the message is left out.
    log.exception("try", ValueError(tag))
    log.exception("try", caught(tag), count=1)
    log.exception("try", KeyError(secret))
    log.exception("try", RuntimeError(f"failed for {tag}", tag, secret))
    return refused


def assert_tag_absent(tag: str, text: str) -> None:
    assert tag not in text
    assert tag.lower() not in text.lower()
    assert tag.split()[0].split("-")[0] not in text  # not even its first word ("TAGGED")


@pytest.mark.parametrize("tag", [TAG, TAG_TEXT])
def test_a_tagged_secret_never_reaches_the_log(
    tag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Collected records.
    with capture() as records:
        refused = push_tag_through_the_log(tag)
    assert refused == 17
    assert len(records) == 4  # only the four exception records, without their messages
    assert_tag_absent(tag, json.dumps(records))

    # The lines really written to standard output.
    push_tag_through_the_log(tag)
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 4
    assert_tag_absent(tag, output.out + output.err)


@pytest.mark.parametrize("tag", [TAG, TAG_TEXT])
def test_a_tagged_secret_never_reaches_the_log_in_production(
    tag: str, production: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with capture() as records:
        refused = push_tag_through_the_log(tag)
    assert refused == 0  # production mode never raises
    assert len(records) == 17 + 4
    assert_tag_absent(tag, json.dumps(records))
    assert REFUSED in json.dumps(records)

    push_tag_through_the_log(tag)
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 17 + 4
    assert_tag_absent(tag, output.out + output.err)


def test_free_text_never_reaches_the_log_as_a_name_an_ident_or_a_label(
    capsys: pytest.CaptureFixture[str],
) -> None:
    attempts = [
        lambda: log.event(TAG_TEXT),
        lambda: log.warning(TAG_TEXT),
        lambda: log.error(TAG_TEXT),
        lambda: log.exception(TAG_TEXT, ValueError(TAG_TEXT)),
        lambda: log.event("try", **{TAG_TEXT: 1}),
        lambda: log.event("try", field=Ident(TAG_TEXT)),
        lambda: log.event("try", field=Label(TAG_TEXT)),
    ]
    for attempt in attempts:
        with pytest.raises(LogFieldRefused) as refusal:
            attempt()
        assert_tag_absent(TAG_TEXT, str(refusal.value))
    assert capsys.readouterr().out == ""

    logs.set_production(True)
    try:
        for attempt in attempts:
            attempt()
    finally:
        logs.set_production(False)
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == len(attempts)
    assert_tag_absent(TAG_TEXT, output.out + output.err)


def test_known_limit_a_token_shaped_secret_that_is_unwrapped_on_purpose_is_written() -> None:
    # The filter stops accidents, not intent. A secret that looks like an identifier
    # (a PIN, a session identifier) is kept out only by being held in Sensitive from the
    # moment it arrives; code that calls reveal() and labels the result an Ident defeats
    # the filter. This test records that limit so that nobody assumes otherwise.
    secret = Sensitive(TAG)
    with capture() as records:
        log.event("deliberate", field=Ident(secret.reveal()))
    assert records[0]["fields"] == {"field": TAG}
