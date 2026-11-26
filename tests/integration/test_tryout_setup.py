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
from kidschat.archive import crypto, switching
from kidschat.archive.conversations import Conversations
from kidschat.archive.crypto import PlainSealer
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
        answers=[name, "", "", "purple", "", "n"],  # name; pin; band 3; purple; model; no unlock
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
        answers=["Mam", "", "", "", "", "n"],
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
            "maybe",
            "n",  # y or n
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
        "y or n, please.",
    ):
        assert words in said
    assert rows(
        db, "SELECT display_name, band, credential_kind, colour FROM account WHERE kind = 'chat'"
    ) == [("Mam", 1, "password", "blue")]
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == "qwen2.5:3b"


def test_a_second_run_only_changes_the_model(archive: tuple[Database, AccountService]) -> None:
    db, accounts = archive
    asyncio.run(set_up(db, accounts, None, first_run().terminal()))
    again = Script(answers=["qwen2.5:3b", "n"], secrets=[])
    asyncio.run(set_up(db, accounts, None, again.terminal()))
    assert "The accounts are made already (Parent, Mam)." in again.text
    assert f"   Model [{CHAT_MODEL}]: " in again.asked  # the current one is offered
    assert read_setting(db, SettingKey.ACTIVE_MODEL) == "qwen2.5:3b"
    assert len(rows(db, "SELECT id FROM account")) == 2
    # The same model again changes nothing, and records nothing.
    asyncio.run(set_up(db, accounts, None, Script(answers=["", "n"], secrets=[]).terminal()))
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
    finish = Script(answers=["Mam", "", "", "", "", "n"], secrets=[PIN, PIN])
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


# --- "Unlock at start" (M1-07; 4.5) --------------------------------------------------------------


def turn_on(db: Database, accounts: AccountService, answers: list[str] | None = None) -> Script:
    script = Script(answers=answers or ["", "y", "saved"], secrets=[])
    asyncio.run(set_up(db, accounts, None, script.terminal()))
    return script


def shown_secret(script: Script) -> str:
    [line] = [s for s in script.said if s.startswith("      ") and len(s.strip()) == 69]
    return line.strip()  # 56 letters and digits in groups of 4


def test_turning_unlock_at_start_on_shows_the_secret_once_and_encrypts_what_is_stored(
    archive: tuple[Database, AccountService],
) -> None:
    db, accounts = archive
    asyncio.run(set_up(db, accounts, None, first_run().terminal()))
    # A stored text from before, as it is (format 0).
    _, message = Conversations(db).add_child_message(
        2, None, Sensitive("TAGGED hello"), PlainSealer()
    )
    script = turn_on(db, accounts, ["", "maybe", "y", "later", "saved"])
    assert "   Type saved when it is." in script.said
    assert "   On. 1 stored texts are now encrypted." in script.said
    secret = shown_secret(script)
    assert script.said.index("      " + secret) < script.said.index(
        "?   Type  saved  once it is safe: "
    )
    assert read_setting(db, SettingKey.UNLOCK_AT_START) == "on"
    [(generation, salt, public_key)] = rows(
        db, "SELECT chat_key_generation, kdf_salt, locked_writes_public_key FROM crypto_meta"
    )
    assert generation == 1 and len(salt) == 32 and len(public_key) == 32
    [(blob,)] = rows(db, "SELECT text FROM message")
    assert blob[0] == 1 and b"TAGGED" not in blob
    on_disk = b"".join(p.read_bytes() for p in db.path.parent.iterdir())
    assert b"TAGGED" not in on_disk  # an erasing write: gone from the write-ahead file too
    assert rows(db, "SELECT detail FROM parent_action_log WHERE action = 'setting_change'")[-1] == (
        "on; chat-key generation 1; 1 stored texts rewritten",
    )
    # The secret is not in the database, and the text opens with it.
    on_disk = b"".join(p.read_bytes() for p in db.path.parent.iterdir())
    assert secret.encode() not in on_disk and secret.replace("-", "").encode() not in on_disk
    keys = crypto.unlock(crypto.load_crypto_meta(db), Sensitive(secret))
    assert keys.open(blob, crypto.Column.MESSAGE_TEXT, message.id).reveal() == "TAGGED hello"
    # The next run offers to keep it on, and a yes changes nothing.
    again = Script(answers=["", ""], secrets=[])
    asyncio.run(set_up(db, accounts, None, again.terminal()))
    assert "   Keep it on? [Y/n]: " in again.asked
    assert rows(db, "SELECT chat_key_generation FROM crypto_meta") == [(1,)]


def test_turning_unlock_at_start_off_needs_the_secret_and_decrypts_what_is_stored(
    archive: tuple[Database, AccountService],
) -> None:
    db, accounts = archive
    asyncio.run(set_up(db, accounts, None, first_run().terminal()))
    secret = shown_secret(turn_on(db, accounts))
    keys = crypto.unlock(crypto.load_crypto_meta(db), Sensitive(secret))
    Conversations(db).add_child_message(2, None, Sensitive("TAGGED hello"), keys)
    keys.discard()
    # And one written while locked (format 2), not yet re-encrypted.
    meta = crypto.load_crypto_meta(db)
    Conversations(db).add_child_message(
        2, None, Sensitive("TAGGED while locked"), crypto.LockedSealer(meta)
    )
    off = Script(
        answers=["", "n"],
        secrets=["not a secret", crypto.generate_unlock_secret().reveal(), secret],
    )
    asyncio.run(set_up(db, accounts, None, off.terminal()))
    assert "   That is not an unlock secret (56 letters and digits)." in off.said
    assert "   That is not this database's unlock secret." in off.said
    assert "   Off. 2 stored texts are now stored as they are." in off.said
    assert read_setting(db, SettingKey.UNLOCK_AT_START) == "off"
    assert rows(db, "SELECT chat_key_generation, kdf_salt FROM crypto_meta") == [(2, None)]
    assert rows(db, "SELECT text FROM message ORDER BY created_at, seq") == [
        (b"\x00TAGGED hello",),
        (b"\x00TAGGED while locked",),
    ]
    # Five wrong secrets stop the set-up, with nothing changed.
    secret2 = shown_secret(turn_on(db, accounts))
    assert rows(db, "SELECT chat_key_generation FROM crypto_meta") == [(3,)]
    stuck = Script(answers=["", "n"], secrets=["wrong"] * 5)
    with pytest.raises(GaveUp):
        asyncio.run(set_up(db, accounts, None, stuck.terminal()))
    assert read_setting(db, SettingKey.UNLOCK_AT_START) == "on"
    assert crypto.unlock(crypto.load_crypto_meta(db), Sensitive(secret2)) is not None


def test_a_stored_text_that_does_not_open_stops_the_switch_off_with_nothing_changed(
    archive: tuple[Database, AccountService],
) -> None:
    db, accounts = archive
    asyncio.run(set_up(db, accounts, None, first_run().terminal()))
    secret = shown_secret(turn_on(db, accounts))
    stranger = crypto.LockedSealer(crypto.new_crypto_meta(crypto.generate_unlock_secret()))
    Conversations(db).add_child_message(2, None, Sensitive("TAGGED lost"), stranger)
    off = Script(answers=["", "n"], secrets=[secret])
    asyncio.run(set_up(db, accounts, None, off.terminal()))
    assert (
        "   A stored text could not be read with that secret, so nothing was changed." in off.said
    )
    assert read_setting(db, SettingKey.UNLOCK_AT_START) == "on"
    assert rows(db, "SELECT chat_key_generation FROM crypto_meta") == [(1,)]


def test_the_switch_refuses_to_turn_on_what_is_on_and_off_what_is_off(
    archive: tuple[Database, AccountService],
) -> None:
    db, _ = archive
    with pytest.raises(crypto.WrongMode):
        switching.turn_off(db, crypto.generate_unlock_secret())
    secret = crypto.generate_unlock_secret()
    switching.turn_on(db, secret)
    with pytest.raises(crypto.WrongMode):
        switching.turn_on(db, crypto.generate_unlock_secret())
    assert rows(db, "SELECT chat_key_generation FROM crypto_meta") == [(1,)]
