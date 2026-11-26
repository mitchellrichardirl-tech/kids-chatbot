"""Level A: the entry point, and what it does about other libraries' logging (7.8).

Uvicorn logs through Python's `logging`, not through kidschat.logs. These tests show that
once the entry point has taken that logging over, nothing a child typed can be written by
it: not the message of an unhandled error, and not a request's address.
The "secrets" below are made-up markers.
"""

import asyncio
import json
import logging
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from kidschat import __main__ as entry_point
from kidschat import logs
from kidschat.__main__ import UVICORN_LOGGERS, LibraryFaults, SideServer, take_over_library_logging
from kidschat.accounts.service import AccountService
from kidschat.archive.db import Database, DatabaseClosed
from kidschat.archive.migrations import current_version, list_migrations
from kidschat.chat.flow import ChatFlow
from kidschat.config import Config, parse_config
from kidschat.logs import capture
from kidschat.startup import DATABASE_FILE, open_archive
from kidschat.web import Side, create_app

pytestmark = pytest.mark.unit

TAGGED_TEXT = "TAGGED-SECRET what the child typed"


@pytest.fixture
def logging_put_back() -> Iterator[None]:
    """Let a test change library logging, and afterwards put it back as it was."""
    loggers = [logging.getLogger(name) for name in UVICORN_LOGGERS]
    before = [(logger.handlers, logger.propagate, logger.level) for logger in loggers]
    try:
        yield
    finally:
        for logger, (handlers, propagate, level) in zip(loggers, before, strict=True):
            logger.handlers = handlers
            logger.propagate = propagate
            logger.setLevel(level)
        root = logging.getLogger()
        root.handlers = [h for h in root.handlers if not isinstance(h, LibraryFaults)]


@pytest.fixture
def library_logging(logging_put_back: None) -> None:
    """Take over library logging as the entry point does, for one test."""
    take_over_library_logging()
    for name in UVICORN_LOGGERS:
        # So that the handler alone decides what is dropped, whatever ran before this test.
        logging.getLogger(name).setLevel(logging.DEBUG)


def raised(message: str) -> ValueError:
    """Return a ValueError that has really been raised, so that it carries a traceback."""
    try:
        raise ValueError(message)
    except ValueError as exc:
        return exc


def assert_nothing_typed(text: str) -> None:
    assert "TAGGED" not in text
    assert "child typed" not in text


# --- What libraries log ------------------------------------------------------------------


def test_an_error_uvicorn_reports_is_recorded_without_its_message_or_traceback(
    library_logging: None, capfd: pytest.CaptureFixture[str]
) -> None:
    with capture() as records:
        # As Uvicorn does when a request ends in an error that nothing handled.
        logging.getLogger("uvicorn.error").error(
            "Exception in ASGI application\n", exc_info=raised(TAGGED_TEXT)
        )
    assert len(records) == 1
    record = records[0]
    assert record["event"] == "library_fault"
    assert record["level"] == "error"
    assert record["fields"]["source"] == "uvicorn.error"
    assert record["fields"]["module"] == "test_main"
    assert isinstance(record["fields"]["line"], int)
    assert record["exception"]["type"] == "ValueError"
    assert record["exception"]["module"] == __name__
    assert_nothing_typed(json.dumps(records))
    output = capfd.readouterr()
    assert output.out == ""
    assert output.err == ""


def test_an_error_without_an_exception_and_a_warning_are_recorded_without_their_words(
    library_logging: None, capfd: pytest.CaptureFixture[str]
) -> None:
    with capture() as records:
        logging.getLogger("uvicorn.error").error("could not bind: %s", TAGGED_TEXT)
        logging.getLogger("uvicorn.error").warning(TAGGED_TEXT)
    assert [(r["event"], r["level"]) for r in records] == [
        ("library_fault", "error"),
        ("library_warning", "warning"),
    ]
    assert all(set(r["fields"]) == {"source", "module", "line"} for r in records)
    assert all("exception" not in r for r in records)
    assert_nothing_typed(json.dumps(records))
    output = capfd.readouterr()
    assert output.out + output.err == ""


def test_request_addresses_and_start_up_lines_are_dropped(
    library_logging: None, capfd: pytest.CaptureFixture[str]
) -> None:
    with capture() as records:
        # The access log's line for a request, and two lines Uvicorn writes at "info".
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", f"/chat?q={TAGGED_TEXT}", "1.1", 200
        )
        logging.getLogger("uvicorn.error").info(
            '%s - "WebSocket %s" [accepted]', "127.0.0.1:5000", f"/ws?q={TAGGED_TEXT}"
        )
        logging.getLogger("uvicorn.error").info("Application startup complete.")
        logging.getLogger("uvicorn.asgi").debug("%s", TAGGED_TEXT)
    assert records == []
    output = capfd.readouterr()
    assert output.out + output.err == ""


def test_what_any_other_library_reports_is_treated_the_same_way(
    library_logging: None, capfd: pytest.CaptureFixture[str]
) -> None:
    with capture() as records:
        logging.getLogger("asyncio").error(
            "Task exception was never retrieved", exc_info=raised(TAGGED_TEXT)
        )
        logging.getLogger("a logger named in words").warning(TAGGED_TEXT)
        logging.warning(TAGGED_TEXT)  # the root logger itself
    assert [(r["event"], r["fields"]["source"]) for r in records] == [
        ("library_fault", "asyncio"),
        ("library_warning", "unnamed"),
        ("library_warning", "root"),
    ]
    assert_nothing_typed(json.dumps(records))
    output = capfd.readouterr()
    assert output.out + output.err == ""


def test_taking_over_removes_the_handlers_that_were_writing_to_the_terminal(
    logging_put_back: None, capfd: pytest.CaptureFixture[str]
) -> None:
    # Uvicorn's own set-up, as applied when a server is configured without log_config=None,
    # and a handler on the root logger such as logging.basicConfig() adds.
    uvicorn.Config(create_app(Side.FAMILY))
    assert logging.getLogger("uvicorn").handlers
    assert logging.getLogger("uvicorn.access").handlers
    terminal = logging.StreamHandler(sys.stderr)
    logging.getLogger().addHandler(terminal)
    try:
        take_over_library_logging()
        with capture() as records:
            logging.getLogger("uvicorn.error").error(
                "Exception in ASGI application\n", exc_info=raised(TAGGED_TEXT)
            )
            logging.getLogger("uvicorn.access").info(
                '%s - "%s %s HTTP/%s" %d',
                "127.0.0.1:5000",
                "GET",
                f"/chat?q={TAGGED_TEXT}",
                "1",
                200,
            )
    finally:
        logging.getLogger().removeHandler(terminal)
    assert [r["event"] for r in records] == ["library_fault"]
    output = capfd.readouterr()
    assert output.out + output.err == ""


# --- A running server ----------------------------------------------------------------------


def test_a_server_is_configured_without_uvicorns_log_set_up_or_access_log() -> None:
    server = SideServer(create_app(Side.PARENT), Side.PARENT, 8001)
    assert server.config.log_config is None
    assert server.config.access_log is False
    assert server.side is Side.PARENT


def test_a_running_server_writes_nothing_that_a_child_typed(
    library_logging: None, capfd: pytest.CaptureFixture[str]
) -> None:
    app = create_app(Side.FAMILY)

    @app.get("/fails")
    async def fails() -> None:
        raise ValueError(TAGGED_TEXT)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))  # port 0: the system picks a free one
    port = listener.getsockname()[1]
    server = SideServer(app, Side.FAMILY, port)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.002)
        address = f"http://127.0.0.1:{port}"
        failed = httpx.get(f"{address}/fails", params={"q": TAGGED_TEXT}, timeout=5.0)
        missing = httpx.get(f"{address}/no-such-page", params={"q": TAGGED_TEXT}, timeout=5.0)
        healthy = httpx.get(f"{address}/healthz", params={"q": TAGGED_TEXT}, timeout=5.0)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
    assert not thread.is_alive()

    assert failed.status_code == 500
    assert failed.text == "Something went wrong."
    assert missing.status_code == 404
    assert healthy.status_code == 200

    output = capfd.readouterr()
    assert_nothing_typed(output.out + output.err)
    assert output.err == ""
    records = [json.loads(line) for line in output.out.splitlines()]
    # Our own record of the failure, then the record that Uvicorn reported it too.
    assert [r["event"] for r in records] == ["server_started", "request_failed", "library_fault"]
    assert records[0]["fields"] == {"side": "family", "port": port}
    assert records[1]["fields"] == {"side": "family"}
    assert records[1]["exception"]["type"] == "ValueError"
    assert records[2]["fields"]["source"] == "uvicorn.error"
    assert records[2]["exception"]["type"] == "ValueError"


# --- Start-up (M1-05) ------------------------------------------------------------------------


def test_a_listener_leaves_the_signals_to_serve() -> None:
    """Uvicorn's own handling would end the process before `serve` has put things in order."""
    listener = SideServer(FastAPI(), Side.FAMILY, 0)
    before = [signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)]
    with listener.capture_signals():
        during = [signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)]
    assert during == before


def test_told_to_stop_every_listener_stops_even_one_not_yet_made() -> None:
    class Listener:
        should_exit = False

    early = entry_point._Stopper()
    early()  # told to stop before there are any listeners
    listeners = [Listener(), Listener()]
    early.stops(listeners)
    assert [listener.should_exit for listener in listeners] == [True, True]

    stopper = entry_point._Stopper()
    listeners = [Listener(), Listener()]
    stopper.stops(listeners)
    assert [listener.should_exit for listener in listeners] == [False, False]
    stopper()
    assert [listener.should_exit for listener in listeners] == [True, True]


def test_serve_runs_one_server_for_each_side_on_its_configured_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[tuple[Side, Side, int, object]] = []
    account_services: list[object] = []
    hashers: list[str] = []

    flows: dict[Side, object] = {}

    class RecordingServer:
        def __init__(self, app: FastAPI, side: Side, port: int) -> None:
            self.built_for = (app.state.side, side, port, app.state.db)
            account_services.append(app.state.accounts)
            flows[side] = app.state.chat

        async def serve(self) -> None:
            assert hashers == ["made"]  # still open while the listeners run
            served.append(self.built_for)
            if self.built_for[0] is Side.FAMILY:  # the chat takes messages while they run
                assert not flows[Side.FAMILY]._closed

    class RecordingHasher(entry_point.CredentialHasher):
        def __init__(self) -> None:
            super().__init__()
            hashers.append("made")

        def close(self) -> None:
            super().close()
            hashers.append("closed")

    monkeypatch.setattr(entry_point, "SideServer", RecordingServer)
    monkeypatch.setattr(entry_point, "CredentialHasher", RecordingHasher)
    config = parse_config(
        {"host": {"address": "192.168.1.50"}, "app": {"family_port": 9100, "parent_port": 9200}}
    )
    with open_archive(tmp_path) as db:
        asyncio.run(entry_point.serve(config, db))
        assert served == [
            (Side.FAMILY, Side.FAMILY, 9100, db),
            (Side.PARENT, Side.PARENT, 9200, db),
        ]
    # The chat requests are the family side's (M1-11); the chat is stopped with the listeners.
    assert isinstance(flows[Side.FAMILY], ChatFlow)
    assert flows[Side.PARENT] is None
    assert flows[Side.FAMILY]._closed
    # One account service for both sides (7.4: limits that count across all accounts),
    # and its worker threads are stopped when the listeners stop.
    assert isinstance(account_services[0], AccountService)
    assert account_services[0] is account_services[1]
    assert hashers == ["made", "closed"]


@pytest.mark.parametrize("setting", [None, "", "production", "Development", "dev"])
def test_only_the_entrances_are_allowed_origins_unless_started_for_development(
    setting: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = parse_config({"host": {"address": "192.168.1.50"}})
    if setting is None:
        monkeypatch.delenv("KIDSCHAT_ENV", raising=False)
    else:
        monkeypatch.setenv("KIDSCHAT_ENV", setting)
    with capture() as records:
        development = entry_point._development()
        assert development is False
        assert entry_point._origins(config, Side.FAMILY, development) == {"https://192.168.1.50"}
        assert entry_point._origins(config, Side.PARENT, development) == {
            "https://localhost:8443",
            "https://127.0.0.1:8443",
        }
    assert records == []


def test_started_for_development_the_apps_own_ports_are_allowed_and_the_log_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = parse_config({"host": {"address": "192.168.1.50"}})
    monkeypatch.setenv("KIDSCHAT_ENV", "development")
    with capture() as records:
        development = entry_point._development()
        assert development is True
        assert "http://localhost:8000" in entry_point._origins(config, Side.FAMILY, development)
        assert "http://127.0.0.1:8001" in entry_point._origins(config, Side.PARENT, development)
    assert [(r["level"], r["event"], r["fields"]) for r in records] == [
        ("warning", "development_origins_allowed", {"side": "family"}),
        ("warning", "development_origins_allowed", {"side": "parent"}),
    ]


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with a configuration file and no data yet, which `main` is pointed at."""
    (tmp_path / "config.yaml").write_text(
        "host:\n  address: 192.168.1.50\napp:\n  family_port: 9100\n", encoding="utf-8"
    )
    monkeypatch.setenv("KIDSCHAT_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("KIDSCHAT_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("KIDSCHAT_ENV", raising=False)
    return tmp_path


def test_main_reads_the_configuration_and_opens_the_database_before_it_serves(
    installation: Path, logging_put_back: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[int, int, Database, int]] = []

    async def look(config: Config, db: Database) -> None:
        seen.append((config.app.family_port, config.app.parent_port, db, current_version(db)))

    monkeypatch.setattr(entry_point, "serve", look)
    entry_point.main()

    assert len(seen) == 1
    family_port, parent_port, db, version = seen[0]
    assert (family_port, parent_port) == (9100, 8001)  # one from the file, one by default
    assert db.path == installation / "data" / DATABASE_FILE
    assert version == len(list_migrations())
    # The database is closed once the listeners have stopped.
    with pytest.raises(DatabaseClosed), db.read():
        pass


def test_main_uses_config_yaml_and_data_in_the_current_folder_by_default(
    installation: Path, logging_put_back: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths: list[Path] = []

    async def look(config: Config, db: Database) -> None:
        paths.append(db.path)

    monkeypatch.setattr(entry_point, "serve", look)
    monkeypatch.delenv("KIDSCHAT_CONFIG")
    monkeypatch.delenv("KIDSCHAT_DATA")
    monkeypatch.chdir(installation)
    entry_point.main()
    assert paths == [Path("data") / DATABASE_FILE]
    assert (installation / "data" / DATABASE_FILE).is_file()


def test_main_stops_with_the_reason_when_the_configuration_cannot_be_used(
    installation: Path, logging_put_back: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(config: Config, db: Database) -> None:
        raise AssertionError("the app served without a configuration")

    monkeypatch.setattr(entry_point, "serve", never)
    (installation / "config.yaml").unlink()
    with pytest.raises(SystemExit) as stopped:
        entry_point.main()
    # A text as the exit code: Python prints it to the terminal and exits with status 1.
    assert "config.yaml cannot be used" in str(stopped.value.code)
    assert "copy config.example.yaml to config.yaml" in str(stopped.value.code)
    assert not (installation / "data").exists()

    (installation / "config.yaml").write_text("app:\n  family_port: 0\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        entry_point.main()
    assert "host.address" in str(stopped.value.code)
    assert "app.family_port" in str(stopped.value.code)
    assert not (installation / "data").exists()


# --- Production mode -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("production", True), (None, False), ("", False), ("development", False)],
)
def test_main_puts_the_log_in_production_mode_only_when_the_environment_says_so(
    setting: str | None,
    expected: bool,
    installation: Path,
    logging_put_back: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def serve_nothing(config: Config, db: Database) -> None:
        return None

    monkeypatch.setattr(entry_point, "serve", serve_nothing)
    if setting is not None:
        monkeypatch.setenv("KIDSCHAT_ENV", setting)
    try:
        entry_point.main()
        assert logs.is_production() is expected
    finally:
        logs.set_production(False)


def test_main_takes_over_library_logging_before_it_serves(
    installation: Path, logging_put_back: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    async def look_at_the_root_logger(config: Config, db: Database) -> None:
        handlers = logging.getLogger().handlers
        seen.append(any(isinstance(handler, LibraryFaults) for handler in handlers))

    monkeypatch.setattr(entry_point, "serve", look_at_the_root_logger)
    entry_point.main()
    assert seen == [True]
