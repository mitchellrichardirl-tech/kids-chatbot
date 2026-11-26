"""Level A: encryption of stored text (ARCHITECTURE.md 5.5, 4.5, 7.7, 7.8; backlog M1-03).

Done when: values round trip; a value moved to another row or column fails; a wrong
secret is detected. The known-answer tests at the top pin the key derivation and the
stored layout: if one of them ever fails, every family's archive would become unreadable
after an update, so the code is wrong, not the test.
"""

import base64
import copy
import ctypes
import dataclasses
import gc
import hashlib
import hmac
import pickle
import re
import threading
from collections.abc import Iterator

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from kidschat.archive import crypto
from kidschat.archive.crypto import (
    CHECK_TEXT,
    BadCryptoMeta,
    ChatKeys,
    Column,
    CryptoError,
    CryptoMeta,
    DamagedValue,
    FieldFormat,
    InvalidSecret,
    KeysDiscarded,
    LockedSealer,
    PlainSealer,
    WrongMode,
    WrongSecret,
    format_of,
    generate_unlock_secret,
    needs_reencryption,
    new_crypto_meta,
    parse_unlock_secret,
    repaired_crypto_meta,
    unlock,
)
from kidschat.ids import new_id
from kidschat.logs import Sensitive

pytestmark = pytest.mark.unit

# --- Known answers ---------------------------------------------------------------------
# A made-up secret (the bytes 0 to 31) and salt (100 to 131). Never a real family's.

KAT_SECRET = bytes(range(32))
KAT_SECRET_TEXT = "AAAQ-EAYE-AUDA-OCAJ-BIFQ-YDIO-B4IB-CEQT-CQKR-MFYY-DENB-WHA5-DYPV-BBCK"
KAT_SALT = bytes(range(100, 132))
KAT_CHAT_KEY = bytes.fromhex("e96097f85e8e173b891175372adfe60642fa8c569eb3a7200f9f8cc25967e49a")
KAT_LOCKED_WRITES_KEY = bytes.fromhex(
    "920361844655c9aa33a79e8abe3e97194563fd4303ea1ffa0d84b4aa2997b74c"
)
KAT_PUBLIC_KEY = bytes.fromhex("c47893ed4b32e7e26e7ae6b24f25a8ea23a8ac8c9ab2e4a7a74fb14a69e8f92e")
# The check value for generation 1, and two stored values of the text KAT_TEXT: format 1
# in message.text of KAT_MESSAGE, format 2 in guardrail_event.note of event 42. Each was
# made once by this module and pasted here; the nonces in them are random.
KAT_CHECK_VALUE = bytes.fromhex(
    "01bc01388f6378eb16246c4c1fb14d6a3db8c4cd7c956c25143838ef5eacda862917996ef2f27ea2"
    "5d1a6983b161cab73ec0a31b"
)
KAT_TEXT = "Slán go fóill 👋"
KAT_MESSAGE = "0123456789abcdef0123456789abcdef"
KAT_EVENT = 42
KAT_FORMAT_1 = bytes.fromhex(
    "01691d2beb6d24d5b6648eb3b15a6df134f2ebe0d94f58594e61421f5d66902ce7eb41d03e226fafd31f"
    "1e01f61a53246e"
)
KAT_FORMAT_2 = bytes.fromhex(
    "02c7ac7faf5b0c183c0ceeb15f05b693ae86edda5e8f30228070713d11290c7852bbf6c1f7bdd43954"
    "2bb660b397359ecaa31b0f483b8bb9e3ee561b2036da2e35c9d9887311bbff5e21ae37665a19805c"
)

MESSAGE = Column.MESSAGE_TEXT
NOTE = Column.GUARDRAIL_EVENT_NOTE

# Texts a child or a parent might store: nothing, one letter, Irish with fadas, emoji
# (including a family joined with zero-width joiners), a zero byte, and a long text.
TEXTS = [
    "",
    "a",
    "Dia dhuit! Conas atá tú? Seán, Siobhán, Áine, Éabha, Íde, Órla agus Úna.",
    "I 💚 my dog 🐶 — 👨‍👩‍👧‍👦 and 🇮🇪",
    "before\x00after",
    "Why is the sky blue? " * 5000,
]


def hkdf_by_hand(key_material: bytes, salt: bytes, info: bytes) -> bytes:
    """HKDF-SHA256 for 32 bytes, written out from RFC 5869, to check the library's use."""
    pseudo_random_key = hmac.new(salt, key_material, hashlib.sha256).digest()
    return hmac.new(pseudo_random_key, info + b"\x01", hashlib.sha256).digest()


def kat_meta() -> CryptoMeta:
    return CryptoMeta(
        kdf_salt=KAT_SALT,
        chat_key_generation=1,
        check_value=KAT_CHECK_VALUE,
        locked_writes_public_key=KAT_PUBLIC_KEY,
    )


def hidden(text: str) -> Sensitive[str]:
    return Sensitive(text)


@pytest.fixture
def secret() -> Sensitive[str]:
    return generate_unlock_secret()


@pytest.fixture
def meta(secret: Sensitive[str]) -> CryptoMeta:
    return new_crypto_meta(secret)


@pytest.fixture
def keys(meta: CryptoMeta, secret: Sensitive[str]) -> Iterator[ChatKeys]:
    unlocked = unlock(meta, secret)
    yield unlocked
    unlocked.discard()


@pytest.fixture
def message_id() -> str:
    return new_id()


# --- Known-answer tests --------------------------------------------------------------------


def test_the_text_form_of_a_fixed_secret_never_changes() -> None:
    assert parse_unlock_secret(Sensitive(KAT_SECRET_TEXT)).reveal() == bytearray(KAT_SECRET)
    # The last 5 characters hold the checksum: 3 bytes of SHA-256 over a label and the secret.
    checksum = hashlib.sha256(b"kidschat unlock secret checksum v1\x00" + KAT_SECRET).digest()[:3]
    expected = base64.b32encode(KAT_SECRET + checksum).decode()
    assert KAT_SECRET_TEXT.replace("-", "") == expected


def test_a_fixed_secret_and_salt_always_give_the_same_keys() -> None:
    chat_key = crypto._derive(bytearray(KAT_SECRET), KAT_SALT, crypto._CHAT_KEY_LABEL)
    locked = crypto._derive(bytearray(KAT_SECRET), KAT_SALT, crypto._LOCKED_WRITES_KEY_LABEL)
    assert bytes(chat_key) == KAT_CHAT_KEY
    assert bytes(locked) == KAT_LOCKED_WRITES_KEY
    assert crypto._public_key_of(locked) == KAT_PUBLIC_KEY


def test_the_keys_are_hkdf_sha256_with_the_written_labels() -> None:
    # Worked out here without the library, so the pinned values mean what they claim.
    assert hkdf_by_hand(KAT_SECRET, KAT_SALT, b"kidschat chat key v1") == KAT_CHAT_KEY
    assert (
        hkdf_by_hand(KAT_SECRET, KAT_SALT, b"kidschat locked-writes key v1")
        == KAT_LOCKED_WRITES_KEY
    )
    public = X25519PrivateKey.from_private_bytes(KAT_LOCKED_WRITES_KEY).public_key()
    assert public.public_bytes_raw() == KAT_PUBLIC_KEY


def test_x25519_matches_rfc_7748() -> None:
    # RFC 7748, section 6.1: an independent check of how the public key is worked out.
    alice_private = "77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a"
    alice_public = "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
    bob_private = "5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb"
    bob_public = "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"
    shared = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"
    assert crypto._public_key_of(bytearray.fromhex(alice_private)).hex() == alice_public
    assert crypto._public_key_of(bytearray.fromhex(bob_private)).hex() == bob_public
    alice = X25519PrivateKey.from_private_bytes(bytes.fromhex(alice_private))
    found = crypto._exchange(alice, bytes.fromhex(bob_public))
    assert found is not None and found.hex() == shared


def test_a_stored_check_value_and_stored_values_stay_readable() -> None:
    keys = unlock(kat_meta(), Sensitive(KAT_SECRET_TEXT))
    assert keys.open(KAT_FORMAT_1, MESSAGE, KAT_MESSAGE).reveal() == KAT_TEXT
    assert keys.open(KAT_FORMAT_2, NOTE, KAT_EVENT).reveal() == KAT_TEXT


def test_format_1_is_aes_gcm_with_the_written_associated_data() -> None:
    nonce, sealed = KAT_FORMAT_1[1:13], KAT_FORMAT_1[13:]
    data = b"kidschat v1\x00message.text\x00" + KAT_MESSAGE.encode() + b"\x001"
    assert AESGCM(KAT_CHAT_KEY).decrypt(nonce, sealed, data) == KAT_TEXT.encode()
    check_data = b"kidschat v1\x00crypto_meta.check_value\x001\x001"
    check = AESGCM(KAT_CHAT_KEY).decrypt(KAT_CHECK_VALUE[1:13], KAT_CHECK_VALUE[13:], check_data)
    assert check == CHECK_TEXT == b"kidschat check value v1"


def test_format_2_is_x25519_then_hkdf_then_aes_gcm_as_written() -> None:
    one_off_public, nonce, sealed = KAT_FORMAT_2[1:33], KAT_FORMAT_2[33:45], KAT_FORMAT_2[45:]
    private = X25519PrivateKey.from_private_bytes(KAT_LOCKED_WRITES_KEY)
    shared = private.exchange(X25519PublicKey.from_public_bytes(one_off_public))
    info = b"kidschat locked write v1\x00" + one_off_public + KAT_PUBLIC_KEY
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(shared)
    data = b"kidschat v1\x00guardrail_event.note\x0042\x002"
    assert AESGCM(key).decrypt(nonce, sealed, data) == KAT_TEXT.encode()


# --- The unlock secret ---------------------------------------------------------------------


def test_a_new_secret_is_56_characters_in_groups_of_4(secret: Sensitive[str]) -> None:
    assert isinstance(secret, Sensitive)
    assert re.fullmatch(r"([A-Z2-7]{4}-){13}[A-Z2-7]{4}", secret.reveal())


def test_a_new_secret_is_256_bits_and_reads_back(secret: Sensitive[str]) -> None:
    raw = parse_unlock_secret(secret).reveal()
    assert isinstance(raw, bytearray)
    assert len(raw) == 32


def test_every_new_secret_is_different() -> None:
    made = {generate_unlock_secret().reveal() for _ in range(50)}
    assert len(made) == 50


@pytest.mark.parametrize(
    "pasted",
    [
        KAT_SECRET_TEXT,
        KAT_SECRET_TEXT.lower(),
        KAT_SECRET_TEXT.replace("-", ""),
        KAT_SECRET_TEXT.replace("-", " "),
        KAT_SECRET_TEXT + "\n",
        KAT_SECRET_TEXT + "\r\n",
        "  " + KAT_SECRET_TEXT + " \t",
        KAT_SECRET_TEXT.replace("-", " - "),
        KAT_SECRET_TEXT.replace("-", "")[:10] + "-" + KAT_SECRET_TEXT.replace("-", "")[10:],
    ],
)
def test_parsing_forgives_case_spaces_hyphens_and_line_ends(pasted: str) -> None:
    assert parse_unlock_secret(Sensitive(pasted)).reveal() == bytearray(KAT_SECRET)


@pytest.mark.parametrize(
    "pasted",
    [
        "",
        "-",
        KAT_SECRET_TEXT[:-1],  # one character short
        KAT_SECRET_TEXT + "A",  # one too many
        KAT_SECRET_TEXT[:-5],  # the last group lost
        KAT_SECRET_TEXT + "=",  # base32 padding is not part of the form
        KAT_SECRET_TEXT.replace("A", "0", 1),  # 0, 1, 8 and 9 are not base32
        KAT_SECRET_TEXT.replace("B", "8", 1),
        KAT_SECRET_TEXT.replace("-", "\t", 1),  # a tab inside
        KAT_SECRET_TEXT.replace("-", "\n", 1),  # a line end inside
        KAT_SECRET_TEXT.replace("-", "_"),
        KAT_SECRET_TEXT.replace("A", "Á", 1),  # a letter with a fada
        KAT_SECRET_TEXT.replace("A", "Ａ", 1),  # a full-width letter
        KAT_SECRET_TEXT.replace("BIFQ", "B\u0131FQ"),  # dotless i, whose upper case is I
        KAT_SECRET_TEXT.replace("BIFQ", "B\u0130FQ"),  # dotted capital I
        KAT_SECRET_TEXT[:-2] + "\u00df",  # ß, whose upper case is SS
        KAT_SECRET_TEXT.replace("A", "a\u0301", 1),  # a combining accent
        KAT_SECRET_TEXT[:-1] + "\u200b" + KAT_SECRET_TEXT[-1],  # a zero-width space
    ],
)
def test_parsing_refuses_anything_else(pasted: str) -> None:
    with pytest.raises(InvalidSecret):
        parse_unlock_secret(Sensitive(pasted))


def test_every_single_character_mistake_is_caught_by_the_checksum() -> None:
    compact = KAT_SECRET_TEXT.replace("-", "")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    for position, original in enumerate(compact):
        for other in alphabet.replace(original, ""):
            mistyped = compact[:position] + other + compact[position + 1 :]
            with pytest.raises(InvalidSecret, match="character is wrong"):
                parse_unlock_secret(Sensitive(mistyped))


def test_two_characters_swapped_are_caught() -> None:
    compact = KAT_SECRET_TEXT.replace("-", "")
    for position in range(len(compact) - 1):
        first, second = compact[position], compact[position + 1]
        if first == second:
            continue
        swapped = compact[:position] + second + first + compact[position + 2 :]
        with pytest.raises(InvalidSecret):
            parse_unlock_secret(Sensitive(swapped))


def test_the_length_message_counts_characters_without_showing_them() -> None:
    with pytest.raises(InvalidSecret, match="should have 56") as caught:
        parse_unlock_secret(Sensitive(KAT_SECRET_TEXT[:20]))
    assert KAT_SECRET_TEXT[:4] not in str(caught.value)


def test_the_secret_must_arrive_wrapped_in_sensitive() -> None:
    with pytest.raises(TypeError):
        parse_unlock_secret(KAT_SECRET_TEXT)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        parse_unlock_secret(Sensitive(KAT_SECRET_TEXT.encode()))  # type: ignore[arg-type]


def test_invalid_and_wrong_secret_are_different_errors() -> None:
    assert issubclass(InvalidSecret, CryptoError)
    assert issubclass(WrongSecret, CryptoError)
    assert not issubclass(InvalidSecret, WrongSecret)
    assert not issubclass(WrongSecret, InvalidSecret)


# --- crypto_meta and unlocking -------------------------------------------------------------


def test_set_up_makes_a_complete_crypto_meta(meta: CryptoMeta) -> None:
    assert meta.chat_key_generation == 1
    assert meta.has_chat_key
    assert meta.kdf_salt is not None and len(meta.kdf_salt) == 32
    assert meta.locked_writes_public_key is not None and len(meta.locked_writes_public_key) == 32
    assert meta.check_value is not None
    assert format_of(meta.check_value) is FieldFormat.CHAT_KEY


def test_each_set_up_has_a_new_salt_and_so_new_keys(secret: Sensitive[str]) -> None:
    first, second = new_crypto_meta(secret), new_crypto_meta(secret)
    assert first.kdf_salt != second.kdf_salt
    assert first.locked_writes_public_key != second.locked_writes_public_key
    with pytest.raises(WrongSecret):  # the first salt's check value with the second salt
        unlock(dataclasses.replace(second, check_value=first.check_value), secret)


def test_a_later_generation_can_be_made(secret: Sensitive[str]) -> None:
    meta = new_crypto_meta(secret, generation=7)
    assert meta.chat_key_generation == 7
    assert unlock(meta, secret).generation == 7


@pytest.mark.parametrize("generation", [0, -1, True, 1.0, 2**63])
def test_set_up_refuses_a_generation_below_1(secret: Sensitive[str], generation: object) -> None:
    with pytest.raises(ValueError):
        new_crypto_meta(secret, generation=generation)  # type: ignore[arg-type]


def test_set_up_refuses_a_malformed_secret() -> None:
    with pytest.raises(InvalidSecret):
        new_crypto_meta(Sensitive("not a secret"))


def test_the_right_secret_unlocks(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    keys = unlock(meta, secret)
    assert keys.generation == 1
    assert not keys.discarded


def test_the_right_secret_unlocks_as_pasted(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    pasted = " " + secret.reveal().lower().replace("-", " ") + "\r\n"
    unlock(meta, Sensitive(pasted))


def test_a_wrong_secret_is_detected(meta: CryptoMeta) -> None:
    with pytest.raises(WrongSecret):
        unlock(meta, generate_unlock_secret())


def test_a_malformed_secret_is_invalid_not_wrong(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    with pytest.raises(InvalidSecret):
        unlock(meta, Sensitive(secret.reveal()[:-1]))


def test_a_check_value_from_another_secret_fails(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    other = new_crypto_meta(generate_unlock_secret())
    with pytest.raises(WrongSecret):
        unlock(dataclasses.replace(meta, check_value=other.check_value), secret)


def test_a_check_value_of_another_generation_fails(
    meta: CryptoMeta, secret: Sensitive[str]
) -> None:
    with pytest.raises(WrongSecret):
        unlock(dataclasses.replace(meta, chat_key_generation=2), secret)


def test_a_salt_that_was_changed_fails(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    assert meta.kdf_salt is not None
    changed = bytes([meta.kdf_salt[0] ^ 1]) + meta.kdf_salt[1:]
    with pytest.raises(WrongSecret):
        unlock(dataclasses.replace(meta, kdf_salt=changed), secret)


def test_a_changed_check_value_fails(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    assert meta.check_value is not None
    for position in range(1, len(meta.check_value)):
        value = bytearray(meta.check_value)
        value[position] ^= 0x01
        with pytest.raises(WrongSecret):
            unlock(dataclasses.replace(meta, check_value=bytes(value)), secret)


def test_a_public_key_that_does_not_belong_to_the_secret_is_found(
    meta: CryptoMeta, secret: Sensitive[str]
) -> None:
    other = new_crypto_meta(generate_unlock_secret())
    swapped = dataclasses.replace(meta, locked_writes_public_key=other.locked_writes_public_key)
    with pytest.raises(BadCryptoMeta):
        unlock(swapped, secret)


def test_a_check_value_with_other_text_is_found() -> None:
    chat_key = bytearray(KAT_CHAT_KEY)
    other_text = b"x" * len(CHECK_TEXT)
    check = crypto._seal_with_key(chat_key, other_text, crypto._check_value_data(1))
    with pytest.raises(BadCryptoMeta):
        unlock(dataclasses.replace(kat_meta(), check_value=check), Sensitive(KAT_SECRET_TEXT))


def test_a_public_key_that_does_not_belong_is_repaired(
    meta: CryptoMeta, secret: Sensitive[str]
) -> None:
    other = new_crypto_meta(generate_unlock_secret())
    swapped = dataclasses.replace(meta, locked_writes_public_key=other.locked_writes_public_key)
    repaired = repaired_crypto_meta(swapped, secret)
    assert repaired == meta  # same salt, generation and check value; the right public key
    unlock(repaired, secret).discard()


def test_a_meta_that_is_right_comes_back_from_repair_unchanged(
    meta: CryptoMeta, secret: Sensitive[str]
) -> None:
    assert repaired_crypto_meta(meta, secret) == meta


def test_repair_needs_the_right_secret(meta: CryptoMeta, secret: Sensitive[str]) -> None:
    with pytest.raises(WrongSecret):
        repaired_crypto_meta(meta, generate_unlock_secret())
    with pytest.raises(InvalidSecret):
        repaired_crypto_meta(meta, Sensitive("not a secret"))
    with pytest.raises(WrongMode):
        repaired_crypto_meta(CryptoMeta(chat_key_generation=0), secret)
    with pytest.raises(WrongSecret):  # the generation is part of what the check value proves
        repaired_crypto_meta(dataclasses.replace(meta, chat_key_generation=5), secret)


def test_repair_does_not_mend_a_check_value_with_other_text() -> None:
    chat_key = bytearray(KAT_CHAT_KEY)
    other_text = b"x" * len(CHECK_TEXT)
    check = crypto._seal_with_key(chat_key, other_text, crypto._check_value_data(1))
    with pytest.raises(BadCryptoMeta):
        repaired_crypto_meta(
            dataclasses.replace(kat_meta(), check_value=check), Sensitive(KAT_SECRET_TEXT)
        )


def test_repair_overwrites_what_it_derived(
    meta: CryptoMeta, secret: Sensitive[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    derived: list[bytearray] = []
    real_derive = crypto._derive

    def keep(secret_bytes: bytearray, salt: bytes, label: bytes) -> bytearray:
        derived.extend([secret_bytes, key := real_derive(secret_bytes, salt, label)])
        return key

    monkeypatch.setattr(crypto, "_derive", keep)
    repaired_crypto_meta(meta, secret)
    assert len(derived) == 4
    assert all(buffer == bytearray(32) for buffer in derived)


def test_there_is_nothing_to_unlock_when_unlock_at_start_is_off(secret: Sensitive[str]) -> None:
    with pytest.raises(WrongMode):
        unlock(CryptoMeta(chat_key_generation=0), secret)


def test_a_meta_without_keys_is_allowed_at_any_generation() -> None:
    assert not CryptoMeta(chat_key_generation=0).has_chat_key
    assert not CryptoMeta(chat_key_generation=3).has_chat_key


@pytest.mark.parametrize(
    "changes",
    [
        {"kdf_salt": None},
        {"check_value": None},
        {"locked_writes_public_key": None},
        {"kdf_salt": None, "check_value": None},
        {"check_value": None, "locked_writes_public_key": None},
        {"chat_key_generation": 0},
        {"chat_key_generation": -1},
        {"chat_key_generation": True},
        {"chat_key_generation": 2**63},
        {"kdf_salt": bytes(31)},
        {"kdf_salt": bytearray(32)},
        {"locked_writes_public_key": bytes(33)},
        {"check_value": b"\x01" + bytes(10)},
        {"check_value": b"\x02" + bytes(28 + len(CHECK_TEXT))},
    ],
)
def test_a_meta_that_set_up_would_not_write_is_refused(
    meta: CryptoMeta, changes: dict[str, object]
) -> None:
    with pytest.raises(BadCryptoMeta):
        dataclasses.replace(meta, **changes)


def test_a_meta_cannot_be_changed_in_place(meta: CryptoMeta) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        meta.chat_key_generation = 2  # type: ignore[misc]


# --- Round trips ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", TEXTS, ids=range(len(TEXTS)))
def test_format_1_round_trips(keys: ChatKeys, message_id: str, text: str) -> None:
    blob = keys.seal(hidden(text), MESSAGE, message_id)
    assert format_of(blob) is FieldFormat.CHAT_KEY
    assert len(blob) == 1 + 12 + len(text.encode()) + 16
    opened = keys.open(blob, MESSAGE, message_id)
    assert isinstance(opened, Sensitive)
    assert opened.reveal() == text


@pytest.mark.parametrize("text", TEXTS, ids=range(len(TEXTS)))
def test_format_2_round_trips_once_unlocked(meta: CryptoMeta, keys: ChatKeys, text: str) -> None:
    blob = LockedSealer(meta).seal(hidden(text), NOTE, 17)
    assert format_of(blob) is FieldFormat.LOCKED
    assert len(blob) == 1 + 32 + 12 + len(text.encode()) + 16
    assert keys.open(blob, NOTE, 17).reveal() == text


@pytest.mark.parametrize("text", TEXTS, ids=range(len(TEXTS)))
def test_format_0_round_trips(message_id: str, text: str) -> None:
    blob = PlainSealer().seal(hidden(text), MESSAGE, message_id)
    assert blob == b"\x00" + text.encode()
    assert PlainSealer().open(blob, MESSAGE, message_id).reveal() == text


def test_both_columns_round_trip(keys: ChatKeys, message_id: str) -> None:
    note = keys.seal(hidden("Talked about it at dinner."), NOTE, 1)
    assert keys.open(note, NOTE, 1).reveal() == "Talked about it at dinner."
    text = keys.seal(hidden("Hello"), MESSAGE, message_id)
    assert keys.open(text, MESSAGE, message_id).reveal() == "Hello"


def test_the_text_does_not_appear_in_an_encrypted_value(
    meta: CryptoMeta, keys: ChatKeys, message_id: str
) -> None:
    marker = "FAKE-MARKER-zq7-not-real-text-zq7"
    for blob in (
        keys.seal(hidden(marker), MESSAGE, message_id),
        LockedSealer(meta).seal(hidden(marker), MESSAGE, message_id),
    ):
        assert marker.encode() not in blob
        assert marker.encode("utf-16-le") not in blob


def test_nonces_are_random(keys: ChatKeys, message_id: str) -> None:
    blobs = [keys.seal(hidden("same text"), MESSAGE, message_id) for _ in range(20)]
    assert len({blob[1:13] for blob in blobs}) == 20
    assert len(set(blobs)) == 20


def test_every_locked_write_has_its_own_one_off_key_and_nonce(meta: CryptoMeta) -> None:
    sealer = LockedSealer(meta)
    blobs = [sealer.seal(hidden("same text"), NOTE, 3) for _ in range(20)]
    assert len({blob[1:33] for blob in blobs}) == 20
    assert len({blob[33:45] for blob in blobs}) == 20


def test_the_text_must_arrive_wrapped_in_sensitive(keys: ChatKeys, meta: CryptoMeta) -> None:
    for sealer in (keys, LockedSealer(meta), PlainSealer()):
        with pytest.raises(TypeError):
            sealer.seal("plain str", NOTE, 1)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            sealer.seal(Sensitive(b"bytes"), NOTE, 1)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="not valid Unicode"):
            sealer.seal(hidden("half a pair \ud800"), NOTE, 1)


# --- Tampering and moving ------------------------------------------------------------------


def changed_at(blob: bytes, position: int) -> bytes:
    value = bytearray(blob)
    value[position] ^= 0x01
    return bytes(value)


def test_changing_any_byte_of_format_1_fails(keys: ChatKeys, message_id: str) -> None:
    blob = keys.seal(hidden("Don't tell anyone"), MESSAGE, message_id)
    for position in range(len(blob)):
        with pytest.raises(CryptoError):
            keys.open(changed_at(blob, position), MESSAGE, message_id)


def test_changing_any_byte_of_format_2_fails(meta: CryptoMeta, keys: ChatKeys) -> None:
    blob = LockedSealer(meta).seal(hidden("Don't tell anyone"), NOTE, 9)
    for position in range(len(blob)):
        with pytest.raises(CryptoError):
            keys.open(changed_at(blob, position), NOTE, 9)


def test_a_changed_format_byte_is_refused(keys: ChatKeys, meta: CryptoMeta) -> None:
    one = keys.seal(hidden("text"), NOTE, 9)
    two = LockedSealer(meta).seal(hidden("text"), NOTE, 9)
    with pytest.raises(WrongMode):
        keys.open(b"\x00" + one[1:], NOTE, 9)
    with pytest.raises(DamagedValue):
        keys.open(b"\x02" + one[1:], NOTE, 9)
    with pytest.raises(DamagedValue):
        keys.open(b"\x01" + two[1:], NOTE, 9)


def test_a_cut_or_lengthened_value_fails(keys: ChatKeys, meta: CryptoMeta) -> None:
    for blob in (
        keys.seal(hidden("some words"), NOTE, 9),
        LockedSealer(meta).seal(hidden("some words"), NOTE, 9),
    ):
        for length in range(len(blob)):
            with pytest.raises(DamagedValue):
                keys.open(blob[:length], NOTE, 9)
        with pytest.raises(DamagedValue):
            keys.open(blob + b"\x00", NOTE, 9)


def test_a_value_moved_to_another_row_fails(keys: ChatKeys, meta: CryptoMeta) -> None:
    message, other_message = new_id(), new_id()
    blob = keys.seal(hidden("mine"), MESSAGE, message)
    with pytest.raises(DamagedValue):
        keys.open(blob, MESSAGE, other_message)
    note = keys.seal(hidden("mine"), NOTE, 12)
    for other_event in (1, 2, 13, 120, 21):
        with pytest.raises(DamagedValue):
            keys.open(note, NOTE, other_event)
    locked = LockedSealer(meta).seal(hidden("mine"), MESSAGE, message)
    with pytest.raises(DamagedValue):
        keys.open(locked, MESSAGE, other_message)


def test_a_value_moved_to_the_other_column_fails(keys: ChatKeys, meta: CryptoMeta) -> None:
    message = new_id()
    with pytest.raises(DamagedValue):
        keys.open(keys.seal(hidden("x"), MESSAGE, message), NOTE, 5)
    with pytest.raises(DamagedValue):
        keys.open(keys.seal(hidden("x"), NOTE, 5), MESSAGE, message)
    with pytest.raises(DamagedValue):
        keys.open(LockedSealer(meta).seal(hidden("x"), NOTE, 5), MESSAGE, message)


def test_the_associated_data_differs_by_column_alone() -> None:
    # The two columns take identifiers of different kinds, so this is checked directly.
    row = b"5"
    for form in FieldFormat:
        message = crypto._associated_data(form, b"message.text", row)
        note = crypto._associated_data(form, b"guardrail_event.note", row)
        assert message != note


def test_the_associated_data_binds_the_format(message_id: str) -> None:
    datas = {crypto._field_data(form, MESSAGE, message_id) for form in FieldFormat}
    assert len(datas) == 3


def test_a_value_under_another_secret_fails(keys: ChatKeys, message_id: str) -> None:
    other_secret = generate_unlock_secret()
    other_meta = new_crypto_meta(other_secret)
    other_keys = unlock(other_meta, other_secret)
    with pytest.raises(DamagedValue):
        keys.open(other_keys.seal(hidden("x"), MESSAGE, message_id), MESSAGE, message_id)
    with pytest.raises(DamagedValue):
        keys.open(LockedSealer(other_meta).seal(hidden("x"), NOTE, 1), NOTE, 1)


def test_a_low_order_one_off_key_is_refused(keys: ChatKeys) -> None:
    # An all-zero public key gives no shared secret; only a forged value would carry one.
    forged = b"\x02" + bytes(32) + bytes(12) + bytes(16)
    with pytest.raises(DamagedValue):
        keys.open(forged, NOTE, 1)


# --- Formats and modes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "blob",
    [
        b"",
        b"\x03" + bytes(60),
        b"\xff" + bytes(60),
        b"\x01" + bytes(27),
        b"\x02" + bytes(59),
    ],
)
def test_a_value_with_no_format_is_damaged(blob: bytes) -> None:
    with pytest.raises(DamagedValue):
        format_of(blob)
    with pytest.raises(DamagedValue):
        needs_reencryption(blob)


def test_the_shortest_value_of_each_format_is_accepted() -> None:
    assert format_of(b"\x00") is FieldFormat.PLAIN
    assert format_of(b"\x01" + bytes(28)) is FieldFormat.CHAT_KEY
    assert format_of(b"\x02" + bytes(60)) is FieldFormat.LOCKED


@pytest.mark.parametrize("blob", [bytearray(b"\x00a"), "\x00a", memoryview(b"\x00a"), None])
def test_a_stored_value_is_bytes(blob: object) -> None:
    with pytest.raises(TypeError):
        format_of(blob)  # type: ignore[arg-type]


def test_only_locked_writes_need_reencryption(meta: CryptoMeta, keys: ChatKeys) -> None:
    assert needs_reencryption(LockedSealer(meta).seal(hidden("x"), NOTE, 1))
    assert not needs_reencryption(keys.seal(hidden("x"), NOTE, 1))
    assert not needs_reencryption(PlainSealer().seal(hidden("x"), NOTE, 1))


def test_unlocked_keys_refuse_a_plain_value(keys: ChatKeys) -> None:
    with pytest.raises(WrongMode):
        keys.open(PlainSealer().seal(hidden("x"), NOTE, 1), NOTE, 1)


def test_plain_mode_refuses_an_encrypted_value(meta: CryptoMeta, keys: ChatKeys) -> None:
    for blob in (keys.seal(hidden("x"), NOTE, 1), LockedSealer(meta).seal(hidden("x"), NOTE, 1)):
        with pytest.raises(WrongMode):
            PlainSealer().open(blob, NOTE, 1)


def test_plain_mode_refuses_text_that_is_not_utf8() -> None:
    with pytest.raises(DamagedValue):
        PlainSealer().open(b"\x00\xff\xfe", NOTE, 1)


def test_the_locked_sealer_cannot_read() -> None:
    assert not hasattr(LockedSealer, "open")


def test_there_is_no_locked_sealer_when_unlock_at_start_is_off() -> None:
    with pytest.raises(WrongMode):
        LockedSealer(CryptoMeta(chat_key_generation=0))


@pytest.mark.parametrize("public_key", [bytes(32), b"\x01" + bytes(31)])
def test_a_public_key_that_cannot_be_written_to_is_refused(
    meta: CryptoMeta, public_key: bytes
) -> None:
    # Low-order points (here 0 and 1) give no shared secret; an honest key is never one.
    with pytest.raises(BadCryptoMeta):
        LockedSealer(dataclasses.replace(meta, locked_writes_public_key=public_key))
    with pytest.raises(BadCryptoMeta):
        crypto._seal_locked(public_key, b"text", b"")


def test_anyone_with_the_public_key_can_write_format_2(meta: CryptoMeta, keys: ChatKeys) -> None:
    # The limit stated in the module docstring: format 2 proves the place, not the writer.
    # The public key is in the database and is not a secret.
    assert meta.locked_writes_public_key is not None
    stranger = CryptoMeta(
        kdf_salt=bytes(32),  # the stranger knows neither the salt nor the check value
        chat_key_generation=1,
        check_value=b"\x01" + bytes(28 + len(CHECK_TEXT)),
        locked_writes_public_key=meta.locked_writes_public_key,
    )
    forged = LockedSealer(stranger).seal(hidden("not written by the app"), NOTE, 8)
    assert keys.open(forged, NOTE, 8).reveal() == "not written by the app"


def test_a_stored_value_is_never_none(keys: ChatKeys) -> None:
    # A NULL column is not a stored value: callers skip it.
    with pytest.raises(TypeError):
        keys.open(None, NOTE, 1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        needs_reencryption(None)  # type: ignore[arg-type]


# --- Places --------------------------------------------------------------------------------


BAD_PLACES = [
    (MESSAGE, "0123456789ABCDEF0123456789ABCDEF"),  # upper case
    (MESSAGE, "0123456789abcdef0123456789abcde"),  # 31 characters
    (MESSAGE, "0123456789abcdef0123456789abcdef\n"),
    (MESSAGE, 5),
    (NOTE, 0),
    (NOTE, -1),
    (NOTE, True),
    (NOTE, "5"),
    (NOTE, 5.0),
    (NOTE, 2**63),
    (NOTE, KAT_MESSAGE),
]


@pytest.mark.parametrize(("column", "row_id"), BAD_PLACES)
def test_a_row_identifier_of_the_wrong_kind_is_refused(
    keys: ChatKeys, meta: CryptoMeta, column: Column, row_id: object
) -> None:
    good = keys.seal(hidden("x"), NOTE, 1)
    for sealer in (keys, LockedSealer(meta), PlainSealer()):
        with pytest.raises(ValueError):
            sealer.seal(hidden("x"), column, row_id)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        keys.open(good, column, row_id)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        PlainSealer().open(b"\x00x", column, row_id)  # type: ignore[arg-type]


def test_the_largest_event_identifier_is_accepted(keys: ChatKeys) -> None:
    largest = 2**63 - 1
    assert keys.open(keys.seal(hidden("x"), NOTE, largest), NOTE, largest).reveal() == "x"


def test_the_column_must_be_a_column(keys: ChatKeys) -> None:
    with pytest.raises(TypeError):
        keys.seal(hidden("x"), "guardrail_event.note", 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Column("account.display_name")


def test_only_the_two_columns_of_5_5_are_encrypted() -> None:
    assert {column.value for column in Column} == {"message.text", "guardrail_event.note"}


# --- Re-encryption of text written while locked --------------------------------------------


def test_a_locked_write_is_reencrypted_as_format_1(meta: CryptoMeta, keys: ChatKeys) -> None:
    message = new_id()
    locked = LockedSealer(meta).seal(hidden("I feel awful today"), MESSAGE, message)
    again = keys.reencrypt(locked, MESSAGE, message)
    assert format_of(again) is FieldFormat.CHAT_KEY
    assert not needs_reencryption(again)
    assert keys.open(again, MESSAGE, message).reveal() == "I feel awful today"
    assert locked[1:33] not in again  # nothing of the old value is carried over
    with pytest.raises(DamagedValue):  # and the new value is bound to its place too
        keys.open(again, MESSAGE, new_id())


def test_reencryption_checks_the_place(meta: CryptoMeta, keys: ChatKeys) -> None:
    locked = LockedSealer(meta).seal(hidden("x"), NOTE, 4)
    with pytest.raises(DamagedValue):
        keys.reencrypt(locked, NOTE, 5)


def test_only_a_locked_write_is_reencrypted(keys: ChatKeys) -> None:
    with pytest.raises(WrongMode):
        keys.reencrypt(keys.seal(hidden("x"), NOTE, 4), NOTE, 4)
    with pytest.raises(WrongMode):
        keys.reencrypt(PlainSealer().seal(hidden("x"), NOTE, 4), NOTE, 4)


def test_the_locked_writes_key_changes_with_the_secret(meta: CryptoMeta) -> None:
    other_secret = generate_unlock_secret()
    other_keys = unlock(new_crypto_meta(other_secret), other_secret)
    with pytest.raises(DamagedValue):
        other_keys.reencrypt(LockedSealer(meta).seal(hidden("x"), NOTE, 4), NOTE, 4)


# --- Keys in memory ------------------------------------------------------------------------


def address_of(buffer: bytearray) -> int:
    """Where a bytearray's bytes lie in memory."""
    view = (ctypes.c_char * len(buffer)).from_buffer(buffer)
    address = ctypes.addressof(view)
    del view  # let go of the buffer again
    return address


def test_discard_overwrites_the_keys_where_they_lie(keys: ChatKeys) -> None:
    chat_key, locked_key = keys._chat_key, keys._locked_writes_key
    assert any(chat_key) and any(locked_key)
    places = [address_of(chat_key), address_of(locked_key)]
    keys.discard()
    assert keys._chat_key is chat_key and keys._locked_writes_key is locked_key
    assert chat_key == bytearray(32) and locked_key == bytearray(32)
    for place in places:
        assert ctypes.string_at(place, 32) == bytes(32)


def test_discarded_keys_cannot_be_used(meta: CryptoMeta, keys: ChatKeys) -> None:
    sealed = keys.seal(hidden("x"), NOTE, 1)
    locked = LockedSealer(meta).seal(hidden("x"), NOTE, 1)
    keys.discard()
    assert keys.discarded
    with pytest.raises(KeysDiscarded):
        keys.seal(hidden("x"), NOTE, 1)
    with pytest.raises(KeysDiscarded):
        keys.open(sealed, NOTE, 1)
    with pytest.raises(KeysDiscarded):
        keys.open(locked, NOTE, 1)
    with pytest.raises(KeysDiscarded):
        keys.reencrypt(locked, NOTE, 1)
    keys.discard()  # a second time does no harm


@pytest.mark.parametrize(
    ("operation", "held_up_in"),
    [
        ("seal", "_seal_with_key"),
        ("open format 1", "_open_with_key"),
        ("open format 2", "_open_locked"),
        ("reencrypt", "_open_locked"),
        ("reencrypt", "_seal_with_key"),
    ],
)
def test_discard_waits_for_an_operation_in_progress(
    meta: CryptoMeta,
    keys: ChatKeys,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    held_up_in: str,
) -> None:
    sealed = keys.seal(hidden("x"), NOTE, 1)
    locked = LockedSealer(meta).seal(hidden("x"), NOTE, 1)
    run = {
        "seal": lambda: keys.seal(hidden("x"), NOTE, 1),
        "open format 1": lambda: keys.open(sealed, NOTE, 1),
        "open format 2": lambda: keys.open(locked, NOTE, 1),
        "reencrypt": lambda: keys.reencrypt(locked, NOTE, 1),
    }[operation]
    inside, go_on = threading.Event(), threading.Event()
    real = getattr(crypto, held_up_in)

    def held_up(*args: object) -> object:
        inside.set()
        assert go_on.wait(timeout=5)
        return real(*args)

    monkeypatch.setattr(crypto, held_up_in, held_up)
    outcome: list[object] = []
    working = threading.Thread(target=lambda: outcome.append(run()))
    discarding = threading.Thread(target=keys.discard)
    working.start()
    try:
        assert inside.wait(timeout=5)  # the operation is under way, using the keys
        discarding.start()
        discarding.join(timeout=0.2)
        assert discarding.is_alive(), "discard did not wait for the operation"
        assert not keys.discarded
        assert any(keys._chat_key) and any(keys._locked_writes_key)
    finally:
        go_on.set()
        working.join(timeout=5)
        if discarding.ident is not None:
            discarding.join(timeout=5)
    assert len(outcome) == 1  # the operation finished with whole keys
    assert keys.discarded


def test_a_wiped_key_is_never_used() -> None:
    with pytest.raises(KeysDiscarded):
        crypto._seal_with_key(bytearray(32), b"text", b"")
    with pytest.raises(KeysDiscarded):
        crypto._open_with_key(bytearray(32), b"\x01" + bytes(28), b"")
    with pytest.raises(KeysDiscarded):
        crypto._open_locked(bytearray(32), b"\x02" + bytes(60), b"")


def test_keys_dropped_without_discard_are_overwritten(
    meta: CryptoMeta, secret: Sensitive[str]
) -> None:
    keys = unlock(meta, secret)
    chat_key, locked_key = keys._chat_key, keys._locked_writes_key
    del keys
    gc.collect()
    assert chat_key == bytearray(32) and locked_key == bytearray(32)


def test_a_failed_unlock_overwrites_what_it_derived(
    meta: CryptoMeta, monkeypatch: pytest.MonkeyPatch
) -> None:
    derived: list[bytearray] = []
    real_derive = crypto._derive

    def keep(secret: bytearray, salt: bytes, label: bytes) -> bytearray:
        derived.append(secret)
        key = real_derive(secret, salt, label)
        derived.append(key)
        return key

    monkeypatch.setattr(crypto, "_derive", keep)
    with pytest.raises(WrongSecret):
        unlock(meta, generate_unlock_secret())
    assert len(derived) == 4  # the secret twice, and the two keys
    assert all(buffer == bytearray(32) for buffer in derived)


def test_the_secret_is_overwritten_after_a_good_unlock_and_at_set_up(
    secret: Sensitive[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed: list[bytearray] = []
    real_parse = crypto.parse_unlock_secret

    def keep(text: Sensitive[str]) -> Sensitive[bytearray]:
        result = real_parse(text)
        parsed.append(result.reveal())
        return result

    monkeypatch.setattr(crypto, "parse_unlock_secret", keep)
    meta = new_crypto_meta(secret)
    keys = unlock(meta, secret)
    assert len(parsed) == 2
    assert all(buffer == bytearray(32) for buffer in parsed)
    assert any(keys._chat_key)  # the keys themselves are kept until discarded


def test_the_keys_cannot_be_copied_or_pickled(keys: ChatKeys) -> None:
    for attempt in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            attempt(keys)
    with pytest.raises(TypeError):
        vars(keys)


def test_nothing_secret_is_shown_when_printed(
    meta: CryptoMeta, keys: ChatKeys, secret: Sensitive[str]
) -> None:
    shown = " ".join(
        [repr(keys), str(keys), f"{keys}", repr(secret), str(secret), f"{secret}"]
        + [repr(LockedSealer(meta)), repr(PlainSealer()), repr(parse_unlock_secret(secret))]
    )
    assert "ChatKeys generation=1 unlocked" in shown
    assert secret.reveal() not in shown
    for key in (keys._chat_key, keys._locked_writes_key):
        assert key.hex() not in shown
        assert repr(bytes(key)) not in shown
        assert str(list(key)) not in shown


def other_last_character(text: str) -> str:
    """The text with its last character replaced by a different one (a typing mistake)."""
    return text[:-1] + ("A" if text[-1] != "A" else "B")


def test_errors_carry_no_secret_text_or_identifier(
    meta: CryptoMeta, keys: ChatKeys, secret: Sensitive[str]
) -> None:
    message = new_id()
    marker = "FAKE-MARKER-zq7"
    blob = keys.seal(hidden(marker), MESSAGE, message)
    mistyped = other_last_character(secret.reveal())
    note_data = crypto._field_data(FieldFormat.CHAT_KEY, NOTE, 3)
    not_utf8 = crypto._seal_with_key(keys._chat_key, marker.encode() + b"\xff", note_data)
    surrogate = hidden(marker + "\ud800")
    attempts = [
        lambda: unlock(meta, generate_unlock_secret()),
        lambda: unlock(meta, Sensitive(mistyped)),
        lambda: unlock(dataclasses.replace(meta, chat_key_generation=2), secret),
        lambda: parse_unlock_secret(Sensitive(mistyped)),
        lambda: parse_unlock_secret(Sensitive(secret.reveal()[:30])),
        lambda: parse_unlock_secret(Sensitive(secret.reveal() + "!")),
        lambda: keys.open(blob, MESSAGE, new_id()),
        lambda: keys.open(changed_at(blob, 20), MESSAGE, message),
        lambda: keys.open(b"\x02" + bytes(60), NOTE, 1),
        lambda: keys.open(not_utf8, NOTE, 3),
        lambda: keys.open(blob, MESSAGE, message.upper()),
        lambda: keys.seal(surrogate, NOTE, 1),
        lambda: LockedSealer(meta).seal(surrogate, NOTE, 1),
        lambda: PlainSealer().seal(surrogate, NOTE, 1),
        lambda: PlainSealer().open(blob, MESSAGE, message),
        lambda: PlainSealer().open(b"\x00" + marker.encode() + b"\xff", NOTE, 1),
        lambda: format_of(b"\x07" + marker.encode()),
        lambda: LockedSealer(dataclasses.replace(meta, locked_writes_public_key=bytes(32))),
    ]
    for attempt in attempts:
        with pytest.raises((CryptoError, ValueError)) as caught:
            attempt()
        exc = caught.value
        # Nothing chained: a Unicode error, for one, would hold the whole text.
        assert exc.__context__ is None, type(exc.__context__)
        assert exc.__cause__ is None
        text = str(exc) + repr(exc)
        assert secret.reveal()[:9] not in text
        assert mistyped[:9] not in text
        assert marker not in text
        assert message not in text and message.upper() not in text


def test_text_that_is_not_utf8_after_decryption_is_damaged(keys: ChatKeys) -> None:
    data = crypto._field_data(FieldFormat.CHAT_KEY, NOTE, 3)
    not_utf8 = crypto._seal_with_key(keys._chat_key, b"abc\xff", data)
    with pytest.raises(DamagedValue):
        keys.open(not_utf8, NOTE, 3)


def test_a_refused_secret_leaves_no_copy_in_the_traceback() -> None:
    # A wrong last character changes only checksum bits: the 32 bytes decode to the real
    # secret. None of this module's frames that the exception keeps may hold them.
    compact = KAT_SECRET_TEXT.replace("-", "")
    with pytest.raises(InvalidSecret) as caught:
        parse_unlock_secret(Sensitive(other_last_character(KAT_SECRET_TEXT)))
    traceback = caught.value.__traceback__
    frames = 0
    while traceback is not None:
        frame = traceback.tb_frame
        if frame.f_globals.get("__name__") == crypto.__name__:
            frames += 1
            for value in frame.f_locals.values():
                if isinstance(value, bytes | bytearray):
                    assert KAT_SECRET not in value
                if isinstance(value, str):
                    assert compact[:40] not in value  # the caller's own text has hyphens
        traceback = traceback.tb_next
    assert frames >= 1
