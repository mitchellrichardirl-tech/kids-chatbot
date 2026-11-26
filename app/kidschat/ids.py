"""Identifiers for conversations and messages (ARCHITECTURE.md 5.1, "Identifiers").

Conversations and messages are identified by 128 random bits, written as 32 lowercase
hexadecimal characters. These identifiers appear in addresses, so they must not be
guessable: they come from the operating system's secure random source (the standard
``secrets`` module), never from a counter, the time or the ``random`` module.

All other identifiers are integers that are never reused. That is a rule of the
database layout and is implemented there (BACKLOG.md M1-01 and M1-02), not here.
"""

from __future__ import annotations

import re
import secrets

ID_BYTES = 16  # 128 bits
ID_LENGTH = 2 * ID_BYTES  # as hexadecimal characters

_ID_FORM = re.compile(r"[0-9a-f]{32}")


def new_id() -> str:
    """Return a new random 128-bit identifier as 32 lowercase hexadecimal characters."""
    return secrets.token_hex(ID_BYTES)


def is_id(value: object) -> bool:
    """Say whether ``value`` has exactly the form that ``new_id()`` produces.

    Use this on every identifier that arrives from outside (an address, a form) before
    looking it up. It checks the form only, not that such a record exists.
    """
    return isinstance(value, str) and _ID_FORM.fullmatch(value) is not None
