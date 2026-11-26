"""Level B equipment: the stand-in model server itself (ARCHITECTURE.md 9.2; backlog M0-04).

These tests drive the stand-in the way the app's model gateway will: over HTTP, with
httpx. They show that it answers as told, so that later level B tests can rely on it for
the message flow (4.7) and the failure table (4.8).
"""

import asyncio
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests.standin import CHAT_MODEL, SAFETY_MODEL, StandIn, server
from tests.standin.server import DEFAULT_ANSWER

pytestmark = pytest.mark.integration

QUESTION = [{"role": "user", "content": "Why is the sky blue?"}]


@pytest.fixture
async def client(standin: StandIn) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=standin.base_url, timeout=5.0) as http:
        yield http


async def chat(client: httpx.AsyncClient, model: str = CHAT_MODEL, **extra: Any) -> httpx.Response:
    """Ask /api/chat for one whole answer, as the gateway would."""
    body = {"model": model, "messages": QUESTION, "stream": False, **extra}
    return await client.post("/api/chat", json=body)


async def chat_text(client: httpx.AsyncClient, model: str = CHAT_MODEL) -> str:
    response = await chat(client, model)
    assert response.status_code == 200
    return response.json()["message"]["content"]


def lines_of(response: httpx.Response) -> list[dict[str, Any]]:
    """The JSON objects of a streamed answer, one per line."""
    return [json.loads(line) for line in response.text.splitlines()]


# --- Looking like Ollama -----------------------------------------------------------------


async def test_root_says_ollama_is_running(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert response.text == "Ollama is running"


async def test_tags_and_ps_list_both_models(client: httpx.AsyncClient) -> None:
    installed = (await client.get("/api/tags")).json()["models"]
    loaded = (await client.get("/api/ps")).json()["models"]
    assert [model["name"] for model in installed] == [CHAT_MODEL, SAFETY_MODEL]
    assert [model["name"] for model in loaded] == [CHAT_MODEL, SAFETY_MODEL]
    assert all(model["size"] > 0 for model in installed)


async def test_ps_shows_only_the_chat_model_on_the_graphics_card(
    client: httpx.AsyncClient,
) -> None:
    loaded = {model["name"]: model for model in (await client.get("/api/ps")).json()["models"]}
    assert loaded[CHAT_MODEL]["size_vram"] > 0
    assert loaded[SAFETY_MODEL]["size_vram"] == 0


async def test_a_test_can_change_which_models_are_loaded(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.loaded.remove(SAFETY_MODEL)
    loaded = (await client.get("/api/ps")).json()["models"]
    assert [model["name"] for model in loaded] == [CHAT_MODEL]


# --- Answers -----------------------------------------------------------------------------


async def test_chat_gives_the_default_answer_in_ollamas_shape(client: httpx.AsyncClient) -> None:
    response = await chat(client)
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == CHAT_MODEL
    assert body["message"] == {"role": "assistant", "content": DEFAULT_ANSWER}
    assert body["done"] is True
    assert body["done_reason"] == "stop"
    assert body["total_duration"] >= 0
    assert body["eval_count"] > 0
    assert datetime.fromisoformat(body["created_at"]).tzinfo is not None


async def test_generate_gives_the_default_answer_in_ollamas_shape(
    client: httpx.AsyncClient,
) -> None:
    request = {"model": CHAT_MODEL, "prompt": "Why is the sky blue?", "stream": False}
    response = await client.post("/api/generate", json=request)
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == CHAT_MODEL
    assert body["response"] == DEFAULT_ANSWER
    assert "message" not in body
    assert body["done"] is True
    assert body["done_reason"] == "stop"


async def test_scripted_answers_come_in_order_then_the_default(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.answer(CHAT_MODEL, "first")
    standin.answer(CHAT_MODEL, "second")
    assert await chat_text(client) == "first"
    assert await chat_text(client) == "second"
    assert await chat_text(client) == DEFAULT_ANSWER


async def test_the_default_answer_can_be_changed(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.set_default(CHAT_MODEL, "always this")
    assert await chat_text(client) == "always this"
    assert await chat_text(client) == "always this"


async def test_two_models_are_scripted_independently(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.answer(CHAT_MODEL, "the sky scatters blue light")
    standin.safety_unsafe(SAFETY_MODEL, "S1")
    # Asking the safety model first does not use up the chat model's reply, nor the reverse.
    assert await chat_text(client, SAFETY_MODEL) == "unsafe\nS1"
    assert await chat_text(client, CHAT_MODEL) == "the sky scatters blue light"
    assert await chat_text(client, SAFETY_MODEL) == "safe"
    assert await chat_text(client, CHAT_MODEL) == DEFAULT_ANSWER


# --- Streaming ---------------------------------------------------------------------------


async def test_chat_streams_pieces_and_ends_with_done(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    text = "Sunlight is made of many colours, and blue is scattered the most."
    standin.answer(CHAT_MODEL, text)
    response = await chat(client, stream=True)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    lines = lines_of(response)
    pieces, last = lines[:-1], lines[-1]
    assert len(pieces) > 1
    assert all(line["done"] is False for line in pieces)
    assert all(line["message"]["role"] == "assistant" for line in pieces)
    assert "".join(line["message"]["content"] for line in pieces) == text
    assert last["done"] is True
    assert last["done_reason"] == "stop"
    assert last["message"]["content"] == ""
    assert last["eval_count"] > 0


async def test_generate_streams_pieces_and_ends_with_done(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    text = "Because of the way air scatters sunlight."
    standin.answer(CHAT_MODEL, text)
    request = {"model": CHAT_MODEL, "prompt": "Why is the sky blue?", "stream": True}
    lines = lines_of(await client.post("/api/generate", json=request))
    assert "".join(line["response"] for line in lines) == text
    assert [line["done"] for line in lines] == [False] * (len(lines) - 1) + [True]


async def test_it_streams_unless_told_not_to_as_ollama_does(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/chat", json={"model": CHAT_MODEL, "messages": QUESTION})
    assert response.headers["content-type"] == "application/x-ndjson"
    assert lines_of(response)[-1]["done"] is True


# --- Slow, failing, hanging (ARCHITECTURE.md 4.8) ----------------------------------------


async def test_a_slow_reply_takes_at_least_its_delay(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.slow(CHAT_MODEL, 0.3, "sorry to keep you")
    started = time.monotonic()
    text = await chat_text(client)
    assert time.monotonic() - started >= 0.3
    assert text == "sorry to keep you"
    assert await chat_text(client) == DEFAULT_ANSWER  # only the scripted reply was slow


async def test_a_scripted_failure_gives_the_status_and_an_error_body(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.fail(CHAT_MODEL, 500)
    response = await chat(client)
    assert response.status_code == 500
    assert isinstance(response.json()["error"], str)
    assert (await chat(client)).status_code == 200  # the next request is answered again


async def test_a_failure_is_not_streamed(standin: StandIn, client: httpx.AsyncClient) -> None:
    standin.fail(CHAT_MODEL, 503, "overloaded")
    response = await chat(client, stream=True)
    assert response.status_code == 503
    assert response.json() == {"error": "overloaded"}


async def test_a_hanging_reply_outlasts_the_clients_patience(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.hang(CHAT_MODEL)
    with pytest.raises(httpx.ReadTimeout):
        await client.post(
            "/api/chat",
            json={"model": CHAT_MODEL, "messages": QUESTION, "stream": False},
            timeout=0.3,
        )
    # The request still arrived, and other requests are answered meanwhile.
    assert len(standin.requests) == 1
    assert await chat_text(client) == DEFAULT_ANSWER


def test_a_hanging_reply_cannot_hold_up_the_test_run_for_long() -> None:
    # Long enough to be "never" to an app that keeps its time limit, short enough that an
    # app which forgets it fails its test within the minute.
    assert 10 <= server.HANG_SECONDS <= 30


async def test_a_client_with_no_time_limit_is_released_when_the_hang_ends(
    standin: StandIn, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "HANG_SECONDS", 0.3)
    standin.hang(CHAT_MODEL)
    started = time.monotonic()
    response = await client.post(
        "/api/chat",
        json={"model": CHAT_MODEL, "messages": QUESTION, "stream": False},
        timeout=None,
    )
    assert time.monotonic() - started >= 0.3
    assert response.status_code == 200
    assert response.json()["message"]["content"] == ""


async def test_an_unknown_model_is_not_found_as_in_ollama(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    response = await chat(client, model="no-such-model")
    assert response.status_code == 404
    assert "no-such-model" in response.json()["error"]
    assert [request.model for request in standin.requests] == ["no-such-model"]


async def test_a_request_without_a_model_is_refused(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    assert (await client.post("/api/chat", json={"messages": QUESTION})).status_code == 400
    assert (await client.post("/api/chat", content=b"not json")).status_code == 400
    assert standin.requests == []


# --- Scripting a model the stand-in does not have -----------------------------------------

MISSPELT = "llama-guard3"  # the safety model is "llama-guard3:1b"


@pytest.mark.parametrize(
    "script",
    [
        lambda standin: standin.answer(MISSPELT, "never used"),
        lambda standin: standin.slow(MISSPELT, 0.1),
        lambda standin: standin.fail(MISSPELT, 500),
        lambda standin: standin.hang(MISSPELT),
        lambda standin: standin.safety_safe(MISSPELT),
        lambda standin: standin.safety_unsafe(MISSPELT, "S11"),
        lambda standin: standin.set_default(MISSPELT, "never used"),
    ],
    ids=["answer", "slow", "fail", "hang", "safety_safe", "safety_unsafe", "set_default"],
)
def test_scripting_a_model_the_stand_in_does_not_have_is_an_error_at_once(
    script: Callable[[StandIn], None],
) -> None:
    standin = StandIn()  # not started: the mistake is found before any request is made
    with pytest.raises(ValueError) as refusal:
        script(standin)
    assert str(refusal.value) == (
        "the stand-in has no model named 'llama-guard3'; "
        f"its models are: {CHAT_MODEL}, {SAFETY_MODEL}"
    )
    assert MISSPELT not in standin.defaults


async def test_a_model_added_by_the_test_can_be_scripted(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.models.append("another-model")
    standin.answer("another-model", "from the added model")
    assert await chat_text(client, "another-model") == "from the added model"


def test_a_model_the_test_has_removed_cannot_be_scripted() -> None:
    standin = StandIn()
    standin.models.remove(SAFETY_MODEL)  # as when the safety model is not installed
    with pytest.raises(ValueError, match="has no model named"):
        standin.safety_unsafe(SAFETY_MODEL, "S11")


# --- The safety model (ARCHITECTURE.md 6.4, L2) ------------------------------------------


async def test_the_safety_model_says_safe_by_default(client: httpx.AsyncClient) -> None:
    assert await chat_text(client, SAFETY_MODEL) == "safe"


async def test_safety_replies_are_worded_as_llama_guard_words_them(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.safety_unsafe(SAFETY_MODEL, "S11")
    standin.safety_safe(SAFETY_MODEL)
    standin.safety_unsafe(SAFETY_MODEL, "S4")
    assert await chat_text(client, SAFETY_MODEL) == "unsafe\nS11"
    assert await chat_text(client, SAFETY_MODEL) == "safe"
    assert await chat_text(client, SAFETY_MODEL) == "unsafe\nS4"


async def test_the_safety_model_can_be_failed_on_its_own(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.fail(SAFETY_MODEL, 500)
    assert (await chat(client, SAFETY_MODEL)).status_code == 500
    assert (await chat(client, CHAT_MODEL)).status_code == 200


# --- What the model was shown ------------------------------------------------------------


async def test_a_chat_request_is_recorded_with_its_options(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    messages = [
        {"role": "system", "content": "You help children."},
        {"role": "user", "content": "Why is the sky blue?"},
    ]
    options = {"temperature": 0.3, "num_predict": 200, "num_ctx": 4096, "num_gpu": 0}
    before = datetime.now(UTC)
    await client.post(
        "/api/chat",
        json={
            "model": CHAT_MODEL,
            "messages": messages,
            "options": options,
            "keep_alive": -1,
            "stream": False,
        },
    )
    assert len(standin.requests) == 1
    recorded = standin.requests[0]
    assert recorded.endpoint == "chat"
    assert recorded.model == CHAT_MODEL
    assert recorded.messages == messages
    assert recorded.prompt is None
    assert recorded.options == options
    assert recorded.keep_alive == -1
    assert recorded.stream is False
    assert before <= recorded.received_at <= before + timedelta(seconds=5)


async def test_a_generate_request_is_recorded_with_prompt_and_system(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    await client.post(
        "/api/generate",
        json={
            "model": SAFETY_MODEL,
            "prompt": "Is this safe?",
            "system": "You are a classifier.",
            "options": {"num_gpu": 0},
            "stream": False,
        },
    )
    recorded = standin.requests[0]
    assert recorded.endpoint == "generate"
    assert recorded.prompt == "Is this safe?"
    assert recorded.system == "You are a classifier."
    assert recorded.messages is None
    assert recorded.options == {"num_gpu": 0}


async def test_requests_are_kept_in_order_and_by_model(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    await chat(client, SAFETY_MODEL)
    await chat(client, CHAT_MODEL)
    await chat(client, SAFETY_MODEL)
    assert [request.model for request in standin.requests] == [
        SAFETY_MODEL,
        CHAT_MODEL,
        SAFETY_MODEL,
    ]
    assert len(standin.requests_for(SAFETY_MODEL)) == 2
    assert len(standin.requests_for(CHAT_MODEL)) == 1
    assert standin.requests_for("no-such-model") == []


async def test_failed_requests_are_recorded_too(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.fail(CHAT_MODEL, 500)
    await chat(client)
    assert len(standin.requests_for(CHAT_MODEL)) == 1


async def test_a_load_request_is_recorded_and_uses_up_no_reply(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.answer(CHAT_MODEL, "kept for the real question")
    response = await client.post("/api/generate", json={"model": CHAT_MODEL, "keep_alive": -1})
    assert response.json()["done_reason"] == "load"
    assert response.json()["response"] == ""
    assert standin.requests[0].is_load_request
    assert standin.requests[0].keep_alive == -1
    assert await chat_text(client) == "kept for the real question"


async def test_a_load_request_makes_the_model_loaded(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.loaded = [SAFETY_MODEL]
    await client.post("/api/chat", json={"model": CHAT_MODEL, "messages": []})
    await client.post("/api/chat", json={"model": CHAT_MODEL, "messages": []})
    loaded = (await client.get("/api/ps")).json()["models"]
    assert [model["name"] for model in loaded] == [SAFETY_MODEL, CHAT_MODEL]


# --- Being down, and coming back (ARCHITECTURE.md 4.8) -----------------------------------


async def test_stop_refuses_connections_and_start_brings_it_back(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    address = standin.base_url
    assert await chat_text(client) == DEFAULT_ANSWER

    standin.stop()
    assert not standin.running
    with pytest.raises(httpx.ConnectError):
        await chat(client)

    standin.start()
    assert standin.running
    assert standin.base_url == address
    assert await chat_text(client) == DEFAULT_ANSWER


async def test_scripts_and_records_survive_a_stop_and_start(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.answer(CHAT_MODEL, "after the restart")
    await chat(client, SAFETY_MODEL)
    standin.stop()
    standin.start()
    assert await chat_text(client) == "after the restart"
    assert len(standin.requests) == 2


async def test_reset_forgets_a_tests_doings_and_releases_its_waiting_replies(
    standin: StandIn, client: httpx.AsyncClient
) -> None:
    standin.answer(CHAT_MODEL, "scripted")
    standin.models = [CHAT_MODEL]
    standin.loaded = []
    standin.set_default(CHAT_MODEL, "another default")
    standin.hang(CHAT_MODEL)
    await chat(client)  # uses "scripted"
    hanging = asyncio.create_task(chat(client))  # takes the hang
    await asyncio.sleep(0.1)
    standin.reset()
    async with asyncio.timeout(2):
        assert (await hanging).status_code == 503  # released, as when the server stops
    assert standin.requests == []
    assert (standin.models, standin.loaded) == (
        [CHAT_MODEL, SAFETY_MODEL],
        [CHAT_MODEL, SAFETY_MODEL],
    )
    assert await chat_text(client) == DEFAULT_ANSWER
    assert standin.running


def test_stop_leaves_no_thread_and_no_open_port() -> None:
    server = StandIn()
    server.start()
    assert server.port is not None
    port = server.port
    threads_before = set(threading.enumerate())
    server.stop()
    assert set(threading.enumerate()) < threads_before  # the server's thread is gone
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=1.0)


def test_stop_does_not_wait_for_a_hanging_reply() -> None:
    server = StandIn()
    server.start()
    try:
        server.hang(CHAT_MODEL)
        request = {"model": CHAT_MODEL, "messages": QUESTION, "stream": False}
        with pytest.raises(httpx.ReadTimeout):
            httpx.post(f"{server.base_url}/api/chat", json=request, timeout=0.2)
    finally:
        threads_before = set(threading.enumerate())
        started = time.monotonic()
        server.stop()
    assert time.monotonic() - started < 2.0
    assert set(threading.enumerate()) < threads_before  # the server's thread is gone


def test_stop_releases_a_client_that_is_still_waiting() -> None:
    server = StandIn()
    server.start()
    server.hang(CHAT_MODEL)
    statuses: list[int] = []

    def ask() -> None:
        request = {"model": CHAT_MODEL, "messages": QUESTION, "stream": False}
        statuses.append(httpx.post(f"{server.base_url}/api/chat", json=request).status_code)

    asking = threading.Thread(target=ask)
    asking.start()
    deadline = time.monotonic() + 5.0
    while not server.requests and time.monotonic() < deadline:  # until the request arrives
        time.sleep(0.01)
    server.stop()
    asking.join(timeout=5.0)
    assert statuses == [503]


def test_starting_is_fast_and_starting_twice_is_an_error() -> None:
    server = StandIn()
    started = time.monotonic()
    server.start()
    try:
        assert time.monotonic() - started < 1.0
        with pytest.raises(RuntimeError):
            server.start()
    finally:
        server.stop()
    server.stop()  # stopping a stopped stand-in is harmless


def test_base_url_is_not_known_before_the_first_start() -> None:
    with pytest.raises(RuntimeError):
        _ = StandIn().base_url
