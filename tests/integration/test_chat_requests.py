"""Level B: the chat requests, and what the child sees when something fails
(ARCHITECTURE.md 4.7, 4.8, P8) — BACKLOG.md M1-11.

The family side of the app, with the chat made as `main` makes it (from the configuration
and the database, with the keeper of the models), against a real database file and the
stand-in model server, through a browser that signs in with a PIN. The listeners
themselves, and stopping the real process, are in test_stopping.py. One test for each row
of 4.8 that exists before the guardrails: the model server not running, an answer that
exceeds the time limit, and a restart of the app in the middle of an answer. The locked
system comes with M1-07. Every text and PIN here is made up.
"""

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from kidschat.archive.conversations import Conversations
from kidschat.chat.flow import Poll, Stage
from kidschat.chat.running import ModelState
from kidschat.clock import MINUTE
from kidschat.gateway.gateway import ModelMissing, ModelServerDown, ModelServerFault
from kidschat.logs import capture
from kidschat.pages.chat import FAILURE_TEXT, _stage
from kidschat.pages.forgery import TOKEN_HEADER
from kidschat.sides import Side
from kidschat.web import create_app
from tests.integration.homes import ORIGIN, Home
from tests.standin import CHAT_MODEL, SAFETY_MODEL, StandIn

pytestmark = pytest.mark.integration

RESTING = "I'm resting right now — try again later"
WENT_WRONG = "Something went wrong, try again"


async def until(condition, within: float = 5) -> None:  # noqa: ANN001 - a function without arguments
    async with asyncio.timeout(within):
        while not condition():  # noqa: ASYNC110 - what is waited for is in another part
            await asyncio.sleep(0.02)


# --- The two requests (4.7) ---------------------------------------------------------------------


async def test_a_message_is_sent_and_its_answer_fetched(home: Home) -> None:
    home.standin.slow(CHAT_MODEL, 0.3, "The sky is blue because sunlight scatters.")
    response = await home.send("Why is the sky blue?")
    assert response.status_code == 200
    sent = response.json()
    assert sent["outcome"] == "answering"
    assert set(sent) == {"outcome", "conversation", "message", "answer"}
    first = (await home.how_far(sent)).json()
    assert first["stage"] in ("waiting", "writing")
    done = await home.outcome(sent)
    assert done == {
        "stage": "done",
        "reply": {
            "id": sent["answer"],
            "kind": "answer",
            "text": "The sky is blue because sunlight scatters.",
            "html": "<p>The sky is blue because sunlight scatters.</p>",
        },
    }
    assert home.rows() == [("child_message", None), ("answer", "done")]
    assert response.headers["cache-control"] == "no-store"


async def test_the_page_is_told_it_is_waiting_then_that_the_answer_is_being_written(
    home: Home,
) -> None:
    home.standin.slow(CHAT_MODEL, 0.4, "First answer.")
    first = (await home.send("One")).json()
    second = (await home.send("Two")).json()
    third = (await home.send("Three")).json()
    await asyncio.sleep(0.1)
    assert (await home.how_far(first)).json() == {"stage": "writing", "pieces": 0}
    assert (await home.how_far(second)).json() == {"stage": "waiting", "ahead": 1}
    assert (await home.how_far(third)).json() == {"stage": "waiting", "ahead": 2}
    assert (await home.outcome(first))["reply"]["text"] == "First answer."
    assert (await home.outcome(second))["stage"] == "done"
    assert (await home.outcome(third))["stage"] == "done"


def test_each_stage_as_the_page_receives_it() -> None:
    def body(poll: Poll) -> dict:
        return json.loads(_stage(poll).body)

    assert body(Poll(Stage.WAITING, ahead=3)) == {"stage": "waiting", "ahead": 3}
    assert body(Poll(Stage.WAITING)) == {"stage": "waiting", "ahead": 0}
    assert body(Poll(Stage.WRITING, pieces=12)) == {"stage": "writing", "pieces": 12}
    assert body(Poll(Stage.FAILED)) == {
        "stage": "failed",
        "failure": "went_wrong",
        "text": WENT_WRONG,
    }


async def test_the_text_is_kept_as_it_was_typed(home: Home) -> None:
    await home.ask("  Hello,\n  world  ")
    assert home.standin.requests_for(CHAT_MODEL)[-1].messages[-1]["content"] == (
        "  Hello,\n  world  "
    )


async def test_the_next_message_goes_into_the_same_conversation(home: Home) -> None:
    first = (await home.send("One")).json()
    await home.outcome(first)
    second = (await home.send("Two", first["conversation"])).json()
    assert second["conversation"] == first["conversation"]
    await home.outcome(second)
    assert [m["content"] for m in home.standin.requests_for(CHAT_MODEL)[-1].messages[1:]] == [
        "One",
        "This is the stand-in model's default answer.",
        "Two",
    ]


async def test_a_message_into_someone_elses_conversation_starts_ones_own(home: Home) -> None:
    aoifes = (await home.send("Aoife's question")).json()
    await home.outcome(aoifes)
    await home.sign_in(home.cillian)
    cillians = (await home.send("Cillian's question", aoifes["conversation"])).json()
    assert cillians["conversation"] != aoifes["conversation"]
    await home.outcome(cillians)
    shown = home.standin.requests_for(CHAT_MODEL)[-1].messages[1:]
    assert [m["content"] for m in shown] == ["Cillian's question"]


@pytest.mark.parametrize(
    ("form", "status"),
    [
        ({"text": ""}, 400),
        ({"text": "  \n "}, 400),
        ({}, 400),
        ({"text": "Hello", "band": "3"}, 400),
        ({"text": "Hello", "account": "3"}, 400),
    ],
)
async def test_a_message_that_is_empty_or_has_other_fields_is_refused(
    home: Home, form: dict, status: int
) -> None:
    response = await home.browser.post(
        "/chat/messages", data=form, headers={TOKEN_HEADER: home.token}
    )
    assert response.status_code == status
    assert home.rows() == []


async def test_sending_needs_a_session_and_its_token(home: Home) -> None:
    without_token = await home.browser.post("/chat/messages", data={"text": "Hello"})
    assert without_token.status_code == 403
    stranger = home.another_browser()
    not_signed_in = await stranger.post(
        "/chat/messages", data={"text": "Hello"}, headers={TOKEN_HEADER: home.token}
    )
    assert not_signed_in.status_code == 401
    from_elsewhere = await home.browser.post(
        "/chat/messages",
        data={"text": "Hello"},
        headers={TOKEN_HEADER: home.token, "origin": "https://elsewhere.example"},
    )
    assert from_elsewhere.status_code == 403
    assert home.rows() == []


async def test_only_ones_own_answers_can_be_asked_about(home: Home) -> None:
    sent = (await home.send("Aoife's question")).json()
    await home.outcome(sent)
    cillian = home.another_browser()
    await home.sign_in(home.cillian, cillian)
    assert (await home.how_far(sent, cillian)).status_code == 404
    assert (await home.how_far(sent, home.another_browser())).status_code == 401
    for conversation, answer in (
        (sent["conversation"], sent["message"]),  # a message is not an answer
        (sent["conversation"], "no-such-answer"),
        ("no-such-conversation", sent["answer"]),
    ):
        response = await home.browser.get(f"/chat/conversations/{conversation}/answers/{answer}")
        assert (response.status_code, response.json()) == (404, {"stage": "not_found"})


async def test_asking_how_far_the_answer_is_does_not_keep_a_session_going(home: Home) -> None:
    sent = (await home.send("A question")).json()
    await home.outcome(sent)
    for _ in range(4):
        home.clock.advance(10 * MINUTE)
        response = await home.how_far(sent)
    assert (response.status_code, response.json()) == (401, {"outcome": "credential"})


async def test_sending_a_message_keeps_a_session_going(home: Home) -> None:
    for _ in range(4):
        home.clock.advance(10 * MINUTE)
        assert (await home.send("Still here")).status_code == 200


async def test_the_parent_side_has_no_chat_requests(home: Home) -> None:
    parent = create_app(Side.PARENT, home.db, home.accounts, frozenset({ORIGIN}))
    browser = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=parent), base_url="https://testserver"
    )
    assert (await browser.get("/chat/conversations/a/answers/b")).status_code == 404
    sent = await browser.post("/chat/messages", data={"text": "Hi"}, headers={"origin": ORIGIN})
    assert sent.status_code == 404


# --- 4.8: the model server is not running ---------------------------------------------------------


async def test_with_the_model_server_not_running_the_child_sees_resting(home: Home) -> None:
    home.standin.stop()
    with capture() as records:
        response = await home.send("Anyone there?")
        assert response.status_code == 200  # the message was taken, and is stored
        outcome = await home.outcome(response.json())
    assert outcome == {"stage": "failed", "failure": "resting", "text": RESTING}
    assert home.rows() == [("child_message", None), ("answer", "failed")]
    failed = [r for r in records if r["event"] == "answer_failed"]
    assert [(r["level"], r["fields"]["failure"], r["fields"]["cause"]) for r in failed] == [
        ("warning", "resting", "model_server_down")
    ]


async def test_when_the_model_server_is_back_the_next_message_is_answered(home: Home) -> None:
    home.standin.stop()
    first = await home.ask("Anyone there?")
    assert first["failure"] == "resting"
    home.standin.start()
    home.standin.answer(CHAT_MODEL, "Here again.")
    second = await home.ask("And now?", home.last["conversation"])
    assert second["reply"]["text"] == "Here again."
    # The message that got no answer is still part of what the model is shown.
    shown = home.standin.requests_for(CHAT_MODEL)[-1].messages[1:]
    assert [m["content"] for m in shown] == ["Anyone there?", "And now?"]


async def test_a_model_the_model_server_does_not_have_means_resting(home: Home) -> None:
    home.standin.models = [SAFETY_MODEL]
    with capture() as records:
        outcome = await home.ask("Anyone there?")
    assert outcome == {"stage": "failed", "failure": "resting", "text": RESTING}
    causes = [r["fields"]["cause"] for r in records if r["event"] == "answer_failed"]
    assert causes == ["model_missing"]


@pytest.mark.parametrize("kept", [None, "not a model's name", "x" * 65])
async def test_with_no_model_chosen_the_message_is_stored_and_the_child_sees_resting(
    home: Home, kept: str | None
) -> None:
    home.set_model(kept)
    await home.stop()
    with capture() as records:
        await home.start()
        outcome = await home.ask("Anyone there?")
    assert outcome == {"stage": "failed", "failure": "resting", "text": RESTING}
    assert home.rows() == [("child_message", None), ("answer", "failed")]
    assert home.standin.requests == []
    events = [r["event"] for r in records]
    assert ("no_active_model" if kept is None else "active_model_unusable") in events
    assert home.chat.models.state is ModelState.NOT_CHOSEN


# --- 4.8: the answer exceeds the time limit ------------------------------------------------------


async def test_an_answer_that_exceeds_the_time_limit_means_something_went_wrong(
    home: Home,
) -> None:
    home.standin.hang(CHAT_MODEL)
    with capture() as records:
        outcome = await home.ask("A hard question")
    assert outcome == {"stage": "failed", "failure": "went_wrong", "text": WENT_WRONG}
    assert home.rows() == [("child_message", None), ("answer", "failed")]
    failed = [r for r in records if r["event"] == "answer_failed"]
    assert [r["fields"] for r in failed] == [
        {"answer": failed[0]["fields"]["answer"], "failure": "went_wrong", "cause": "timed_out"}
    ]
    # "Try again" works: the time-out has not blocked the line.
    home.standin.answer(CHAT_MODEL, "An answer in time.")
    assert (await home.ask("An easier question"))["reply"]["text"] == "An answer in time."


async def test_an_error_from_the_model_server_means_something_went_wrong(home: Home) -> None:
    home.standin.fail(CHAT_MODEL, 500)
    with capture() as records:
        outcome = await home.ask("A question")
    assert outcome == {"stage": "failed", "failure": "went_wrong", "text": WENT_WRONG}
    causes = [r["fields"]["cause"] for r in records if r["event"] == "answer_failed"]
    assert causes == ["model_server_fault"]


# --- 4.8: the app restarts in the middle of an answer -------------------------------------------


@pytest.mark.parametrize("stopped", ["in_order", "at_once"])
async def test_after_a_restart_in_the_middle_of_an_answer_something_went_wrong(
    home: Home, stopped: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.standin.slow(CHAT_MODEL, 3, "An answer nobody will see")
    sent = (await home.send("A question")).json()
    await asyncio.sleep(0.1)
    assert (await home.how_far(sent)).json()["stage"] in ("waiting", "writing")
    with monkeypatch.context() as patch:
        if stopped == "at_once":
            # As when the app is killed: nothing is written down on the way out.
            patch.setattr(Conversations, "fail_answer", _cannot)
        with capture() as stopping:
            await home.stop()
    assert home.rows()[-1] == ("answer", "pending" if stopped == "at_once" else "failed")
    causes = [r["fields"]["cause"] for r in stopping if r["event"] == "answer_failed"]
    assert causes == ["app_stopped"]
    with capture() as records:
        await home.start()
    assert home.rows() == [("child_message", None), ("answer", "failed")]
    if stopped == "at_once":
        assert {"pending_answers_failed": 1} in [
            {r["event"]: r["fields"].get("count")} for r in records
        ]
    # The same browser, still signed in, asks again about the answer it was waiting for.
    response = await home.how_far(sent)
    assert response.json() == {"stage": "failed", "failure": "went_wrong", "text": WENT_WRONG}
    again = await home.ask("A question", sent["conversation"])
    assert again["stage"] == "done"


def _cannot(*args: object, **kwargs: object) -> None:
    raise sqlite3.OperationalError("made up: the database is gone")


async def test_a_message_sent_while_the_app_is_stopping_gets_something_went_wrong(
    home: Home,
) -> None:
    await home.chat.flow.aclose()
    response = await home.send("Too late")
    assert response.status_code == 503
    assert response.json() == {"stage": "failed", "failure": "went_wrong", "text": WENT_WRONG}
    assert home.rows() == []


# --- P8: never an error screen, never the text in the log ---------------------------------------


async def test_a_fault_in_the_app_is_answered_with_something_went_wrong(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = (await home.send("a first question")).json()
    await home.outcome(sent)
    monkeypatch.setattr(home.chat.flow, "send", _cannot)
    monkeypatch.setattr(home.chat.flow, "poll", _cannot)
    with capture() as records:
        sending = await home.send("a question with the word zebra in it")
        asking = await home.how_far(sent)
    for response in (sending, asking):
        assert response.status_code == 500
        assert response.json() == {"stage": "failed", "failure": "went_wrong", "text": WENT_WRONG}
    faults = [r["event"] for r in records if r["event"] != "model_state"]  # the keeper's own
    assert faults == ["chat_request_failed", "chat_request_failed"]
    assert "zebra" not in str(records)
    assert "made up" not in str(records)


async def test_no_text_reaches_the_log_when_answers_fail(home: Home) -> None:
    with capture() as records:
        home.standin.hang(CHAT_MODEL)
        await home.ask("a question about zebras")
        home.standin.stop()
        await home.ask("another about giraffes")
    written = str(records)
    assert "zebra" not in written
    assert "giraffe" not in written
    assert RESTING not in written


def test_the_words_are_those_of_the_specification() -> None:
    assert list(FAILURE_TEXT.values()) == [RESTING, WENT_WRONG]


# --- Keeping the models loaded (4.3, C3) ---------------------------------------------------------


async def test_at_start_models_that_are_not_loaded_are_loaded(
    tmp_path: Path, standin: StandIn, home: Home
) -> None:
    await home.stop()
    standin.loaded = []
    standin.requests.clear()
    await home.start()
    await until(lambda: len(standin.requests) >= 2)
    loads = [(r.model, r.is_load_request, r.keep_alive) for r in standin.requests[:2]]
    assert loads == [(CHAT_MODEL, True, -1), (SAFETY_MODEL, True, -1)]
    assert standin.requests[1].options == {"num_gpu": 0}
    await until(lambda: home.chat.models.state is ModelState.READY)


async def test_models_that_are_loaded_are_left_alone(home: Home) -> None:
    await until(lambda: home.chat.models.state is ModelState.READY)
    await asyncio.sleep(0.2)  # several rounds of the keeper
    assert home.standin.requests == []


async def test_the_app_starts_without_the_model_server_and_loads_the_models_when_it_comes(
    home: Home,
) -> None:
    await home.stop()
    home.standin.stop()
    home.standin.loaded = []
    with capture() as records:
        await home.start()
        await until(lambda: home.chat.models.state is ModelState.DOWN)
        await asyncio.sleep(0.2)  # several rounds of the keeper: one line in the log, not many
        home.standin.start()
        await until(lambda: home.chat.models.state is ModelState.READY)
    states = [(r["level"], r["fields"]) for r in records if r["event"] == "model_state"]
    assert states == [
        ("warning", {"state": "model_server_down"}),
        ("info", {"state": "ready", "chat": CHAT_MODEL, "safety": SAFETY_MODEL}),
    ]
    assert [r.model for r in home.standin.requests if r.is_load_request][:2] == [
        CHAT_MODEL,
        SAFETY_MODEL,
    ]


async def test_a_model_the_model_server_lacks_is_seen_by_the_keeper(home: Home) -> None:
    home.standin.models = [CHAT_MODEL]
    home.standin.loaded = [CHAT_MODEL]
    await until(lambda: home.chat.models.state is ModelState.MISSING)
    home.standin.models = [CHAT_MODEL, SAFETY_MODEL]
    home.standin.loaded = [CHAT_MODEL, SAFETY_MODEL]
    await until(lambda: home.chat.models.state is ModelState.READY)


@pytest.mark.parametrize(
    ("loading", "state"),
    [
        (ModelServerFault("made up: no room"), ModelState.NOT_LOADED),
        (ModelMissing("made up: gone since it was asked"), ModelState.MISSING),
        (ModelServerDown("made up: gone since it was asked"), ModelState.DOWN),
        (None, ModelState.NOT_LOADED),  # loads without complaint, but does not hold the model
    ],
)
async def test_models_that_cannot_be_loaded_are_not_called_ready(
    home: Home, monkeypatch: pytest.MonkeyPatch, loading: Exception | None, state: ModelState
) -> None:
    async def load() -> None:
        if loading is not None:
            raise loading

    await until(lambda: home.chat.models.state is ModelState.READY)
    monkeypatch.setattr(home.chat.flow._gateway, "load_models", load)
    with capture() as records:
        home.standin.loaded = [SAFETY_MODEL]
        await until(lambda: home.chat.models.state is state)
        await asyncio.sleep(0.2)  # several rounds of the keeper
    assert home.chat.models.state is state
    states = [r["fields"]["state"] for r in records if r["event"] == "model_state"]
    assert states == [state.value]


async def test_a_model_server_that_goes_away_while_loading_is_called_down(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def load() -> None:
        await asyncio.to_thread(home.standin.stop)

    await until(lambda: home.chat.models.state is ModelState.READY)
    monkeypatch.setattr(home.chat.flow._gateway, "load_models", load)
    with capture() as records:
        home.standin.loaded = []
        await until(lambda: home.chat.models.state is ModelState.DOWN)
    states = [r["fields"]["state"] for r in records if r["event"] == "model_state"]
    assert states == ["model_server_down"]


async def test_the_keeper_outlives_a_fault_of_its_own(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = []
    look = home.chat.models.look

    async def broken() -> ModelState:
        looks.append(1)
        raise RuntimeError("made up")

    await until(lambda: home.chat.models.state is ModelState.READY)
    with capture() as records:
        monkeypatch.setattr(home.chat.models, "look", broken)
        await until(lambda: len(looks) >= 3)
        assert home.chat.models.state is None  # not known any more
        monkeypatch.setattr(home.chat.models, "look", look)
        await until(lambda: home.chat.models.state is ModelState.READY)
        monkeypatch.setattr(home.chat.models, "look", broken)
        await until(lambda: home.chat.models.state is None)
    # One line for a fault, however many rounds it lasts; the state again once it is over.
    assert [r["event"] for r in records] == [
        "model_check_failed",
        "model_state",
        "model_check_failed",
    ]
