"""Level A: Argon2id hashing of PINs and passwords off the event loop (ARCHITECTURE.md 7.4)."""

import asyncio
import threading
from collections.abc import AsyncIterator

import pytest
from argon2 import Type, extract_parameters

from kidschat.accounts import hashing
from kidschat.accounts.hashing import (
    CHEAP_PARAMETERS_FOR_TESTS_ONLY,
    MAX_WORKERS,
    PRODUCTION_PARAMETERS,
    CredentialHasher,
    UnreadableHash,
)
from kidschat.logs import Sensitive

pytestmark = pytest.mark.unit


@pytest.fixture
async def cheap() -> AsyncIterator[CredentialHasher]:
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    yield hasher
    hasher.close()


@pytest.fixture
async def production() -> AsyncIterator[CredentialHasher]:
    hasher = CredentialHasher()
    yield hasher
    hasher.close()


def test_the_production_parameters_are_those_of_the_spec() -> None:
    assert PRODUCTION_PARAMETERS.memory_kib == 64 * 1024  # 64 MiB
    assert PRODUCTION_PARAMETERS.iterations == 3
    assert PRODUCTION_PARAMETERS.parallelism == 1
    assert PRODUCTION_PARAMETERS.salt_bytes == 16
    assert PRODUCTION_PARAMETERS.hash_bytes == 32


def test_a_hasher_uses_the_production_parameters_unless_told_otherwise() -> None:
    hasher = CredentialHasher()
    try:
        assert hasher.parameters == PRODUCTION_PARAMETERS
    finally:
        hasher.close()


async def test_a_stored_hash_is_argon2id_with_the_production_parameters(
    production: CredentialHasher,
) -> None:
    stored = await production.hash(Sensitive("zq7#mvbx-test"))
    assert stored.startswith("$argon2id$v=19$m=65536,t=3,p=1$")
    parameters = extract_parameters(stored)
    assert parameters.type is Type.ID
    assert parameters.memory_cost == 65536
    assert parameters.time_cost == 3
    assert parameters.parallelism == 1
    assert parameters.salt_len == 16
    assert parameters.hash_len == 32
    assert await production.verify(stored, Sensitive("zq7#mvbx-test"))
    assert not await production.verify(stored, Sensitive("zq7#mvbx-tesT"))


async def test_each_hash_has_its_own_random_salt(cheap: CredentialHasher) -> None:
    first = await cheap.hash(Sensitive("4739"))
    second = await cheap.hash(Sensitive("4739"))
    assert first != second
    assert first.split("$")[4] != second.split("$")[4]  # the salts differ


async def test_the_hash_does_not_contain_the_secret(cheap: CredentialHasher) -> None:
    stored = await cheap.hash(Sensitive("zq7mvbx-marker"))
    assert "zq7mvbx" not in stored


async def test_both_ways_of_typing_an_accent_match_the_same_hash(cheap: CredentialHasher) -> None:
    stored = await cheap.hash(Sensitive("Siobh\u00e1n-2014!"))
    assert await cheap.verify(stored, Sensitive("Siobha\u0301n-2014!"))


async def test_a_secret_that_is_not_valid_unicode_is_hashed_not_an_error(
    cheap: CredentialHasher,
) -> None:
    stored = await cheap.hash(Sensitive("abc\ud800defgh"))
    assert await cheap.verify(stored, Sensitive("abc\ud800defgh"))
    assert not await cheap.verify(stored, Sensitive("abcdefgh"))


async def test_a_damaged_hash_is_reported_without_its_content(cheap: CredentialHasher) -> None:
    with pytest.raises(UnreadableHash) as caught:
        await cheap.verify("$argon2id$not-a-real-hash-zq7", Sensitive("4739"))
    assert "zq7" not in str(caught.value)
    assert caught.value.__cause__ is None  # the library's message, with the hash, is dropped
    with pytest.raises(UnreadableHash):
        cheap.needs_rehash("not a hash at all")


async def test_a_hash_with_other_parameters_verifies_and_needs_rehashing(
    cheap: CredentialHasher, production: CredentialHasher
) -> None:
    old = await cheap.hash(Sensitive("4739"))
    assert await production.verify(old, Sensitive("4739"))
    assert production.needs_rehash(old)
    new = await production.hash(Sensitive("4739"))
    assert not production.needs_rehash(new)


async def test_an_argon2i_hash_needs_rehashing(production: CredentialHasher) -> None:
    from argon2 import PasswordHasher

    other_type = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1, type=Type.I)
    assert production.needs_rehash(other_type.hash("4739"))


async def test_hashing_does_not_block_the_event_loop(production: CredentialHasher) -> None:
    """7.4: hashing runs outside the request-handling loop. Another coroutine runs meanwhile."""
    ticks = 0
    done = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(0.001)

    running = asyncio.create_task(ticker())
    try:
        await production.hash(Sensitive("zq7#mvbx-test"))
        ticks_during_hash = ticks
    finally:
        done.set()
        await running
    # A production hash takes tens of milliseconds at least; the ticker ran throughout.
    assert ticks_during_hash >= 5


class WrappedHasher:
    """Stands in for the Argon2 library's hasher, calling a given function for each hash."""

    def __init__(self, real: object, on_hash: object) -> None:
        self.real = real
        self.on_hash = on_hash

    def hash(self, secret: bytes) -> str:
        self.on_hash()
        return self.real.hash(secret)


async def test_hashing_runs_in_the_hashers_own_threads(
    cheap: CredentialHasher, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[str] = []
    monkeypatch.setattr(
        cheap,
        "_hasher",
        WrappedHasher(cheap._hasher, lambda: threads.append(threading.current_thread().name)),
    )
    await cheap.hash(Sensitive("4739"))
    assert threads[0].startswith("argon2")
    assert threads[0] != threading.main_thread().name


async def test_at_most_two_hashes_run_at_once(
    cheap: CredentialHasher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each production hash takes 64 MiB, so the pool has two threads (MAX_WORKERS)."""
    assert MAX_WORKERS == 2
    running = 0
    most = 0
    lock = threading.Lock()
    release = threading.Event()

    def slowly() -> None:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        release.wait(0.05)
        with lock:
            running -= 1

    monkeypatch.setattr(cheap, "_hasher", WrappedHasher(cheap._hasher, slowly))
    await asyncio.gather(*(cheap.hash(Sensitive(f"47{n}9")) for n in range(6)))
    assert most == 2


def test_the_cheap_parameters_are_never_the_default() -> None:
    assert hashing.CredentialHasher.__init__.__defaults__ == (PRODUCTION_PARAMETERS,)
    assert CHEAP_PARAMETERS_FOR_TESTS_ONLY.memory_kib < PRODUCTION_PARAMETERS.memory_kib
