"""Level B: the try-out's set-up command, ``make try-setup`` (MVP.md step 1; temporary).

The conversation is driven by a scripted terminal, against a real database file, real
Argon2id (with the cheap parameters that only tests use) and the stand-in model server.
Every password and PIN here is made up.
"""

import asyncio
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from kidschat.accounts.hashing import CHEAP_PARAMETERS_FOR_TESTS_ONLY, CredentialHasher
from kidschat.accounts.service import AccountService
from kidschat.archive.db import Database
from kidschat.archive.schema import SettingKey
from kidschat.archive.settings import read_setting, write_setting
from kidschat.config import Config, parse_config
from kidschat.logs import Sensitive, capture
from kidschat.setup import tryout
from kidschat.setup.tryout import GaveUp, Terminal, set_up
from kidschat.startup import open_archive
from tests.standin import CHAT_MODEL, SAFETY_MODEL, StandIn

pytestmark = pytest.mark.integration

PARENT_PASSWORD = "made-up parent password 7"
PIN = "4829"


class Script:
    """A terminal that gives the scripted answers in turn and keeps what was said."""

    def __init__(self, answers: list[str], secrets: list[str]) -> None:
        self.answers, self.secrets = list(answers), list(secrets)
        self.said: list[str] = []
        self.asked: list[str] = []

    def terminal(self) -> Terminal:
        return Terminal(ask=self._ask, secret=self._secret, say=self.said.append)

    def _ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        self.said.append("?" + prompt)
        return self.answers.pop(0)

    def _secret(self, prompt: str) -> str:
        self.asked.append(prompt)
        self.said.append("?" + prompt)
        return self.secrets.pop(0)

    @property
    def text(self) -> str:
        return "\n".join(self.said)


@pytest.fixture
def archive(tmp_path: Path) -> Iterator[tuple[Database, AccountService]]:
    hasher = CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    try:
        with open_archive(tmp_path) as db:
            yield db, AccountService(db, hasher)
    finally:
        hasher.close()


def config_for(standin: StandIn) -> Config:
    return parse_config(
        {"host": {"address": "192.168.1.50"}, "model_server": {"address": standin.base_url}}
    )


def rows(db: Database, sql: str) -> list[tuple]:
    with db.read() as conn:
        return conn.execute(sql).fetchall()


def first_run(name: str = "Mam") -> Script:
    return Script(
        answers=[name, "", "", "purple", ""],  # name; pin; band 3; purple; the suggested model
        secrets=[PARENT_PASSWORD, PARENT_PASSWORD, PIN, PIN],
    )


def test_the_first_run_makes_both_accounts_and_records_the_model(
    archive: tuple[Database, AccountService], standin: StandIn
) -> None:
    db, accounts = archive
    script = first_run()
    asyncio.run(set_up(db, accounts, config_for(standin), script.terminal()))
    made = rows(
        db, "SELECT kind, display_name, band, credential_kind, colour FROM account ORDER BY id"
    )
    assert made == [
        ("parent", "Parent", None, "password", None),
        ("chat", "Mam", 3, "pin", "purple"),
    ]
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == CHAT_MODEL
    assert rows(
        db, "SELECT action, target, detail FROM parent_action_log WHERE action = 'setting_change'"
    ) == [("setting_change", "setting active_model", CHAT_MODEL)]
    # The rules were shown before each was typed (7.4).
    said = script.said
    assert said.index("   At least 12 characters, anything allowed.") < said.index(
        "?   Parent password: "
    )
    assert said.index(
        "   4 to 8 numbers. Not all the same number, and not an easy pattern like 1234."
    ) < said.index("?   Your PIN: ")
    assert f"   The model server has {CHAT_MODEL}." in script.said
    assert f"   The model server has {SAFETY_MODEL}." in script.said
    # The two accounts can sign in with what was typed.
    assert asyncio.run(accounts.sign_in(1, Sensitive(PARENT_PASSWORD), "parent")).accepted
    assert asyncio.run(accounts.sign_in(2, Sensitive(PIN), "family")).accepted


def test_a_refused_pin_or_password_is_told_by_its_rule_and_asked_again(
    archive: tuple[Database, AccountService],
) -> None:
    db, accounts = archive
    script = Script(
        answers=["Mam", "", "", "", ""],
        secrets=[
            "too short",
            "too short",  # refused: the rule is said
            PARENT_PASSWORD,
            "not the same",  # the two differ
            "",  # nothing typed
            PARENT_PASSWORD,
            PARENT_PASSWORD,
            "1234",
            "1234",  # an easy pattern, and too common
            PIN,
            PIN,
        ],
    )
    asyncio.run(set_up(db, accounts, None, script.terminal()))
    said = script.text
    assert (
        said.count("At least 12 characters, anything allowed.") == 2
    )  # the rules, then the refusal
    assert "The two were not the same. Again, please." in said
    assert "Nothing was typed." in said
    assert "Not an easy pattern like 1234." in said
    assert "That one is too easy to guess — try another." in said
    assert len(rows(db, "SELECT id FROM account")) == 2


def test_nothing_typed_in_secret_is_shown_or_logged(
    archive: tuple[Database, AccountService], standin: StandIn
) -> None:
    db, accounts = archive
    script = first_run()
    with capture() as records:
        asyncio.run(set_up(db, accounts, config_for(standin), script.terminal()))
    for secret in (PARENT_PASSWORD, PIN):
        assert secret not in script.text
        assert secret not in str(records)
        assert secret not in str(rows(db, "SELECT * FROM parent_action_log"))


def test_the_answers_are_checked_before_going_on(archive: tuple[Database, AccountService]) -> None:
    db, accounts = archive
    script = Script(
        answers=[
            "",
            "Parent",
            "Mam",  # empty; taken by the parent account; fine
            "fingerprint",
            "password",
            "4",
            "1",
            "plaid",
            "",
            "hf.co/someone/model",
            "qwen2.5:3b",
        ],
        secrets=[PARENT_PASSWORD, PARENT_PASSWORD, "quiet-harbour-lamp", "quiet-harbour-lamp"],
    )
    asyncio.run(set_up(db, accounts, None, script.terminal()))
    said = script.text
    for words in (
        "A name is needed.",
        "Another account has that name.",
        'Type "pin" or "password".',
        "Type 1, 2 or 3.",
        "One of the colours listed, please.",
        "no / for now",
    ):
        assert words in said
    assert rows(
        db, "SELECT display_name, band, credential_kind, colour FROM account WHERE kind = 'chat'"
    ) == [("Mam", 1, "password", "blue")]
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == "qwen2.5:3b"


def test_a_second_run_only_changes_the_model(archive: tuple[Database, AccountService]) -> None:
    db, accounts = archive
    asyncio.run(set_up(db, accounts, None, first_run().terminal()))
    again = Script(answers=["qwen2.5:3b"], secrets=[])
    asyncio.run(set_up(db, accounts, None, again.terminal()))
    assert "The accounts are made already (Parent, Mam)." in again.text
    assert f"   Model [{CHAT_MODEL}]: " in again.asked  # the current one is offered
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == "qwen2.5:3b"
    assert len(rows(db, "SELECT id FROM account")) == 2
    # The same model again changes nothing, and records nothing.
    asyncio.run(set_up(db, accounts, None, Script(answers=[""], secrets=[]).terminal()))
    assert len(rows(db, "SELECT id FROM parent_action_log WHERE action = 'setting_change'")) == 2


def test_a_run_stopped_half_way_is_finished_by_the_next(
    archive: tuple[Database, AccountService],
) -> None:
    db, accounts = archive
    stopped = Script(answers=["Mam"] + ["fingerprint"] * 5, secrets=[PARENT_PASSWORD] * 2)
    with pytest.raises(GaveUp):
        asyncio.run(set_up(db, accounts, None, stopped.terminal()))
    assert rows(db, "SELECT kind FROM account") == [("parent",)]
    assert read_setting(db, SettingKey.ACTIVE_MODEL) is None
    finish = Script(answers=["Mam", "", "", "", ""], secrets=[PIN, PIN])
    asyncio.run(set_up(db, accounts, None, finish.terminal()))
    assert rows(db, "SELECT kind FROM account ORDER BY id") == [("parent",), ("chat",)]
    assert "1. The parent password" not in finish.text


def test_five_refused_passwords_stop_the_set_up(archive: tuple[Database, AccountService]) -> None:
    db, accounts = archive
    script = Script(answers=[], secrets=["short"] * 10)
    with pytest.raises(GaveUp):
        asyncio.run(set_up(db, accounts, None, script.terminal()))
    assert rows(db, "SELECT id FROM account") == []


def test_what_the_model_server_lacks_is_said_with_how_to_fetch_it(
    archive: tuple[Database, AccountService], standin: StandIn
) -> None:
    db, accounts = archive
    standin.models = [CHAT_MODEL]
    script = first_run()
    asyncio.run(set_up(db, accounts, config_for(standin), script.terminal()))
    assert f"   The model server has {CHAT_MODEL}." in script.said
    assert f"fetch it with  ollama pull {SAFETY_MODEL}" in script.text


def test_a_model_server_that_cannot_be_reached_is_said(
    archive: tuple[Database, AccountService], standin: StandIn
) -> None:
    db, accounts = archive
    standin.stop()
    script = first_run()
    asyncio.run(set_up(db, accounts, config_for(standin), script.terminal()))
    assert "cannot be reached now" in script.text
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == CHAT_MODEL  # recorded all the same


def test_the_command_uses_the_data_folder_and_says_when_it_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIDSCHAT_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KIDSCHAT_CONFIG", str(tmp_path / "no-such-config.yaml"))
    monkeypatch.setattr(
        tryout, "CredentialHasher", lambda: CredentialHasher(CHEAP_PARAMETERS_FOR_TESTS_ONLY)
    )
    script = first_run()
    monkeypatch.setattr(tryout, "Terminal", script.terminal)
    tryout.main()
    assert "The model server is not checked" in capsys.readouterr().out
    assert "http://localhost:8000/" in script.text
    conn = sqlite3.connect(tmp_path / "data" / "chat.db")
    try:
        assert conn.execute("SELECT count(*) FROM account").fetchone() == (2,)
    finally:
        conn.close()
    # Stopped: a message, status 1, nothing more changed.
    monkeypatch.setattr(tryout, "Terminal", Script(answers=["not/a/name"] * 5, secrets=[]).terminal)
    with pytest.raises(SystemExit) as stopped:
        tryout.main()
    assert stopped.value.code == 1
    assert "Nothing more was changed." in capsys.readouterr().out


def test_writing_a_setting_records_it_once(archive: tuple[Database, AccountService]) -> None:
    db, _ = archive
    write_setting(db, SettingKey.ACTIVE_MODEL, "llama3.2:3b")
    write_setting(db, SettingKey.ACTIVE_MODEL, "llama3.2:3b")
    write_setting(db, SettingKey.ACTIVE_MODEL, "qwen2.5:3b")
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == "qwen2.5:3b"
    assert rows(db, "SELECT detail FROM parent_action_log WHERE action = 'setting_change'") == [
        ("llama3.2:3b",),
        ("qwen2.5:3b",),
    ]
    with pytest.raises(TypeError):
        write_setting(db, SettingKey.ACTIVE_MODEL, 3)  # type: ignore[arg-type]
