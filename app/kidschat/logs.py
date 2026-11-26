"""The technical log, built so that chat text and secrets cannot reach it by accident.

ARCHITECTURE.md 7.8 ("Technical logs"): technical logs contain no message text, PINs,
passwords, session identifiers or secrets. 7.7 ("Rules"): secrets never appear in logs.
4.4 ("Settings"): technical logs go to Docker's log, so each record is written to
standard output as one line of JSON with the keys ``time``, ``level``, ``event`` and
``fields`` (and ``exception`` when an exception is logged).

How the rule is kept: the log takes no free text. A record is a fixed event name plus
named fields, and every field must be of a kind that cannot carry a sentence typed by
a person:

* ``int`` (no further from zero than 2**63), ``float``, ``bool``, ``None``;
* a member of an ``Enum``, written as its value or else its name, whichever is a number
  or a short token;
* ``Ident(...)`` — an identifier, such as a conversation identifier or a rule name;
* ``Label(...)`` — a fixed word written in the code.

``Ident`` and ``Label`` accept only a short token: 1 to 64 of the characters
``A-Z a-z 0-9 _ . : -`` (no spaces). Anything else — above all a plain ``str`` — is
refused. Outside production a refusal raises ``LogFieldRefused``, so the mistake is
found in a test. In production (``set_production(True)``, called once at start) the
value is replaced by "[refused]" and counted, so that a logging mistake can neither
stop the app nor leak. In production the log never raises at all: if a record cannot be
built or written for a reason nobody foresaw, that is counted too and a bare record is
written in its place, holding the level, the event name and "[refused]".

Every string is checked once more at the moment it is written, whatever checked it
before: only an exact ``Ident`` or ``Label`` is accepted (not a subclass), the text it
holds is read afresh, and the name or value of an ``Enum`` member is held to the same rule.

    from kidschat.logs import Ident, Label, log

    log.event("answer_done", conversation=Ident(conversation_id), duration_ms=812)
    log.exception("answer_failed", exc, stage=Label("safety_model"))

Values that must never be shown anywhere (PINs, passwords, session identifiers,
secrets, message text) are wrapped in ``Sensitive`` where they enter the app. The log
refuses a ``Sensitive`` value, and printing one gives "[sensitive]".

What this cannot do: it cannot stop code that deliberately unwraps a secret and logs
it as a number or as an ``Ident``. A secret that is a short token (a PIN is) stays out
of the log only because it is held in ``Sensitive`` from the moment it arrives.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from enum import Enum, StrEnum
from typing import Any

from kidschat import clock

REFUSED = "[refused]"
HIDDEN = "[sensitive]"

_TOKEN_FORM = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

# A whole number further from zero than this is refused. Nothing the app counts or measures
# comes near it, and Python itself cannot write a number of more than 4300 digits.
_LARGEST_WHOLE_NUMBER = 2**63

_OUR_PACKAGE = "kidschat"


class LogFieldRefused(Exception):
    """Something that is not of a safe kind was offered to the log (outside production).

    The message names what was refused and its type, never the value itself.
    """


# --- The production switch and the count of refusals ---------------------------------

_production = False
_refusals = 0


def set_production(on: bool) -> None:
    """Choose what a refusal does: count and mark (True) or raise (False, the default).

    The app calls ``set_production(True)`` once at start.
    """
    global _production
    _production = on


def is_production() -> bool:
    """Say whether the log is in production mode."""
    return _production


def refusal_count() -> int:
    """Return how many values the log has refused in production mode since start.

    Any number above zero is a mistake in the code that should be found and fixed.
    """
    return _refusals


def _refuse(what: str) -> str:
    """Refuse one value. ``what`` describes it and must never contain the value itself."""
    global _refusals
    if not _production:
        raise LogFieldRefused(f"refused by the log: {what}")
    _refusals += 1
    return REFUSED


# --- The kinds of text the log accepts -----------------------------------------------


def is_token(value: object) -> bool:
    """Say whether ``value`` is a short token: 1 to 64 of ``A-Z a-z 0-9 _ . : -``."""
    return isinstance(value, str) and _TOKEN_FORM.fullmatch(value) is not None


class _Token:
    """A string that has been checked to be a short token. See ``Ident`` and ``Label``."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        kind = type(self).__name__
        self._value: str = value if is_token(value) else _refuse(f"{kind} is not a short token")

    @property
    def value(self) -> str:
        """The token, or "[refused]" if the value given was not one (production mode)."""
        return self._value

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._value!r})"


class Ident(_Token):
    """An identifier that may be logged, e.g. a conversation identifier or a rule name."""

    __slots__ = ()


class Label(_Token):
    """A fixed word from the code that may be logged, e.g. the name of a stage."""

    __slots__ = ()


class Sensitive[T]:
    """A wrapper for a value that must never be shown (7.7, 7.8).

    For PINs, passwords, session identifiers, secrets and message text. Printing or
    formatting the wrapper in any way gives "[sensitive]"; the log refuses it; the only
    way to the real value is an explicit call to ``reveal()``, which is easy to search
    for. The wrapper has no ``__dict__``, so code that dumps an object's attributes
    fails instead of showing the value.
    """

    __slots__ = ("_value",)

    def __init__(self, value: T) -> None:
        self._value = value

    def reveal(self) -> T:
        """Return the real value. Call this only at the point where it is used."""
        return self._value

    def __str__(self) -> str:
        return HIDDEN

    def __repr__(self) -> str:
        return HIDDEN

    def __format__(self, format_spec: str) -> str:
        return HIDDEN


# --- The log ---------------------------------------------------------------------------


class Level(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class Log:
    """The technical log. It keeps nothing itself; use the shared instance, ``log``."""

    def event(self, name: str, /, **fields: object) -> None:
        """Record that something ordinary happened, e.g. ``log.event("answer_done", ...)``."""
        _emit(Level.INFO, name, fields)

    def warning(self, name: str, /, **fields: object) -> None:
        """Record something that needs attention but that the app has handled."""
        _emit(Level.WARNING, name, fields)

    def error(self, name: str, /, **fields: object) -> None:
        """Record a fault for which there is no exception to log."""
        _emit(Level.ERROR, name, fields)

    def exception(self, name: str, exc: BaseException, /, **fields: object) -> None:
        """Record a fault, with where the exception came from but never what it says.

        Only the exception's class name and two places are recorded, each as a module
        and a line: where it was raised, and the last place in our own code that it
        passed through. Its message is left out, because exception messages can contain
        text typed by a user.
        """
        _emit(Level.ERROR, name, fields, exc)


log = Log()

_captured: list[dict[str, Any]] | None = None


@contextmanager
def capture() -> Iterator[list[dict[str, Any]]]:
    """Collect log records in a list instead of writing them out. For tests.

        with capture() as records:
            log.event("started")
        assert records[0]["event"] == "started"

    Each record in the list is the written line read back from JSON, so it holds
    exactly what would have gone to standard output.
    """
    global _captured
    previous = _captured
    records: list[dict[str, Any]] = []
    _captured = records
    try:
        yield records
    finally:
        _captured = previous


# Stands for "no exception was given". None would not do: it could be passed by mistake.
_NO_EXCEPTION = object()


def _emit(level: Level, name: str, fields: dict[str, object], exc: object = _NO_EXCEPTION) -> None:
    """Check every part of a record, then write it as one line of JSON.

    In production this never raises, whatever it is given.
    """
    global _refusals
    try:
        _write(_line(level, name, fields, exc))
    except Exception:
        if not _production:
            raise
        # Something the checks did not foresee. It must neither stop the app nor leak,
        # so the record is given up, the failure counted, and a bare record written.
        _refusals += 1
        with suppress(Exception):  # standard output itself may be what failed
            _write(_bare_line(level, name))


def _line(level: Level, name: str, fields: dict[str, object], exc: object) -> str:
    """Return a record as one line of JSON, every part of it checked."""
    safe_fields: dict[str, object] = {}
    for field_name, value in fields.items():
        # A field name is text too (it could arrive through ``**some_dict``), so it is checked.
        safe_name = field_name if is_token(field_name) else _refuse("a field name")
        safe_fields[safe_name] = _safe_value(safe_name, value)
    record: dict[str, object] = {
        "time": _time_now(),
        "level": level.value,
        "event": name if is_token(name) else _refuse("the event name"),
        "fields": safe_fields,
    }
    if exc is not _NO_EXCEPTION:
        record["exception"] = _describe_exception(exc)
    return json.dumps(record, separators=(",", ":"), allow_nan=False)


def _bare_line(level: Level, name: object) -> str:
    """Return the record written in production when the real one could not be.

    It holds nothing from the caller but the event name, and that only if it is a token.
    """
    record = {
        "time": None,
        "level": level.value,
        "event": name if is_token(name) else REFUSED,
        "fields": REFUSED,
    }
    return json.dumps(record, separators=(",", ":"))


def _write(line: str) -> None:
    """Send one line to the list of a ``capture()`` in progress, else to standard output."""
    if _captured is not None:
        _captured.append(json.loads(line))
    else:
        print(line, flush=True)


def _time_now() -> str:
    """Return the time for a record, or refuse if the clock shows a time that cannot be written."""
    try:
        return clock.to_iso_utc(clock.now_ms())
    except OverflowError:
        # Dates go from the year 1 to the year 9999 and no further.
        return _refuse("the time, because the clock is outside the years 1 to 9999")


def _safe_value(field_name: str, value: object) -> object:
    """Return ``value`` in the form it is written, or refuse it if it is not of a safe kind."""
    what = f"field {field_name!r} of type {type(value).__name__}"
    # Exactly Ident or Label: a subclass could hand out text that was never checked.
    if type(value) is Ident or type(value) is Label:
        held = value._value  # read directly, and checked again: it can be replaced after the check
        if held == REFUSED:
            return REFUSED  # refused, and counted, when the Ident or Label was made
        return held if is_token(held) else _refuse(f"{what}, which no longer holds a short token")
    if isinstance(value, Enum):
        return _enum_value(value, what)
    if value is None or isinstance(value, bool):  # written as JSON null, true/false
        return value
    if isinstance(value, int):
        return _whole_number(value, what)
    if isinstance(value, float):
        # JSON has no way to write infinity or "not a number".
        return value if math.isfinite(value) else None
    return _refuse(what)


def _enum_value(member: Enum, what: str) -> object:
    """Write an Enum member as its value if that is a whole number or a token, else its name.

    The name is checked as well. It is usually a word from the code, but it need not be:
    ``Enum("T", {"any text at all": 1.5})`` has a sentence for a name.
    """
    inner = member.value
    if isinstance(inner, bool):
        return inner
    if isinstance(inner, int):
        return _whole_number(inner, what)
    if is_token(inner):
        return inner
    name = member.name
    return name if is_token(name) else _refuse(f"{what}, whose name is not a short token")


def _whole_number(value: int, what: str) -> object:
    """Return a whole number as it is, or refuse one that is absurdly large."""
    if -_LARGEST_WHOLE_NUMBER <= value <= _LARGEST_WHOLE_NUMBER:
        return value
    return _refuse(f"{what}, which is further from zero than 2**63")


def _describe_exception(exc: object) -> dict[str, str | int | None]:
    """Return the class name of an exception and where it came from, as modules and lines.

    ``module`` and ``line`` are where it was raised. For an error raised inside a library
    that says nothing about our code, so ``app_module`` and ``app_line`` give the last
    place inside the ``kidschat`` package that it passed through; both are None when it
    passed through none.
    """
    module: object = None
    line: int | None = None
    app_module: object = None
    app_line: int | None = None
    if isinstance(exc, BaseException):
        kind = _code_name(type(exc).__name__)
        traceback = exc.__traceback__
        while traceback is not None:  # the last entry is the place where it was raised
            module = traceback.tb_frame.f_globals.get("__name__")
            line = traceback.tb_lineno
            if _is_our_module(module):
                app_module, app_line = module, line
            traceback = traceback.tb_next
    else:
        kind = _refuse(f"the exception, which is of type {type(exc).__name__} and not an exception")
    return {
        "type": kind,
        "module": _code_name(module),
        "line": line,
        "app_module": _code_name(app_module),
        "app_line": app_line,
    }


def _is_our_module(name: object) -> bool:
    """Say whether a module name is the ``kidschat`` package or a module inside it."""
    return isinstance(name, str) and (name == _OUR_PACKAGE or name.startswith(_OUR_PACKAGE + "."))


def _code_name(value: object) -> str | None:
    """Pass on a name that comes from the code (a class or module name) if it is a token."""
    if value is None:
        return None
    if isinstance(value, str) and is_token(value):
        return value
    return REFUSED
