"""Level B: stopping the real app while an answer is being written (ARCHITECTURE.md 4.8,
"App restarts mid-answer") — BACKLOG.md M1-11.

The app is started as the installed system starts it, ``python -m kidschat``, as a process
of its own, against the stand-in model server; a browser signs in and sends a message;
then the process is told to stop, with the signal ``docker stop`` sends (SIGTERM) and with
the one Ctrl-C sends (SIGINT). Every text and PIN here is made up.
"""

import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.logs import Sensitive
from kidschat.startup import open_archive
from tests.standin import CHAT_MODEL, StandIn

pytestmark = pytest.mark.integration

PIN = "4739"
APP_FOLDER = Path(__file__).resolve().parents[2] / "app"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def prepared(folder: Path, standin: StandIn) -> tuple[int, int]:
    """A configuration file and a database with one child and a chosen model, as set-up
    will leave them. Returns the child's account and the family port."""
    family_port = free_port()
    (folder / "config.yaml").write_text(
        "host:\n  address: 192.168.1.50\n"
        f"app:\n  family_port: {family_port}\n  parent_port: {free_port()}\n"
        f"model_server:\n  address: {standin.base_url}\n",
        encoding="utf-8",
    )

    async def make_account() -> int:
        hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
        try:
            return await AccountService(db, hasher).create_chat_account(
                "Aoife", band=1, credential_kind="pin", credential=Sensitive(PIN)
            )
        finally:
            hasher.close()

    with open_archive(folder / "data") as db:
        account = asyncio.run(make_account())
        with db.write() as conn:
            conn.execute(
                "INSERT INTO setting (key, value, updated_at) VALUES ('active_model', ?, 1)",
                (CHAT_MODEL,),
            )
    return account, family_port


def wait_until_listening(address: str, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 20
    while True:
        assert process.poll() is None, "the app stopped while starting"
        assert time.monotonic() < deadline, "the app did not start"
        try:
            if httpx.get(address + "/healthz", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.05)


class RunningApp:
    """The app as a process of its own, with one child signed in and an answer being
    written (the stand-in takes 30 seconds over it)."""

    def __init__(self, folder: Path, standin: StandIn) -> None:
        self.folder = folder
        account, family_port = prepared(folder, standin)
        self.address = f"http://127.0.0.1:{family_port}"
        environment = os.environ | {
            "KIDSCHAT_CONFIG": str(folder / "config.yaml"),
            "KIDSCHAT_DATA": str(folder / "data"),
            "KIDSCHAT_ENV": "development",  # so that a page at the app's own port may ask
            "PYTHONPATH": str(APP_FOLDER),
        }
        standin.slow(CHAT_MODEL, 30, "An answer nobody will see")
        with (
            open(folder / "out.log", "w", encoding="utf-8") as out,
            open(folder / "err.log", "w", encoding="utf-8") as err,
        ):
            self.process = subprocess.Popen(  # noqa: S603 - our own app, started as the system does
                [sys.executable, "-m", "kidschat"], env=environment, stdout=out, stderr=err
            )
        try:
            wait_until_listening(self.address, self.process)
            origin = {"origin": self.address}
            signed_in = httpx.post(
                self.address + "/session/sign-in",
                data={"account": str(account), "credential": PIN},
                headers=origin,
                timeout=20,
            )
            # Over plain http a browser would not keep this cookie (BACKLOG.md OQ-31); the
            # test hands it back itself.
            self.browser = origin | {
                "cookie": signed_in.headers["set-cookie"].split(";")[0],
                "x-csrf-token": signed_in.json()["csrf"],
            }
            sent = httpx.post(
                self.address + "/chat/messages", data={"text": "A question"}, headers=self.browser
            )
            assert sent.json()["outcome"] == "answering"
            time.sleep(0.3)  # the answer is being written
        except BaseException:
            self.kill()
            raise

    def told_to_stop(self, told: signal.Signals, within: float) -> int:
        """Send the signal; the exit status, once the process has ended."""
        try:
            self.process.send_signal(told)
            return self.process.wait(timeout=within)
        finally:
            self.kill()

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()

    def rows(self) -> list[tuple]:
        database = sqlite3.connect(self.folder / "data" / "chat.db")
        try:
            return database.execute("SELECT kind, status FROM message ORDER BY seq").fetchall()
        finally:
            database.close()

    def log(self) -> list[dict]:
        lines = (self.folder / "out.log").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def marked_failed_and_logged(self) -> bool:
        failed = [r["fields"] for r in self.log() if r["event"] == "answer_failed"]
        return self.rows() == [("child_message", None), ("answer", "failed")] and [
            (f["failure"], f["cause"]) for f in failed
        ] == [("went_wrong", "app_stopped")]


@pytest.mark.parametrize("told", [signal.SIGTERM, signal.SIGINT])
def test_told_to_stop_the_app_marks_the_answer_failed_and_ends_in_order(
    tmp_path: Path, standin: StandIn, told: signal.Signals
) -> None:
    app = RunningApp(tmp_path, standin)
    assert app.told_to_stop(told, within=20) == 0
    assert (tmp_path / "err.log").read_text(encoding="utf-8") == ""
    assert app.marked_failed_and_logged()
    assert [r["event"] for r in app.log() if r["level"] == "error"] == []


def test_a_request_left_half_sent_does_not_keep_the_app_from_stopping(
    tmp_path: Path, standin: StandIn
) -> None:
    """A phone that left the wifi in the middle of sending. ``docker stop`` waits 10
    seconds before it kills; the app must be done by then."""
    app = RunningApp(tmp_path, standin)
    half = (
        "POST /chat/messages HTTP/1.1\r\nHost: x\r\n"
        f"Origin: {app.browser['origin']}\r\nCookie: {app.browser['cookie']}\r\n"
        "Content-Type: application/x-www-form-urlencoded\r\nContent-Length: 100\r\n\r\n"
        "text=half"
    )
    with socket.create_connection(("127.0.0.1", int(app.address.rsplit(":", 1)[1]))) as phone:
        phone.sendall(half.encode("ascii"))
        time.sleep(0.3)
        started = time.monotonic()
        assert app.told_to_stop(signal.SIGTERM, within=9) == 0
        assert time.monotonic() - started < 9
    assert app.marked_failed_and_logged()
