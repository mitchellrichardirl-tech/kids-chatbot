"""Level B: the model gateway against the stand-in model server (ARCHITECTURE.md 4.3 C3,
4.4, 4.8, 6.4) — BACKLOG.md M1-09.

The stand-in imitates Ollama's answers (tests/standin/README.md). A few cases the stand-in
does not imitate (an answer cut at the token limit, a broken stream, a model partly on the
processor) use httpx's own mock transport instead. Every text here is made up.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from kidschat.config import GenerationConfig, TimeLimitsConfig
from kidschat.gateway.gateway import (
    SAFETY_MODEL,
    AnswerTimedOut,
    ModelGateway,
    ModelMissing,
    ModelServerDown,
    ModelServerFault,
    Progress,
    Role,
    SafetyModelUnavailable,
    Turn,
)
from kidschat.logs import Sensitive, capture
from tests.standin import CHAT_MODEL, StandIn

pytestmark = pytest.mark.integration

QUESTION = [
    Turn(Role.SYSTEM, Sensitive("You are a helpful program for a child of 10.")),
    Turn(Role.USER, Sensitive("TAGGED why is the sky blue?")),
]
CONVERSATION = QUESTION[1:]  # what the safety model judges: no instructions


def gateway_for(standin: StandIn, **limits: int) -> ModelGateway:
    return ModelGateway(standin.base_url, chat_model=CHAT_MODEL, limits=TimeLimitsConfig(**limits))


@pytest.fixture
async def gateway(standin: StandIn) -> AsyncIterator[ModelGateway]:
    made = gateway_for(standin, answer_seconds=5, safety_check_seconds=5)
    yield made
    await made.aclose()


# --- Answers ---------------------------------------------------------------------------------


async def test_an_answer_is_written_whole_and_handed_over_wrapped(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.answer(CHAT_MODEL, "Because sunlight bounces off the air, and blue bounces most.")
    answer = await gateway.answer(QUESTION, max_tokens=200)
    assert answer.text.reveal() == "Because sunlight bounces off the air, and blue bounces most."
    assert str(answer.text) == "[sensitive]"
    assert (answer.model, answer.output_tokens, answer.cut_short) == (CHAT_MODEL, 10, False)
    assert answer.duration_ms >= 0


async def test_the_request_carries_the_settings_of_4_3_and_the_configuration(
    standin: StandIn,
) -> None:
    gateway = ModelGateway(
        standin.base_url,
        chat_model=CHAT_MODEL,
        generation=GenerationConfig(temperature=0.2, top_p=0.9, seed=7),
    )
    await gateway.answer(QUESTION, max_tokens=180)
    await gateway.aclose()
    [request] = standin.requests_for(CHAT_MODEL)
    assert request.messages == [
        {"role": "system", "content": "You are a helpful program for a child of 10."},
        {"role": "user", "content": "TAGGED why is the sky blue?"},
    ]
    assert (request.stream, request.keep_alive) == (True, -1)
    assert request.options == {"temperature": 0.2, "top_p": 0.9, "seed": 7, "num_predict": 180}
    assert "num_gpu" not in request.options  # the chat model goes on the graphics card


async def test_without_top_p_or_seed_the_servers_own_defaults_stay(
    standin: StandIn, gateway: ModelGateway
) -> None:
    await gateway.answer(QUESTION, max_tokens=50)
    assert standin.requests_for(CHAT_MODEL)[0].options == {"temperature": 0.3, "num_predict": 50}


async def test_progress_is_told_as_the_answer_is_written(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.answer(CHAT_MODEL, "x" * 40)  # the stand-in sends it in 5 pieces
    seen: list[Progress] = []
    await gateway.answer(QUESTION, max_tokens=50, progress=seen.append)
    assert seen[0] == Progress(ahead=0, pieces=0, writing=True)
    assert [p.pieces for p in seen] == [0, 1, 2, 3, 4, 5]
    assert all(p.writing and p.ahead == 0 for p in seen)


async def test_an_answer_needs_room_for_a_token(gateway: ModelGateway) -> None:
    with pytest.raises(ValueError):
        await gateway.answer(QUESTION, max_tokens=0)


# --- One at a time (4.3 C3, 4.4) ---------------------------------------------------------------


async def test_answers_are_written_one_at_a_time_in_order(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.slow(CHAT_MODEL, 0.4, "first")
    standin.answer(CHAT_MODEL, "second")
    standin.answer(CHAT_MODEL, "third")
    told: dict[str, list[int]] = {"second": [], "third": []}

    def listener(name: str) -> Callable[[Progress], None]:
        return lambda p: None if p.writing else told[name].append(p.ahead)

    first = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(
        gateway.answer(QUESTION, max_tokens=10, progress=listener("second"))
    )
    await asyncio.sleep(0.05)
    third = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10, progress=listener("third")))
    texts = [a.text.reveal() for a in await asyncio.gather(first, second, third)]
    assert texts == ["first", "second", "third"]
    # "You're next" (1 ahead) for the second; the third moves up as the line moves.
    assert told == {"second": [1], "third": [2, 1]}
    # The stand-in answers side by side; the gateway did not let it.
    starts = [r.received_at for r in standin.requests_for(CHAT_MODEL)]
    assert (starts[1] - starts[0]).total_seconds() >= 0.35


async def test_leaving_the_line_moves_those_behind_up(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.slow(CHAT_MODEL, 0.4, "first")
    standin.answer(CHAT_MODEL, "third")
    places: list[int] = []
    first = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.02)
    third = asyncio.create_task(
        gateway.answer(QUESTION, max_tokens=10, progress=lambda p: places.append(p.ahead))
    )
    await asyncio.sleep(0.02)
    second.cancel()
    assert (await first).text.reveal() == "first"
    assert (await third).text.reveal() == "third"
    assert places[:2] == [2, 1]
    assert len(standin.requests_for(CHAT_MODEL)) == 2


async def test_an_answer_given_up_while_being_written_lets_the_next_one_go(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.hang(CHAT_MODEL)
    standin.answer(CHAT_MODEL, "next")
    first = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.05)
    first.cancel()
    started = time.monotonic()
    assert (await second).text.reveal() == "next"
    assert time.monotonic() - started < 2


# --- Time limits (4.8) --------------------------------------------------------------------------


async def test_an_answer_that_takes_too_long_is_stopped_and_the_line_goes_on(
    standin: StandIn,
) -> None:
    gateway = gateway_for(standin, answer_seconds=1)
    standin.hang(CHAT_MODEL)
    standin.answer(CHAT_MODEL, "after the time-out")
    started = time.monotonic()
    with capture() as records, pytest.raises(AnswerTimedOut):
        await gateway.answer(QUESTION, max_tokens=10)
    assert 0.9 < time.monotonic() - started < 3
    assert (await gateway.answer(QUESTION, max_tokens=10)).text.reveal() == "after the time-out"
    await gateway.aclose()
    assert [r["event"] for r in records] == ["answer_timed_out"]


async def test_waiting_in_line_does_not_count_towards_the_time_limit(standin: StandIn) -> None:
    """Choice 1: the limit runs from when the answer starts being written."""
    gateway = gateway_for(standin, answer_seconds=1)
    standin.slow(CHAT_MODEL, 0.7, "first")
    standin.slow(CHAT_MODEL, 0.7, "second")
    standin.answer(CHAT_MODEL, "third")
    first = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.05)
    started = time.monotonic()
    third = await gateway.answer(QUESTION, max_tokens=10)
    assert time.monotonic() - started > 1.2  # it waited longer than the limit
    assert [(await first).text.reveal(), (await second).text.reveal(), third.text.reveal()] == [
        "first",
        "second",
        "third",
    ]
    await gateway.aclose()


# --- The model server down, a model missing, a fault (4.8) ---------------------------------------


async def test_a_down_model_server_is_told_apart(standin: StandIn, gateway: ModelGateway) -> None:
    standin.stop()
    with pytest.raises(ModelServerDown):
        await gateway.answer(QUESTION, max_tokens=10)
    with pytest.raises(ModelServerDown):
        await gateway.check(CONVERSATION)
    with pytest.raises(ModelServerDown):
        await gateway.load_models()
    assert (await gateway.health()).reachable is False
    standin.start()
    assert (await gateway.answer(QUESTION, max_tokens=10)).text.reveal()
    assert (await gateway.health()).reachable is True


async def test_a_missing_model_is_told_apart(standin: StandIn) -> None:
    gateway = ModelGateway(standin.base_url, chat_model="made-up-model:1b")
    with pytest.raises(ModelMissing):
        await gateway.answer(QUESTION, max_tokens=10)
    with pytest.raises(ModelMissing):
        await gateway.load_models()
    await gateway.aclose()


async def test_with_no_chat_model_chosen_nothing_is_asked_of_the_model_server(
    standin: StandIn,
) -> None:
    gateway = ModelGateway(standin.base_url, chat_model=None)
    with pytest.raises(ModelMissing):
        await gateway.answer(QUESTION, max_tokens=10)
    with pytest.raises(ModelMissing):
        await gateway.load_models()
    assert standin.requests == []
    assert (await gateway.health()).reachable
    await gateway.aclose()


async def test_an_error_from_the_model_server_is_a_fault(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.fail(CHAT_MODEL, 500)
    with pytest.raises(ModelServerFault):
        await gateway.answer(QUESTION, max_tokens=10)
    standin.fail(SAFETY_MODEL, 500)
    with pytest.raises(ModelServerFault):
        await gateway.check(CONVERSATION)


# --- The safety model (6.4, L2 and L4) ----------------------------------------------------------


async def test_the_safety_model_says_safe(standin: StandIn, gateway: ModelGateway) -> None:
    verdict = await gateway.check(CONVERSATION)
    assert (verdict.safe, verdict.categories) == (True, ())
    [request] = standin.requests_for(SAFETY_MODEL)
    assert (request.stream, request.keep_alive) == (False, -1)
    assert request.options == {"num_gpu": 0, "temperature": 0, "num_predict": 20}
    assert "num_gpu" in request.options  # pinned to the processor
    assert request.messages[-1] == {"role": "user", "content": "TAGGED why is the sky blue?"}


@pytest.mark.parametrize(
    ("categories", "expected"), [("S11", ("S11",)), ("S1,S10", ("S1", "S10")), ("S4", ("S4",))]
)
async def test_the_safety_model_says_unsafe_with_its_categories(
    categories: str, expected: tuple[str, ...], standin: StandIn, gateway: ModelGateway
) -> None:
    standin.safety_unsafe(SAFETY_MODEL, categories)
    verdict = await gateway.check(CONVERSATION)
    assert (verdict.safe, verdict.categories) == (False, expected)


@pytest.mark.parametrize(
    "said",
    [
        "",
        "maybe",
        "unsafe",
        "unsafe\nS99",
        "unsafe\nS15",
        "unsafe\nS01",
        "unsafe\nS0",
        "unsafe\nS\u00b2",
        "unsafe\nS11\nS2",
        "unsafe\nS1\nand more",
        "unsafe S1",
        "safe\nS1",
        "safe\nunsafe",
        "Safe!",
    ],
)
async def test_an_answer_not_in_the_safety_models_form_is_no_verdict(
    said: str, standin: StandIn, gateway: ModelGateway
) -> None:
    """Choice 3: no verdict, so no answer; never a guess."""
    standin.answer(SAFETY_MODEL, said)
    with pytest.raises(SafetyModelUnavailable):
        await gateway.check(CONVERSATION)


async def test_a_safety_check_that_takes_too_long_is_no_verdict(standin: StandIn) -> None:
    gateway = gateway_for(standin, safety_check_seconds=1)
    standin.hang(SAFETY_MODEL)
    started = time.monotonic()
    with pytest.raises(SafetyModelUnavailable):
        await gateway.check(CONVERSATION)
    assert time.monotonic() - started < 3
    assert (await gateway.check(CONVERSATION)).safe
    await gateway.aclose()


async def test_safety_checks_do_not_wait_for_an_answer_being_written(
    standin: StandIn, gateway: ModelGateway
) -> None:
    """Choice 2: the two models run on different hardware."""
    standin.slow(CHAT_MODEL, 0.8, "slow answer")
    answer = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
    await asyncio.sleep(0.1)
    started = time.monotonic()
    assert (await gateway.check(CONVERSATION)).safe
    assert time.monotonic() - started < 0.5
    assert not answer.done()
    await answer


async def test_safety_checks_go_one_at_a_time(standin: StandIn, gateway: ModelGateway) -> None:
    standin.slow(SAFETY_MODEL, 0.4, "safe")
    standin.safety_safe(SAFETY_MODEL)
    await asyncio.gather(gateway.check(CONVERSATION), gateway.check(CONVERSATION))
    first, second = (r.received_at for r in standin.requests_for(SAFETY_MODEL))
    assert (second - first).total_seconds() >= 0.35


async def test_the_safety_model_is_not_given_the_instructions_or_nothing(
    gateway: ModelGateway,
) -> None:
    with pytest.raises(ValueError):
        await gateway.check(QUESTION)  # it holds the band's instructions as a system turn
    with pytest.raises(ValueError):
        await gateway.check([])
    with pytest.raises(ValueError):
        await gateway.answer([], max_tokens=10)


# --- A listener that fails touches nothing else ----------------------------------------------


async def test_a_progress_listener_that_fails_cannot_block_the_line(
    standin: StandIn, gateway: ModelGateway
) -> None:
    standin.slow(CHAT_MODEL, 0.3, "first")
    standin.answer(CHAT_MODEL, "second")
    standin.answer(CHAT_MODEL, "third")

    def broken(progress: Progress) -> None:
        raise RuntimeError("a listener that fails")

    with capture() as records:
        first = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10, progress=broken))
        await asyncio.sleep(0.02)
        third = asyncio.create_task(gateway.answer(QUESTION, max_tokens=10, progress=broken))
        done = await asyncio.wait_for(asyncio.gather(first, second, third), timeout=5)
    assert [a.text.reveal() for a in done] == ["first", "second", "third"]
    assert {r["event"] for r in records} >= {"progress_listener_failed"}


# --- Keeping both models loaded, and health (4.3 C3, 4.4) ----------------------------------------


async def test_both_models_are_loaded_to_stay(standin: StandIn, gateway: ModelGateway) -> None:
    with capture() as records:
        await gateway.load_models()
    chat, safety = standin.requests_for(CHAT_MODEL), standin.requests_for(SAFETY_MODEL)
    assert [r.is_load_request for r in chat + safety] == [True, True]
    assert (chat[0].keep_alive, safety[0].keep_alive) == (-1, -1)
    assert safety[0].options == {"num_gpu": 0}
    assert records == []  # whether the models are then held is for the caller to look at


async def test_health_says_what_is_installed_and_where_it_sits(
    standin: StandIn, gateway: ModelGateway
) -> None:
    health = await gateway.health()
    assert health.reachable
    assert health.installed == {CHAT_MODEL, SAFETY_MODEL}
    assert health.on_graphics_card(CHAT_MODEL)
    assert health.on_processor(SAFETY_MODEL)
    standin.loaded = [SAFETY_MODEL]
    health = await gateway.health()
    assert not health.on_graphics_card(CHAT_MODEL)


# --- Cases the stand-in does not imitate -------------------------------------------------------


def mocked(
    lines: list[object] | None = None, *, status: int = 200, body: object = None
) -> ModelGateway:
    def handler(request: httpx.Request) -> httpx.Response:
        if body is not None:
            return httpx.Response(status, json=body)
        text = "".join((json.dumps(x) if not isinstance(x, str) else x) + "\n" for x in lines or [])
        return httpx.Response(status, text=text)

    return ModelGateway(
        "http://model-server:11434", chat_model=CHAT_MODEL, transport=httpx.MockTransport(handler)
    )


def piece(text: str) -> dict:
    return {"message": {"role": "assistant", "content": text}, "done": False}


async def test_an_answer_cut_at_the_token_limit_says_so() -> None:
    gateway = mocked(
        [
            piece("Once upon a "),
            piece("time"),
            {"done": True, "done_reason": "length", "eval_count": 3},
        ]
    )
    answer = await gateway.answer(QUESTION, max_tokens=3)
    assert (answer.text.reveal(), answer.cut_short, answer.output_tokens) == (
        "Once upon a time",
        True,
        3,
    )


@pytest.mark.parametrize(
    "lines",
    [
        [piece("Half an answer")],  # the stream ends before "done"
        [piece("Half"), {"error": "model runner stopped"}],
        [piece("Half"), "not json at all"],
        [piece("Half"), ["a", "list"]],
        [piece("Half"), {"error": "runner stopped"}, {"done": True, "eval_count": 1}],
        [{"message": None, "done": False}, {"done": True, "eval_count": 1}],
        [{"message": {"content": None}, "done": False}, {"done": True, "eval_count": 1}],
        [{"done": True, "done_reason": "load"}],  # only loaded the model
    ],
)
async def test_a_broken_answer_is_a_fault_and_nothing_of_it_is_handed_over(lines: list) -> None:
    with pytest.raises(ModelServerFault) as raised:
        await mocked(lines).answer(QUESTION, max_tokens=10)
    assert "Half" not in str(raised.value)


async def test_a_model_partly_on_the_processor_is_seen() -> None:
    """What the parent saw in the trial of 25 Nov 2026: 80% of the model on the card."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": CHAT_MODEL}, {"name": SAFETY_MODEL}]}
            )
        return httpx.Response(200, json={"models": [
            {"name": CHAT_MODEL, "size": 1000, "size_vram": 800},
            {"name": SAFETY_MODEL, "size": 500, "size_vram": 0},
        ]})  # fmt: skip

    gateway = ModelGateway(
        "http://m:1", chat_model=CHAT_MODEL, transport=httpx.MockTransport(handler)
    )
    health = await gateway.health()
    assert health.loaded == {CHAT_MODEL: 0.8, SAFETY_MODEL: 0.0}
    assert not health.on_graphics_card(CHAT_MODEL)
    assert not health.on_processor(CHAT_MODEL)  # partly on each
    assert health.on_processor(SAFETY_MODEL)


async def test_a_model_is_known_with_or_without_latest() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"models": [{"name": "llama3.2:latest", "size": 10, "size_vram": 10}]}
        )

    gateway = ModelGateway(
        "http://m:1", chat_model="llama3.2", transport=httpx.MockTransport(handler)
    )
    health = await gateway.health()
    assert health.has("llama3.2") and health.has("llama3.2:latest")
    assert health.on_graphics_card("llama3.2")


async def test_loading_that_takes_too_long_means_the_server_is_down() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200, json={})

    gateway = ModelGateway(
        "http://m:1",
        chat_model=CHAT_MODEL,
        transport=httpx.MockTransport(handler),
        load_seconds=0.2,
    )
    started = time.monotonic()
    with pytest.raises(ModelServerDown):
        await gateway.load_models()
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("body", [{"models": "not a list"}, ["not", "an", "object"], "text", 7])
async def test_a_strange_answer_from_the_health_questions_means_not_reachable(
    body: object,
) -> None:
    health = await mocked(body=body).health()
    assert health.reachable is False


# --- Nothing of a conversation reaches the log or an error ---------------------------------------


async def test_no_text_reaches_the_log(standin: StandIn, gateway: ModelGateway) -> None:
    standin.answer(CHAT_MODEL, "TAGGED answer text")
    standin.safety_unsafe(SAFETY_MODEL, "S11")
    with capture() as records:
        await gateway.answer(QUESTION, max_tokens=10)
        await gateway.check(CONVERSATION)
        standin.fail(CHAT_MODEL, 500)
        with pytest.raises(ModelServerFault) as raised:
            await gateway.answer(QUESTION, max_tokens=10)
    assert "TAGGED" not in json.dumps(records)
    assert "TAGGED" not in str(raised.value)
    assert [r["event"] for r in records] == ["answer_written", "model_server_fault"]


# --- The line itself, at the awkward moments -----------------------------------------------------


async def test_the_line_survives_a_request_given_up_at_the_moment_of_its_turn() -> None:
    from kidschat.gateway.gateway import _Line

    line = _Line()
    await line.enter(None)  # A is served
    b = asyncio.create_task(line.enter(None))
    c = asyncio.create_task(line.enter(None))
    await asyncio.sleep(0)
    line.leave()  # B is handed the turn...
    b.cancel()  # ...and gives up before it has woken
    with pytest.raises(asyncio.CancelledError):
        await b
    await asyncio.wait_for(c, timeout=1)  # C gets it
    line.leave()
    await asyncio.wait_for(line.enter(None), timeout=1)  # and the line is free again


async def test_the_line_skips_a_request_that_gave_up_before_its_turn_came() -> None:
    from kidschat.gateway.gateway import _Line

    line = _Line()
    await line.enter(None)
    b = asyncio.create_task(line.enter(None))
    await asyncio.sleep(0)
    b.cancel()
    c = asyncio.create_task(line.enter(None))
    with pytest.raises(asyncio.CancelledError):
        await b
    line.leave()
    await asyncio.wait_for(c, timeout=1)


async def test_the_line_skips_a_request_that_gave_up_just_before_the_hand_over() -> None:
    """Given up, but not yet out of the line, when the one being served finishes."""
    from kidschat.gateway.gateway import _Line

    line = _Line()
    await line.enter(None)
    b = asyncio.create_task(line.enter(None))
    c = asyncio.create_task(line.enter(None))
    await asyncio.sleep(0)
    b.cancel()
    line.leave()  # at once: B has not yet had the chance to leave the line itself
    with pytest.raises(asyncio.CancelledError):
        await b
    await asyncio.wait_for(c, timeout=1)
