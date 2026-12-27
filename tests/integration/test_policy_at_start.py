"""Level B: the guardrail policy at start (ARCHITECTURE.md 6.9; BACKLOG.md M2-01): the
stamp noted in the parent-action log, and what the app does when a file is missing or
invalid — runs, gives children "resting", keeps the fault for the status page."""

import shutil
from pathlib import Path

import pytest

from kidschat.archive.db import Database
from kidschat.chat import running
from kidschat.chat.running import load_policy_files
from kidschat.logs import capture
from kidschat.startup import open_archive
from tests.integration.homes import AS_A_BROWSER, Home
from tests.standin import CHAT_MODEL

pytestmark = pytest.mark.integration

SHIPPED = Path(__file__).parents[2] / "guardrails"


def changes(db: Database) -> list[str | None]:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT detail FROM parent_action_log WHERE action = 'guardrail_policy_change' "
            "ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def test_a_change_of_stamp_goes_in_the_parent_action_log(tmp_path: Path) -> None:
    folder = tmp_path / "guardrails"
    shutil.copytree(SHIPPED, folder)
    with open_archive(tmp_path / "data") as db:
        with capture() as lines:
            policy, error = load_policy_files(db, folder)
        assert error is None and policy is not None
        first = policy.stamp
        assert changes(db) == [f"stamp none -> {first}"]
        assert [line["event"] for line in lines] == ["policy_loaded", "policy_changed"]
        # The same files again: nothing new.
        with capture() as lines:
            load_policy_files(db, folder)
        assert changes(db) == [f"stamp none -> {first}"]
        assert [line["event"] for line in lines] == ["policy_loaded"]
        # A change: the parent can see when the rules changed (6.9).
        path = folder / "replies" / "band_2.yaml"
        path.write_text(
            path.read_text(encoding="utf-8").replace("instead?", "instead!"), encoding="utf-8"
        )
        policy, _ = load_policy_files(db, folder)
        assert changes(db) == [f"stamp none -> {first}", f"stamp {first} -> {policy.stamp}"]
        assert policy.stamp != first


def test_a_missing_or_invalid_file_is_an_error_and_a_text_for_the_status_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "guardrails"
    shutil.copytree(SHIPPED, folder)
    (folder / "lists" / "G13.txt").unlink()
    with open_archive(tmp_path / "data") as db:
        with capture() as lines:
            policy, error = load_policy_files(db, folder)
        assert policy is None
        assert error == "lists/G13.txt: the file was not found"
        assert [(line["level"], line["event"], line["fields"]) for line in lines] == [
            ("error", "policy_invalid", {"file": "lists:G13.txt"})
        ]
        assert changes(db) == []
        # The folder comes from KIDSCHAT_GUARDRAILS when none is given (the container).
        monkeypatch.setenv("KIDSCHAT_GUARDRAILS", str(tmp_path / "nowhere"))
        policy, error = load_policy_files(db, None)
        assert policy is None and error is not None
        assert error.startswith("guardrails: the guardrails folder was not found at ")
        monkeypatch.delenv("KIDSCHAT_GUARDRAILS")
        monkeypatch.chdir(SHIPPED.parent)
        policy, error = load_policy_files(db, None)
        assert policy is not None and error is None


def test_nothing_in_the_files_can_stop_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fault the loader did not foresee is still a log line and "resting", not a stop."""

    def surprised(folder: Path) -> None:
        raise ValueError("something the loader did not expect")

    monkeypatch.setattr(running, "load_policy", surprised)
    with open_archive(tmp_path / "data") as db, capture() as lines:
        policy, error = load_policy_files(db, SHIPPED)
    assert policy is None
    assert error == "the guardrail files could not be read (see the technical log)"
    assert [(line["level"], line["event"]) for line in lines] == [("error", "policy_invalid")]


async def test_with_invalid_files_the_app_runs_and_children_see_resting(
    tmp_path: Path, home: Home
) -> None:
    await home.ask("Before the files broke")  # answered: the policy is fine
    assert home.last and (await home.outcome(home.last))["stage"] == "done"
    folder = tmp_path / "broken"
    shutil.copytree(SHIPPED, folder)
    (folder / "policy.yaml").write_text("bands: [\n", encoding="utf-8")
    await home.stop()
    home.db = home.db  # the same database: the parent pages and the archive still work
    running.DEFAULT_GUARDRAILS_FOLDER = str(folder)
    try:
        await home.start()
    finally:
        running.DEFAULT_GUARDRAILS_FOLDER = "guardrails"
    assert home.chat.policy is None
    assert home.chat.policy_error == "policy.yaml: the file is not well-formed YAML near line 2"
    await home.sign_in()
    body = (await home.browser.get("/chat", headers=AS_A_BROWSER)).text
    assert "I&#39;m resting right now — try again later" in body
    assert "Before the files broke" in body  # the chats can still be read: only the answers stop
    with capture() as lines:
        outcome = await home.ask("Are you there?")
    assert (outcome["stage"], outcome["failure"]) == ("failed", "resting")
    [failed] = [line for line in lines if line["event"] == "answer_failed"]
    assert failed["fields"]["cause"] == "policy_invalid"
    assert home.standin.requests_for(CHAT_MODEL)[-1].messages[-1]["content"] != "Are you there?"


async def test_answers_carry_the_policy_stamp(home: Home) -> None:
    await home.ask("What is the policy stamp?")
    stamp = home.chat.policy.stamp
    assert len(stamp) == 12
    with home.db.read() as conn:
        rows = conn.execute("SELECT kind, policy_stamp FROM message ORDER BY seq").fetchall()
    assert rows == [("child_message", None), ("answer", stamp)]
