"""Encryption of stored text: the field format, the chat key and the check value.

ARCHITECTURE.md 5.5 ("Encryption of stored text"), 4.5 ("Keys and encryption"), 7.7
("Keys and secrets"), 7.8 ("Stored data") and 4.9: AES-256-GCM with keys derived by
HKDF-SHA256, from the ``cryptography`` library. Backlog M1-03.

**What is encrypted.** Two columns and nothing else: ``message.text`` and
``guardrail_event.note``. Each stored value is a BLOB that starts with a format byte:

    format 0   0x00 | the text as UTF-8
               Only when "unlock at start" is off (4.5): nothing is encrypted.
    format 1   0x01 | nonce (12 bytes) | ciphertext | tag (16 bytes)
               AES-256-GCM under the chat key. What the unlocked system writes.
    format 2   0x02 | one-off public key (32 bytes) | nonce (12) | ciphertext | tag (16)
               Text written while locked (5.5), encrypted to the locked-writes public
               key in crypto_meta. Only the unlocked system can read it; at unlock it is
               re-encrypted as format 1. The one-off public key is an addition to the
               wording of 5.5, which lists only the format byte, nonce, ciphertext and tag.

Any other first byte, or a value too short for its format, is refused. A NULL in the
database (an answer that never came, an event with no note yet) is not a stored value:
callers skip NULLs and never pass None here.

**Associated data** (5.5). Every encrypted value is bound to its place: the column's
label and the row's identifier are fed to AES-GCM as associated data, together with the
format byte. A value copied to another row or column does not decrypt. The identifier
is the message's 32-character hexadecimal identifier for ``message.text``, and the
event's whole-number identifier for ``guardrail_event.note``.

**What format 2 does not prove.** Format 1 can only be written by someone who has the
chat key. Format 2 can be written by anyone who has the public key, which is stored in
the database and is not a secret: someone who can write to the database can put a new
format-2 value of their own into any row, and it opens, and is re-encrypted at unlock,
like any other. The associated data stops an existing value being *moved*; nothing
stops *new* text from someone with write access. That is in the nature of 5.5's design
(the locked system must be able to write without any secret), and someone with write
access to the database already controls the app (4.5, "Access to running containers").

**The keys** (7.7). The chat unlock secret is 256 random bits, shown once at set-up for
the parent's Bitwarden entry and never stored. From the secret and the random salt in
crypto_meta, HKDF-SHA256 derives two keys, each under its own fixed label: the chat key
(AES-256) and the private half of the locked-writes key pair (X25519). The public half
is stored in crypto_meta, so the locked system can write format 2 without being able to
read it. crypto_meta also holds the chat-key generation number and the **check value**:
a fixed, known text encrypted under the chat key. Unlocking derives the keys from the
pasted secret and decrypts the check value; if that fails, the secret is wrong.

How to use it:

    secret = generate_unlock_secret()          # at set-up; show secret.reveal() once
    meta = new_crypto_meta(secret)             # salt, generation 1, check value, public key
    save_crypto_meta(db, meta)

    keys = unlock(load_crypto_meta(db), pasted)   # raises InvalidSecret or WrongSecret
                                               # (BadCryptoMeta: see repaired_crypto_meta)
    blob = keys.seal(text, Column.MESSAGE_TEXT, message_id)
    text = keys.open(blob, Column.MESSAGE_TEXT, message_id)     # a Sensitive[str]
    if needs_reencryption(blob):               # format 2, written while locked
        blob = keys.reencrypt(blob, Column.MESSAGE_TEXT, message_id)
    keys.discard()                             # "Lock now": the keys are overwritten

    LockedSealer(meta).seal(text, column, row_id)   # while locked: writes format 2
    PlainSealer().seal(text, column, row_id)        # "unlock at start" off: format 0

Each of the three has ``seal`` (see ``Sealer``); ``ChatKeys`` reads formats 1 and 2,
``PlainSealer`` reads format 0 only, and ``LockedSealer`` reads nothing. Opening a value
of a format the current state does not use raises ``WrongMode``: a plain value is never
passed through silently as if it had been encrypted, nor the other way round.

**Keys in memory** (7.7: "held only as long as needed and overwritten when
discarded"). The secret and the keys are held in ``bytearray`` objects that this module
overwrites with zeros as soon as they are no longer needed: the secret straight after
the keys are derived, the keys by ``ChatKeys.discard()``. The library objects that use a
key (the AES-GCM cipher, the X25519 private key) are made for one operation and then
dropped. What this cannot do, in Python: the secret's text form is a ``str`` (as pasted
into the page, and as shown at set-up), which cannot be overwritten; decoding it, the
random generator and the X25519 shared secret give ``bytes`` objects, which cannot be
overwritten either; and the ``cryptography`` library keeps its own copies while it works.
Those copies stay in freed memory until it is reused. Decrypted text is a ``str`` as well.
So "overwritten" holds for the copies this module keeps, not for every byte the process
ever held; the swap-file qualification of 7.7 applies to all of them alike.

Nothing here writes to the technical log, and no exception message holds a secret, a
key or any part of the text. No exception raised here is chained to another, because a
chained Unicode error would carry the whole text.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from enum import IntEnum, StrEnum
from typing import NoReturn, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from kidschat.archive.db import Database
from kidschat.ids import is_id
from kidschat.logs import Sensitive

__all__ = [
    "CHECK_TEXT",
    "SECRET_BYTES",
    "BadCryptoMeta",
    "ChatKeys",
    "Column",
    "CryptoError",
    "CryptoMeta",
    "DamagedValue",
    "FieldFormat",
    "InvalidSecret",
    "KeysDiscarded",
    "LockedSealer",
    "PlainSealer",
    "RowId",
    "Sealer",
    "WrongMode",
    "WrongSecret",
    "format_of",
    "generate_unlock_secret",
    "load_crypto_meta",
    "needs_reencryption",
    "new_crypto_meta",
    "parse_unlock_secret",
    "read_crypto_meta",
    "repaired_crypto_meta",
    "save_crypto_meta",
    "unlock",
    "write_crypto_meta",
]

# --- Sizes ---------------------------------------------------------------------------------

SECRET_BYTES = 32  # the chat unlock secret: 256 random bits (7.7)
SALT_BYTES = 32  # crypto_meta.kdf_salt
KEY_BYTES = 32  # AES-256 and X25519 keys alike
PUBLIC_KEY_BYTES = 32  # an X25519 public key
NONCE_BYTES = 12
TAG_BYTES = 16

# The text form of the secret: the 32 bytes and 3 bytes of checksum, in base32 (RFC 4648,
# upper case, no padding). 35 bytes are exactly 56 characters, shown in groups of 4.
CHECKSUM_BYTES = 3
SECRET_CHARACTERS = 56
SECRET_GROUP = 4

# --- Fixed labels --------------------------------------------------------------------------
# Changing any of these makes every stored value unreadable. tests/unit/test_crypto.py
# pins what they produce.

_CHAT_KEY_LABEL = b"kidschat chat key v1"
_LOCKED_WRITES_KEY_LABEL = b"kidschat locked-writes key v1"
_LOCKED_WRITE_VALUE_LABEL = b"kidschat locked write v1"
_CHECKSUM_LABEL = b"kidschat unlock secret checksum v1"
_PLACE_LABEL = b"kidschat v1"
_CHECK_VALUE_PLACE = b"crypto_meta.check_value"

# The known text inside the check value.
CHECK_TEXT = b"kidschat check value v1"

# The largest identifier SQLite can hold.
_LARGEST_ROW_ID = 2**63 - 1

# Checked before anything is changed to upper case: "ß".upper() is "SS", and must not pass.
_SECRET_CHARACTER_FORM = re.compile(r"[A-Za-z2-7]*")


# --- Errors --------------------------------------------------------------------------------


class CryptoError(Exception):
    """Something went wrong with encryption, decryption or the unlock secret.

    No message ever contains a secret, a key, stored text or a row identifier.
    """


class InvalidSecret(CryptoError):
    """The text given is not an unlock secret at all: a wrong character, the wrong length,
    or a checksum that does not match (a typing or copying mistake)."""


class WrongSecret(CryptoError):
    """The unlock secret is well formed but is not the one this database was set up with."""


class DamagedValue(CryptoError):
    """A stored value cannot be opened.

    It is malformed (empty, too short, an unknown format byte), or it has been changed,
    or it was moved from another row or column, or it was encrypted under another key.
    The converse does not hold for format 2: a format-2 value that opens was written by
    someone with the public key, not necessarily by this app (see the module docstring).
    """


class WrongMode(CryptoError):
    """A value of a format that the current state does not use, or an operation that the
    current state cannot do (for example unlocking when "unlock at start" is off)."""


class KeysDiscarded(CryptoError):
    """``ChatKeys`` were used after ``discard()``."""


class BadCryptoMeta(CryptoError):
    """The crypto_meta row is not as set-up writes it: a field of the wrong size, the key
    fields not all there or all empty, or a locked-writes public key that does not
    belong to the unlock secret."""


_CANNOT_OPEN = (
    "the stored value cannot be opened: it was changed, moved from another row or "
    "column, or encrypted under another key"
)


# --- Formats and places --------------------------------------------------------------------


class FieldFormat(IntEnum):
    """The first byte of a stored value (5.5)."""

    PLAIN = 0  # "unlock at start" off
    CHAT_KEY = 1  # AES-256-GCM under the chat key
    LOCKED = 2  # written while locked, to the locked-writes public key


# The shortest value of each format: the parts around the text, for an empty text.
_SHORTEST = {
    FieldFormat.PLAIN: 1,
    FieldFormat.CHAT_KEY: 1 + NONCE_BYTES + TAG_BYTES,
    FieldFormat.LOCKED: 1 + PUBLIC_KEY_BYTES + NONCE_BYTES + TAG_BYTES,
}


class Column(StrEnum):
    """The encrypted columns (5.5). The value is the label used in the associated data."""

    MESSAGE_TEXT = "message.text"  # row identifier: message.id, 32 hexadecimal characters
    GUARDRAIL_EVENT_NOTE = "guardrail_event.note"  # row identifier: guardrail_event.id


type RowId = str | int


def format_of(blob: bytes) -> FieldFormat:
    """Return the format of a stored value, or raise ``DamagedValue`` if it has none.

    A value that is empty, starts with an unknown byte, or is too short for its format
    has none.
    """
    if not isinstance(blob, bytes):
        raise TypeError("a stored value is bytes")
    if not blob:
        raise DamagedValue("the stored value is empty")
    if blob[0] not in _SHORTEST:
        raise DamagedValue("the stored value starts with an unknown format byte")
    found = FieldFormat(blob[0])
    if len(blob) < _SHORTEST[found]:
        raise DamagedValue("the stored value is too short for its format")
    return found


def needs_reencryption(blob: bytes) -> bool:
    """Say whether a stored value was written while locked (format 2).

    Such a value is to be re-encrypted under the chat key (``ChatKeys.reencrypt``) at
    unlock (5.5). Raises ``DamagedValue`` if the value has no format. Callers skip NULL
    columns (select with ``IS NOT NULL``): None is refused with ``TypeError``.
    """
    return format_of(blob) is FieldFormat.LOCKED


def _row_text(column: Column, row_id: RowId) -> bytes:
    """Return the row identifier as it goes into the associated data, checking its type.

    A message is identified by its 32 lowercase hexadecimal characters; a guardrail event
    by a whole number from 1 up (SQLite's AUTOINCREMENT never issues less).
    """
    if not isinstance(column, Column):
        raise TypeError("the column must be a Column")
    if column is Column.MESSAGE_TEXT:
        if not isinstance(row_id, str) or not is_id(row_id):
            raise ValueError("a message is identified by 32 lowercase hexadecimal characters")
        return row_id.encode("ascii")
    if type(row_id) is not int or not 1 <= row_id <= _LARGEST_ROW_ID:
        raise ValueError("a guardrail event is identified by a whole number from 1 up")
    return str(row_id).encode("ascii")


def _associated_data(form: FieldFormat, place: bytes, row: bytes) -> bytes:
    """Return the associated data: fixed label, place, row and format, joined by zero bytes.

    None of the parts can contain a zero byte (the places are fixed labels, the rows are
    hexadecimal or decimal digits), so two different places never give the same bytes.
    """
    return b"\x00".join((_PLACE_LABEL, place, row, str(int(form)).encode("ascii")))


def _field_data(form: FieldFormat, column: Column, row_id: RowId) -> bytes:
    """The associated data of a value in ``column`` of the row ``row_id``."""
    row = _row_text(column, row_id)
    return _associated_data(form, column.value.encode("ascii"), row)


def _check_value_data(generation: int) -> bytes:
    """The associated data of the check value: it is bound to its chat-key generation."""
    row = str(generation).encode("ascii")
    return _associated_data(FieldFormat.CHAT_KEY, _CHECK_VALUE_PLACE, row)


# Errors are raised outside ``except`` blocks throughout: an exception raised inside one
# keeps the one it replaced as ``__context__`` (even with ``from None``), and a Unicode
# error holds the whole text it failed on.


def _text_bytes(text: Sensitive[str]) -> bytes:
    """Return the text to be stored as UTF-8. It arrives wrapped in ``Sensitive``.

    Text that cannot be UTF-8 (a lone surrogate) raises ``ValueError``.
    """
    if not isinstance(text, Sensitive):
        raise TypeError("the text to store must be wrapped in Sensitive")
    value = text.reveal()
    if not isinstance(value, str):
        raise TypeError("the text to store must be a str")
    encoded: bytes | None = None
    with suppress(UnicodeEncodeError):
        encoded = value.encode("utf-8")
    if encoded is None:
        raise ValueError("the text to store is not valid Unicode")
    return encoded


def _text_of(plain: bytes) -> Sensitive[str]:
    """Return stored UTF-8 as text, wrapped in ``Sensitive``."""
    decoded: str | None = None
    with suppress(UnicodeDecodeError):
        decoded = plain.decode("utf-8")
    if decoded is None:
        raise DamagedValue("the stored text is not valid UTF-8")
    return Sensitive(decoded)


# --- Wiping --------------------------------------------------------------------------------


def _wipe(buffer: bytearray) -> None:
    """Overwrite a buffer with zeros where it lies in memory (same length, so not moved)."""
    buffer[:] = bytes(len(buffer))


@contextmanager
def _wiped(*buffers: bytearray) -> Iterator[None]:
    """Overwrite the buffers when the block ends, however it ends."""
    try:
        yield
    finally:
        for buffer in buffers:
            _wipe(buffer)


@contextmanager
def _wiped_if_raised(*buffers: bytearray) -> Iterator[None]:
    """Overwrite the buffers if the block raises; leave them alone if it does not."""
    try:
        yield
    except BaseException:
        for buffer in buffers:
            _wipe(buffer)
        raise


# --- The unlock secret ---------------------------------------------------------------------


def _checksum(secret: bytearray) -> bytes:
    """The 3 checksum bytes of a secret: the start of SHA-256 over a fixed label and it.

    They tell a mistyped or cut-off secret from a wrong one. They reveal at most 24 of
    the secret's 256 bits.
    """
    digest = hashlib.sha256(_CHECKSUM_LABEL + b"\x00")
    digest.update(secret)
    return digest.digest()[:CHECKSUM_BYTES]


def generate_unlock_secret() -> Sensitive[str]:
    """Return a new chat unlock secret in its text form (7.7: 256 random bits).

    From the operating system's secure random source. The text form is 56 characters
    of base32 (A to Z and 2 to 7) in 14 groups of 4, joined by "-": the 32 bytes of the
    secret followed by 3 checksum bytes. Set-up shows it once for the parent to save.
    """
    secret = bytearray(secrets.token_bytes(SECRET_BYTES))
    with _wiped(secret):
        text = base64.b32encode(bytes(secret) + _checksum(secret)).decode("ascii")
    groups = [text[start : start + SECRET_GROUP] for start in range(0, len(text), SECRET_GROUP)]
    return Sensitive("-".join(groups))


def parse_unlock_secret(text: Sensitive[str]) -> Sensitive[bytearray]:
    """Read a secret in its text form; return its 32 bytes, or raise ``InvalidSecret``.

    Forgiving about what pasting and retyping do: upper or lower case, spaces and hyphens
    anywhere, and spaces, tabs or line ends before or after. Strict about everything
    else: any other character, the wrong number of characters, or a checksum that does
    not match is refused. Whether it is the *right* secret is for ``unlock`` to find out.

    The caller owns the bytearray and should overwrite it once done with it; ``unlock``
    and ``new_crypto_meta`` take the text form and do that themselves.
    """
    if not isinstance(text, Sensitive):
        raise TypeError("the unlock secret must be wrapped in Sensitive")
    value = text.reveal()
    if not isinstance(value, str):
        raise TypeError("the unlock secret must be a str")
    found = _read_secret(value)
    if isinstance(found, str):
        # Raised here, not in _read_secret: a raised exception keeps the frames it came
        # through, with their variables, and that one held the decoded secret.
        raise InvalidSecret(found)
    return Sensitive(found)


def _read_secret(value: str) -> bytearray | str:
    """Return the 32 bytes of a secret in text form, or the reason it is not one."""
    compact = value.strip(" \t\r\n").replace(" ", "").replace("-", "")
    if _SECRET_CHARACTER_FORM.fullmatch(compact) is None:
        return (
            "that is not a valid unlock secret: it has a character that is not in one "
            "(only the letters A to Z and the digits 2 to 7)"
        )
    if len(compact) != SECRET_CHARACTERS:
        return (
            f"that is not a valid unlock secret: it should have {SECRET_CHARACTERS} "
            f"letters and digits, not counting the hyphens, and it has {len(compact)}"
        )
    decoded = base64.b32decode(compact.upper())
    secret = bytearray(decoded[:SECRET_BYTES])
    if not hmac.compare_digest(_checksum(secret), decoded[SECRET_BYTES:]):
        _wipe(secret)
        return (
            "that is not a valid unlock secret: a character is wrong or out of place "
            "(copy it again from Bitwarden)"
        )
    return secret


def _derive(secret: bytearray, salt: bytes, label: bytes) -> bytearray:
    """HKDF-SHA256 of the secret, with the salt and a fixed label, straight into a bytearray."""
    key = bytearray(KEY_BYTES)
    kdf = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, info=label)
    kdf.derive_into(secret, key)
    return key


def _derive_keys(text: Sensitive[str], salt: bytes) -> tuple[bytearray, bytearray]:
    """Return the chat key and the locked-writes private key for a secret and a salt.

    The secret's bytes are overwritten before this returns. Raises ``InvalidSecret``.
    """
    secret = parse_unlock_secret(text).reveal()
    with _wiped(secret):
        chat_key = _derive(secret, salt, _CHAT_KEY_LABEL)
        locked_writes_key = _derive(secret, salt, _LOCKED_WRITES_KEY_LABEL)
    return chat_key, locked_writes_key


def _public_key_of(private_key: bytearray) -> bytes:
    """The X25519 public key that belongs to a private key."""
    return X25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes_raw()


# --- The two ciphers -----------------------------------------------------------------------


def _refuse_a_wiped_key(key: bytearray) -> None:
    """Refuse a key that is all zeros: that is what a discarded key looks like.

    ``ChatKeys`` already refuses use after ``discard()``; this is a second guard, so that
    nothing is ever encrypted under a wiped key.
    """
    if not any(key):
        raise KeysDiscarded("the key has been overwritten: the system is locked")


def _seal_with_key(key: bytearray, plain: bytes, data: bytes) -> bytes:
    """Format 1: the format byte, a fresh random nonce, then AES-256-GCM's output."""
    _refuse_a_wiped_key(key)
    nonce = secrets.token_bytes(NONCE_BYTES)
    return bytes([FieldFormat.CHAT_KEY]) + nonce + AESGCM(key).encrypt(nonce, plain, data)


def _decrypt(key: bytearray, nonce: bytes, sealed: bytes, data: bytes) -> bytes | None:
    """AES-256-GCM decryption; None if the authentication fails (wrong key or place)."""
    with suppress(InvalidTag):
        return AESGCM(key).decrypt(nonce, sealed, data)
    return None


def _open_with_key(key: bytearray, blob: bytes, data: bytes) -> bytes | None:
    """Open a format-1 value; None if the key or the place is wrong, or it was changed."""
    _refuse_a_wiped_key(key)
    return _decrypt(key, blob[1 : 1 + NONCE_BYTES], blob[1 + NONCE_BYTES :], data)


def _locked_value_key(shared: bytes, one_off_public: bytes, recipient_public: bytes) -> bytearray:
    """The AES-256 key of one format-2 value: HKDF-SHA256 of the X25519 shared secret.

    Both public keys are bound into the label, so the key belongs to this exchange only.
    """
    key = bytearray(KEY_BYTES)
    label = _LOCKED_WRITE_VALUE_LABEL + b"\x00" + one_off_public + recipient_public
    kdf = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=label)
    kdf.derive_into(shared, key)
    return key


def _exchange(private: X25519PrivateKey, public_key: bytes) -> bytes | None:
    """The X25519 shared secret, or None for a public key that gives none (a low-order
    point, such as all zeros: never an honest key)."""
    with suppress(ValueError):
        return private.exchange(X25519PublicKey.from_public_bytes(public_key))
    return None


def _seal_locked(recipient_public: bytes, plain: bytes, data: bytes) -> bytes:
    """Format 2: encrypt to the locked-writes public key, with a one-off key pair."""
    one_off = X25519PrivateKey.generate()
    one_off_public = one_off.public_key().public_bytes_raw()
    shared = _exchange(one_off, recipient_public)
    if shared is None:
        raise BadCryptoMeta("the locked-writes public key is not a usable key")
    key = _locked_value_key(shared, one_off_public, recipient_public)
    with _wiped(key):
        nonce = secrets.token_bytes(NONCE_BYTES)
        sealed = AESGCM(key).encrypt(nonce, plain, data)
    return bytes([FieldFormat.LOCKED]) + one_off_public + nonce + sealed


def _open_locked(private_key: bytearray, blob: bytes, data: bytes) -> bytes | None:
    """Open a format-2 value with the locked-writes private key; None if it cannot be
    opened (changed, moved, or written to another public key)."""
    _refuse_a_wiped_key(private_key)
    one_off_public = blob[1 : 1 + PUBLIC_KEY_BYTES]
    nonce_at = 1 + PUBLIC_KEY_BYTES
    nonce, sealed = blob[nonce_at : nonce_at + NONCE_BYTES], blob[nonce_at + NONCE_BYTES :]
    private = X25519PrivateKey.from_private_bytes(private_key)
    shared = _exchange(private, one_off_public)
    if shared is None:
        return None
    recipient_public = private.public_key().public_bytes_raw()
    key = _locked_value_key(shared, one_off_public, recipient_public)
    with _wiped(key):
        return _decrypt(key, nonce, sealed, data)


# --- crypto_meta ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class CryptoMeta:
    """The crypto_meta row (5.3, 5.5): what is needed to check an unlock and to write
    while locked. It holds no secret.

    Either all three key fields are there (a chat key exists: "unlock at start" is on),
    or none is. With them, the generation is 1 or more. Without them it may be any
    number from 0: 0 before any chat key was set up, and, once switching "unlock at
    start" off is built (a later story), the number it had, raised (5.5). Anything else
    raises ``BadCryptoMeta``, so a row read from the database is checked as it is read.
    """

    chat_key_generation: int
    kdf_salt: bytes | None = None
    check_value: bytes | None = None
    locked_writes_public_key: bytes | None = None

    def __post_init__(self) -> None:
        generation = self.chat_key_generation
        if type(generation) is not int or not 0 <= generation <= _LARGEST_ROW_ID:
            raise BadCryptoMeta("the chat-key generation is not a whole number from 0 up")
        fields = (self.kdf_salt, self.check_value, self.locked_writes_public_key)
        if all(field is None for field in fields):
            return
        if any(not isinstance(field, bytes) for field in fields):
            raise BadCryptoMeta("the salt, the check value and the public key go together")
        if generation < 1:
            raise BadCryptoMeta("a chat key has a generation of 1 or more")
        if len(self.kdf_salt or b"") != SALT_BYTES:
            raise BadCryptoMeta("the salt is not of the right size")
        if len(self.locked_writes_public_key or b"") != PUBLIC_KEY_BYTES:
            raise BadCryptoMeta("the locked-writes public key is not of the right size")
        check = self.check_value or b""
        expected = _SHORTEST[FieldFormat.CHAT_KEY] + len(CHECK_TEXT)
        if len(check) != expected or check[0] != FieldFormat.CHAT_KEY:
            raise BadCryptoMeta("the check value is not of the right form")

    @property
    def has_chat_key(self) -> bool:
        """Whether a chat key is set up ("unlock at start" on): then there is something
        to unlock, and a public key to write to while locked."""
        return self.kdf_salt is not None


def new_crypto_meta(secret: Sensitive[str], *, generation: int = 1) -> CryptoMeta:
    """Make the crypto_meta row for an unlock secret: a new random salt, the check value,
    the locked-writes public key and the generation number.

    Set-up uses generation 1; a rotation (a later story) passes the next number. The
    salt is new every time. Raises ``InvalidSecret`` for a malformed secret.
    """
    if type(generation) is not int or not 1 <= generation <= _LARGEST_ROW_ID:
        raise ValueError("a chat key has a generation of 1 or more")
    salt = secrets.token_bytes(SALT_BYTES)
    chat_key, locked_writes_key = _derive_keys(secret, salt)
    with _wiped(chat_key, locked_writes_key):
        check_value = _seal_with_key(chat_key, CHECK_TEXT, _check_value_data(generation))
        public_key = _public_key_of(locked_writes_key)
    return CryptoMeta(
        kdf_salt=salt,
        chat_key_generation=generation,
        check_value=check_value,
        locked_writes_public_key=public_key,
    )


def unlock(meta: CryptoMeta, secret: Sensitive[str]) -> ChatKeys:
    """Derive the keys from a pasted secret and prove them on the check value (5.5, 7.7).

    Raises ``InvalidSecret`` if the text is not an unlock secret at all, ``WrongSecret`` if
    it is not this database's, ``WrongMode`` if "unlock at start" is off (no chat key),
    and ``BadCryptoMeta`` if the stored row is not right: the check value does not hold
    the known text, or the check value opens but the stored public key is not the one
    that belongs to the secret (the row was changed; ``repaired_crypto_meta`` mends that
    case). Secrets and keys are never compared with ``==``: AES-GCM's authentication
    decides.
    """
    public_key = meta.locked_writes_public_key
    chat_key, locked_writes_key = _proven_keys(meta, secret)
    with _wiped_if_raised(chat_key, locked_writes_key):
        derived_public_key = _public_key_of(locked_writes_key)
        if public_key is None or not hmac.compare_digest(derived_public_key, public_key):
            raise BadCryptoMeta("the locked-writes public key does not belong to this secret")
    return ChatKeys(chat_key, locked_writes_key, meta.chat_key_generation)


def repaired_crypto_meta(meta: CryptoMeta, secret: Sensitive[str]) -> CryptoMeta:
    """Return the row with its locked-writes public key worked out again from the secret.

    For when ``unlock`` raised ``BadCryptoMeta`` because the stored public key does not
    belong to the secret. The check value still proves the secret right, so the salt,
    the generation and the check value are kept and only the public key is replaced. The
    caller saves the result (``save_crypto_meta``) and tells the parent; any value that
    was written while locked to the wrong key stays unreadable (``DamagedValue``). A row
    that is already right comes back equal. Raises as ``unlock`` does, except for the
    public key.
    """
    chat_key, locked_writes_key = _proven_keys(meta, secret)
    with _wiped(chat_key, locked_writes_key):
        public_key = _public_key_of(locked_writes_key)
    return replace(meta, locked_writes_public_key=public_key)


def _proven_keys(meta: CryptoMeta, secret: Sensitive[str]) -> tuple[bytearray, bytearray]:
    """Derive the chat key and the locked-writes private key from the secret and the
    stored salt, and prove the chat key on the check value. Nothing is left unwiped if
    this raises."""
    salt, check_value = meta.kdf_salt, meta.check_value
    if salt is None or check_value is None:
        raise WrongMode('"unlock at start" is off: there is no chat key to unlock')
    chat_key, locked_writes_key = _derive_keys(secret, salt)
    with _wiped_if_raised(chat_key, locked_writes_key):
        data = _check_value_data(meta.chat_key_generation)
        found = _open_with_key(chat_key, check_value, data)
        if found is None:
            raise WrongSecret("that is not the unlock secret of this system")
        if not hmac.compare_digest(found, CHECK_TEXT):
            raise BadCryptoMeta("the check value does not hold the known text")
    return chat_key, locked_writes_key


_META_COLUMNS = "kdf_salt, chat_key_generation, check_value, locked_writes_public_key"


def write_crypto_meta(conn: sqlite3.Connection, meta: CryptoMeta) -> None:
    """Write the crypto_meta row (id 1), replacing the one there, inside the caller's write.

    It replaces stored key material, so the block must be ``db.write(erasing=True)``. A
    rotation (a later story) does this in the same block as rewriting every encrypted
    field (5.5).
    """
    conn.execute(
        "INSERT INTO crypto_meta (id, kdf_salt, chat_key_generation, check_value, "
        "locked_writes_public_key) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT (id) DO UPDATE SET kdf_salt = excluded.kdf_salt, "
        "chat_key_generation = excluded.chat_key_generation, "
        "check_value = excluded.check_value, "
        "locked_writes_public_key = excluded.locked_writes_public_key",
        (meta.kdf_salt, meta.chat_key_generation, meta.check_value, meta.locked_writes_public_key),
    )


def read_crypto_meta(conn: sqlite3.Connection) -> CryptoMeta | None:
    """Read the crypto_meta row, or None if there is none yet. Raises ``BadCryptoMeta``."""
    row = conn.execute(
        "SELECT kdf_salt, chat_key_generation, check_value, locked_writes_public_key "
        "FROM crypto_meta WHERE id = 1"
    ).fetchone()
    if row is None:
        return None
    salt, generation, check_value, public_key = row
    return CryptoMeta(
        kdf_salt=salt,
        chat_key_generation=generation,
        check_value=check_value,
        locked_writes_public_key=public_key,
    )


def save_crypto_meta(db: Database, meta: CryptoMeta) -> None:
    """Write the crypto_meta row in an erasing write of its own (old key material is replaced)."""
    with db.write(erasing=True) as conn:
        write_crypto_meta(conn, meta)


def load_crypto_meta(db: Database) -> CryptoMeta | None:
    """Read the crypto_meta row, or None if there is none yet. Raises ``BadCryptoMeta``."""
    with db.read() as conn:
        return read_crypto_meta(conn)


# --- The three states ----------------------------------------------------------------------


class Sealer(Protocol):
    """Whatever stores text in the current state: ``ChatKeys`` (unlocked), ``LockedSealer``
    (locked) or ``PlainSealer`` ("unlock at start" off)."""

    def seal(self, text: Sensitive[str], column: Column, row_id: RowId) -> bytes:
        """Return the value to store for ``text`` in ``column`` of the row ``row_id``."""
        ...


class ChatKeys:
    """The unlocked keys: the chat key and the locked-writes private key (7.7).

    Made by ``unlock()``. Writes format 1; reads formats 1 and 2. ``discard()`` overwrites
    both keys with zeros and makes the object unusable (``KeysDiscarded``). It may be
    used from several threads: each operation holds a lock, so a discard never happens
    half-way through one (which could otherwise encrypt under a half-zeroed key). The
    object cannot be copied or pickled, and printing it shows no key. See the module's
    docstring for what overwriting can and cannot reach.
    """

    __slots__ = ("_chat_key", "_discarded", "_generation", "_guard", "_locked_writes_key")

    def __init__(self, chat_key: bytearray, locked_writes_key: bytearray, generation: int) -> None:
        """Take over the two key buffers (this object overwrites them when discarded)."""
        self._chat_key = chat_key
        self._locked_writes_key = locked_writes_key
        self._generation = generation
        self._guard = threading.Lock()
        self._discarded = False

    @property
    def generation(self) -> int:
        """The chat-key generation these keys belong to."""
        return self._generation

    @property
    def discarded(self) -> bool:
        """Whether ``discard()`` has been called."""
        return self._discarded

    def seal(self, text: Sensitive[str], column: Column, row_id: RowId) -> bytes:
        """Encrypt text for its place as format 1, with a fresh random nonce.

        The text must be valid Unicode: a lone surrogate raises ``ValueError``. The code
        that takes text in (the chat flow) is to hand over only valid text.
        """
        plain = _text_bytes(text)
        data = _field_data(FieldFormat.CHAT_KEY, column, row_id)
        with self._guard:
            self._refuse_if_discarded()
            return _seal_with_key(self._chat_key, plain, data)

    def open(self, blob: bytes, column: Column, row_id: RowId) -> Sensitive[str]:
        """Decrypt a format-1 or format-2 value from its place.

        Raises ``DamagedValue`` if it was changed, moved or encrypted under another key,
        and ``WrongMode`` for a plain (format 0) value. Callers skip NULL columns (an
        answer that never came, an event with no note): None raises ``TypeError``.
        """
        with self._guard:
            return self._open(blob, column, row_id)

    def reencrypt(self, blob: bytes, column: Column, row_id: RowId) -> bytes:
        """Re-encrypt a value written while locked (format 2) as format 1, for the same place.

        Raises ``WrongMode`` for a value of any other format (see ``needs_reencryption``),
        and as ``open`` does. Callers skip NULL columns. The caller stores the result in
        an erasing write, so the old value is overwritten. The lock is held for both
        halves, so a discard cannot fall between them.
        """
        if format_of(blob) is not FieldFormat.LOCKED:
            raise WrongMode("only a value written while locked is re-encrypted")
        data = _field_data(FieldFormat.CHAT_KEY, column, row_id)
        with self._guard:
            text = self._open(blob, column, row_id)
            return _seal_with_key(self._chat_key, _text_bytes(text), data)

    def _open(self, blob: bytes, column: Column, row_id: RowId) -> Sensitive[str]:
        """``open``, for a caller that already holds the lock."""
        found = format_of(blob)
        data = _field_data(found, column, row_id)
        if found is FieldFormat.PLAIN:
            raise WrongMode("a plain value was found while the text is encrypted")
        self._refuse_if_discarded()
        if found is FieldFormat.LOCKED:
            plain = _open_locked(self._locked_writes_key, blob, data)
        else:
            plain = _open_with_key(self._chat_key, blob, data)
        if plain is None:
            raise DamagedValue(_CANNOT_OPEN)
        return _text_of(plain)

    def discard(self) -> None:
        """Overwrite both keys with zeros and refuse every later use. Safe to call twice."""
        with self._guard:
            _wipe(self._chat_key)
            _wipe(self._locked_writes_key)
            self._discarded = True

    def _refuse_if_discarded(self) -> None:
        if self._discarded:
            raise KeysDiscarded("the keys have been discarded: the system is locked")

    def __repr__(self) -> str:
        state = "discarded" if self._discarded else "unlocked"
        return f"<ChatKeys generation={self._generation} {state}>"

    def __reduce__(self) -> NoReturn:
        # Refuses pickling, copy.copy and copy.deepcopy: a copy would be a key never wiped.
        raise TypeError("ChatKeys cannot be copied or pickled")

    def __del__(self) -> None:
        # Overwrite the keys of an object dropped without discard(). Nothing else can
        # reach the object by now, so the lock is not needed.
        for name in ("_chat_key", "_locked_writes_key"):
            buffer = getattr(self, name, None)
            if isinstance(buffer, bytearray):
                _wipe(buffer)


class LockedSealer:
    """Writes text while locked (5.5): format 2, to the locked-writes public key in
    crypto_meta. It cannot read anything, not even what it wrote."""

    __slots__ = ("_public_key",)

    def __init__(self, meta: CryptoMeta) -> None:
        """Take the public key from crypto_meta, and check that it can be written to.

        Raises ``WrongMode`` if there is none ("unlock at start" off) and ``BadCryptoMeta``
        if it is not a usable key (a low-order point, which an honest key never is).
        """
        public_key = meta.locked_writes_public_key
        if public_key is None:
            raise WrongMode('"unlock at start" is off: there is no locked-writes public key')
        if _exchange(X25519PrivateKey.generate(), public_key) is None:
            raise BadCryptoMeta("the locked-writes public key is not a usable key")
        self._public_key = public_key

    def seal(self, text: Sensitive[str], column: Column, row_id: RowId) -> bytes:
        """Encrypt text for its place as format 2, with a fresh one-off key pair and nonce.

        A lone surrogate raises ``ValueError``, as for ``ChatKeys.seal``.
        """
        plain = _text_bytes(text)
        data = _field_data(FieldFormat.LOCKED, column, row_id)
        return _seal_locked(self._public_key, plain, data)

    def __repr__(self) -> str:
        return "<LockedSealer>"


class PlainSealer:
    """Stores text unencrypted (format 0), for when "unlock at start" is off (4.5).

    It checks the place all the same, so that calling code is the same in every state.
    It reads format 0 only: an encrypted value raises ``WrongMode``.
    """

    __slots__ = ()

    def seal(self, text: Sensitive[str], column: Column, row_id: RowId) -> bytes:
        """Return the text as format 0. A lone surrogate raises ``ValueError``."""
        plain = _text_bytes(text)
        _row_text(column, row_id)
        return bytes([FieldFormat.PLAIN]) + plain

    def open(self, blob: bytes, column: Column, row_id: RowId) -> Sensitive[str]:
        """Return the text of a format-0 value. Callers skip NULL columns."""
        _row_text(column, row_id)
        if format_of(blob) is not FieldFormat.PLAIN:
            raise WrongMode('an encrypted value was found while "unlock at start" is off')
        return _text_of(blob[1:])

    def __repr__(self) -> str:
        return "<PlainSealer>"
