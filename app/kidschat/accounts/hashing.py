"""Argon2id hashing of PINs and passwords, done outside the request-handling loop.

ARCHITECTURE.md 7.4 ("Storage"): Argon2id with at least 64 MiB of memory, 3 iterations,
parallelism 1 and a random salt per account. Hashing runs outside the request-handling
loop, so that a sign-in does not hold up other requests. 5.1: never keep a database
transaction open across a hash; the callers hash first and write afterwards.

Each hash or check runs in a small thread pool of its own (``MAX_WORKERS`` = 2 threads,
since each one takes 64 MiB while it works). The Argon2 library releases Python's global
lock while it computes, so the event loop carries on meanwhile.

The stored form is the standard encoded Argon2 string ("$argon2id$v=19$m=65536,t=3,
p=1$salt$hash"), which holds its own salt and parameters (5.3, account.credential_hash).
A hash made with other parameters still verifies; ``needs_rehash()`` says when it should
be replaced, which the sign-in does after a successful check.

A PIN or password is normalised to Unicode NFC (credentials.normalise) and encoded as
UTF-8 before it is hashed or checked. A string that is not valid Unicode (a lone
surrogate, which no browser sends) is encoded as it stands rather than refused, so that
a check never fails with an error.

For tests: hashing with the production parameters takes a noticeable fraction of a
second. Tests may build a hasher with ``CHEAP_PARAMETERS_FOR_TESTS_ONLY``, which the app
never uses; tests/unit/test_accounts_hashing.py proves that the app's default is the
production parameters.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from kidschat.accounts.credentials import normalise
from kidschat.logs import Sensitive

MAX_WORKERS = 2


@dataclass(frozen=True)
class HashParameters:
    """The Argon2id settings: memory in KiB, iterations, lanes, and lengths in bytes."""

    memory_kib: int
    iterations: int
    parallelism: int
    hash_bytes: int
    salt_bytes: int


# 7.4: 64 MiB, 3 iterations, parallelism 1; a 16-byte random salt and a 32-byte hash.
PRODUCTION_PARAMETERS = HashParameters(
    memory_kib=65_536, iterations=3, parallelism=1, hash_bytes=32, salt_bytes=16
)

# The smallest Argon2 allows. Never used by the app; only tests pass it explicitly.
CHEAP_PARAMETERS_FOR_TESTS_ONLY = HashParameters(
    memory_kib=8, iterations=1, parallelism=1, hash_bytes=32, salt_bytes=16
)


class UnreadableHash(Exception):
    """A stored hash is not a valid Argon2 string. The message never contains the hash."""


class CredentialHasher:
    """Hashes and checks PINs and passwords in its own small thread pool.

    Make one at start and share it; call ``close()`` at the end.
    """

    def __init__(
        self,
        parameters: HashParameters = PRODUCTION_PARAMETERS,
        *,
        max_workers: int = MAX_WORKERS,
    ) -> None:
        self._parameters = parameters
        self._hasher = PasswordHasher(
            time_cost=parameters.iterations,
            memory_cost=parameters.memory_kib,
            parallelism=parameters.parallelism,
            hash_len=parameters.hash_bytes,
            salt_len=parameters.salt_bytes,
            type=Type.ID,
        )
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="argon2")

    @property
    def parameters(self) -> HashParameters:
        return self._parameters

    def close(self) -> None:
        """Stop the thread pool, after any hash in progress. Safe to call twice."""
        self._pool.shutdown(wait=True)

    async def hash(self, secret: Sensitive[str]) -> str:
        """Return the encoded Argon2id hash of a PIN or password, with a new random salt."""
        encoded = _encode(secret)
        return await self._run(self._hasher.hash, encoded)

    async def verify(self, stored_hash: str, secret: Sensitive[str]) -> bool:
        """Say whether a PIN or password matches a stored hash.

        Raises ``UnreadableHash`` if the stored hash is not a valid Argon2 string.
        """
        encoded = _encode(secret)
        return await self._run(self._verify_now, stored_hash, encoded)

    def needs_rehash(self, stored_hash: str) -> bool:
        """Say whether a stored hash was made with other parameters, or another Argon2 type."""
        try:
            return self._hasher.check_needs_rehash(stored_hash)
        except (InvalidHashError, ValueError) as exc:
            raise UnreadableHash("the stored hash is not a valid Argon2 string") from exc

    def _verify_now(self, stored_hash: str, encoded: bytes) -> bool:
        """Check in the calling thread. Runs in the pool."""
        try:
            return self._hasher.verify(stored_hash, encoded)
        except VerifyMismatchError:
            return False
        except (InvalidHashError, VerificationError, ValueError):
            # VerificationError other than a mismatch means the hash itself is damaged.
            raise UnreadableHash("the stored hash is not a valid Argon2 string") from None

    async def _run[R](self, function: Callable[..., R], *args: object) -> R:
        """Run a blocking call in the pool and wait for it without blocking the event loop."""
        return await asyncio.get_running_loop().run_in_executor(self._pool, function, *args)


def _encode(secret: Sensitive[str]) -> bytes:
    """The bytes that are hashed: the NFC form, as UTF-8 (see the top of this module)."""
    return normalise(secret.reveal()).encode("utf-8", "surrogatepass")
