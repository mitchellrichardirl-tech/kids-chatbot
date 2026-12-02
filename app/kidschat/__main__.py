"""Development entry point: `python -m kidschat` (or `make run`).

Reads the configuration file, opens the database and brings it to the current layout
(kidschat.startup), then runs both listeners in one process with one event loop, as the
installed system does (ARCHITECTURE.md 4.3, C2): the family side on ``app.family_port``
and the parent side on ``app.parent_port`` of the configuration. In the installed system
the app is reached only through the front door.

Environment variables (where things are, not settings; the settings are in the file):

* KIDSCHAT_CONFIG — the configuration file. Default: ``config.yaml`` in the current folder.
* KIDSCHAT_GUARDRAILS — the guardrail policy files (6.9). Default: ``guardrails`` in the
  current folder.
* KIDSCHAT_DATA — the data folder, which holds the database. Default: ``data`` in the
  current folder.
* KIDSCHAT_HOST — the address to listen on. Default: 127.0.0.1.
* KIDSCHAT_ENV — "production" puts the technical log in production mode, in which it
  replaces what it refuses instead of raising (kidschat.logs). "development" (which
  `make run` sets) accepts requests from pages served directly by the app's own two
  ports as well as from the entrances (kidschat.pages.forgery, choice 3), and says so in
  the log. Anything else, or nothing: neither.

Uvicorn's own logging is taken over here, because it does not go through kidschat.logs
and so does not keep the rule that technical logs hold no message text (ARCHITECTURE.md
7.8). Left alone, its access log writes the path and query string of every request, and
its error log writes the message and traceback of any error a request ends in; either can
hold what a child typed. See `take_over_library_logging`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import threading
from collections.abc import Iterator

import uvicorn
from fastapi import FastAPI

from kidschat import logs
from kidschat.accounts.hashing import CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.archive.db import Database
from kidschat.chat.running import running_chat
from kidschat.config import Config, ConfigError, load_config
from kidschat.guardrails.policy import Policy
from kidschat.logs import Ident, is_token, log
from kidschat.pages.forgery import allowed_origins
from kidschat.startup import open_archive
from kidschat.web import Side, create_app

DEFAULT_CONFIG_FILE = "config.yaml"
DEFAULT_DATA_FOLDER = "data"
HOST = os.environ.get("KIDSCHAT_HOST", "127.0.0.1")

STOP_GRACE_SECONDS = 5
"""How long a listener told to stop waits for its requests: well inside the 10 seconds
that ``docker stop`` allows before it kills the process."""

# Uvicorn's loggers: the first is the parent of the rest.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")


class LibraryFaults(logging.Handler):
    """Record in our log that a library reported a warning or an error, without its words.

    Uvicorn, like most libraries, reports through Python's `logging`. What it reports is
    free text and may come with an exception, so none of it is written out. What is kept is
    what our log can take: which logger spoke, from which module and line, and the class and
    place of the exception if there was one. That is enough to see that a port was already
    in use or that a request failed, and to look up the line. Anything below a warning
    (start-up lines, and the addresses of WebSocket requests) is dropped.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        place = {
            "source": _name_for_log(record.name),
            "module": _name_for_log(record.module),
            "line": record.lineno,
        }
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None:
            log.exception("library_fault", exc, **place)
        elif record.levelno >= logging.ERROR:
            log.error("library_fault", **place)
        else:
            log.warning("library_warning", **place)


def _name_for_log(name: str) -> Ident:
    """A logger or module name as an Ident; "unnamed" for one that is not a short token."""
    return Ident(name if is_token(name) else "unnamed")


def take_over_library_logging() -> None:
    """Send everything libraries log through `LibraryFaults`, and nowhere else.

    The handler goes on the root logger, so that it also receives what other libraries
    report (asyncio, for one, reports a background task that failed, with its message).
    Uvicorn's loggers are stripped of their own handlers and made to pass records up to it.
    The servers are started with `log_config=None` (see `SideServer`) so that Uvicorn does
    not put its handlers back.
    """
    logging.getLogger().handlers = [LibraryFaults()]
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True


class SideServer(uvicorn.Server):
    """Uvicorn serving one side of the app, with its access log and log set-up turned off."""

    def __init__(self, app: FastAPI, side: Side, port: int, host: str = HOST) -> None:
        # log_config=None: Uvicorn installs no log handlers of its own, which would write
        # the message and traceback of an unhandled error to the terminal.
        # access_log=False: the access log would write each request's path and query string.
        # timeout_graceful_shutdown: told to stop, a listener waits this long for the
        # requests it has, then drops them (one left half-sent would otherwise hold it).
        super().__init__(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=STOP_GRACE_SECONDS,
            )
        )
        self.side = side

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Nothing: the signals are taken once for both listeners, in ``serve``.

        Left to Uvicorn, each listener would take them for itself and send them on to the
        process when it stops, which ends the process before the rest of ``serve`` has run.
        """
        yield

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Begin listening, then say so in our log in place of Uvicorn's start-up lines."""
        await super().startup(sockets=sockets)
        for server in self.servers:
            for listener in server.sockets:
                log.event("server_started", side=self.side, port=listener.getsockname()[1])


async def serve(config: Config, db: Database) -> None:
    """Run the two listeners until they stop: each side's app on that side's port.

    The two sides share one account service, so that the sign-in limits that count
    across all accounts (7.4) count across both sides. The chat (the message flow and the
    keeper of the models, kidschat.chat.running) runs for as long as the listeners do.

    Told to stop (Ctrl-C, or the SIGTERM that ``docker stop`` sends), the listeners finish
    the requests they have, for at most ``STOP_GRACE_SECONDS``, and stop; then answers
    still being written are marked failed (4.8), and the process ends in order, with
    status 0. (Told to stop before this function has begun, in the first second or so,
    the process simply ends: there is nothing yet to put in order.)
    """
    ports = ((Side.FAMILY, config.app.family_port), (Side.PARENT, config.app.parent_port))
    development = _development()
    with _stop_when_told() as stopper:
        hasher = CredentialHasher()
        try:
            accounts = AccountService(db, hasher)
            async with running_chat(config, db) as chat:
                servers = [
                    SideServer(
                        create_app(
                            side,
                            db,
                            accounts,
                            _origins(config, side, development),
                            chat.flow if side is Side.FAMILY else None,
                            development,
                            chat.lock,
                            chat.policy_error,
                            categories=_category_names(chat.policy),
                        ),
                        side,
                        port,
                    )
                    for side, port in ports
                ]
                stopper.stops(servers)
                await asyncio.gather(*(server.serve() for server in servers))
        finally:
            hasher.close()


class _Stopper:
    """Tells the listeners to stop: called when the process is told to (see ``serve``)."""

    def __init__(self) -> None:
        self._told = False
        self._servers: list[SideServer] = []

    def stops(self, servers: list[SideServer]) -> None:
        """These are the listeners. If the process was told to stop before there were
        any, they stop as soon as they have started."""
        self._servers = servers
        if self._told:
            self()

    def __call__(self) -> None:
        self._told = True
        for server in self._servers:
            server.should_exit = True


@contextlib.contextmanager
def _stop_when_told() -> Iterator[_Stopper]:
    """While inside, SIGINT and SIGTERM go to the stopper, however often they come."""
    stopper = _Stopper()
    if threading.current_thread() is not threading.main_thread():
        yield stopper  # signals reach the main thread only; some tests run ``serve`` in another
        return
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    for number in signals:
        loop.add_signal_handler(number, stopper)
    try:
        yield stopper
    finally:
        for number in signals:
            loop.remove_signal_handler(number)


def _development() -> bool:
    """Whether the app was started for development (``make run``): see the top."""
    return os.environ.get("KIDSCHAT_ENV") == "development"


def _category_names(policy: Policy | None) -> dict[str, str]:
    """The names of the topic categories (6.3), by identifier, for the parent's
    conversation view (M1-16a); none when the policy files are faulty (6.9)."""
    if policy is None:
        return {}
    return {category.id: category.name for category in policy.categories.values()}


def _origins(config: Config, side: Side, development: bool) -> frozenset[str]:
    """The addresses a side's pages are served at; in development, the app's own too."""
    if development:
        log.warning("development_origins_allowed", side=side)
    return allowed_origins(config, side, development=development)


def main() -> None:
    logs.set_production(os.environ.get("KIDSCHAT_ENV") == "production")
    take_over_library_logging()
    try:
        config = load_config(os.environ.get("KIDSCHAT_CONFIG", DEFAULT_CONFIG_FILE))
    except ConfigError as error:
        # The message is written for a parent reading a terminal (config.py). It goes to
        # the terminal, not to the log, and the app stops with exit status 1.
        raise SystemExit(str(error)) from None
    with open_archive(os.environ.get("KIDSCHAT_DATA", DEFAULT_DATA_FOLDER)) as db:
        asyncio.run(serve(config, db))


if __name__ == "__main__":
    main()
