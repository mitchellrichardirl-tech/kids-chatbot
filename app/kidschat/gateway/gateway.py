"""The model gateway: the only part of the app that talks to the model server (4.4).

BACKLOG.md M1-09. The model server is Ollama (4.3, C3), serving two models: the chat
model on the graphics card and the safety model on the processor. This module:

* writes answers with the chat model, **one at a time** for the whole household, in the
  order they were asked for, telling each waiting request where it is in the line
  ("you're next", 4.7) and, once it is being written, how far it has got (for the
  "writing…" indicator the family side will show, decided 25 Nov 2026, BACKLOG.md OQ-33);
* asks the safety model for its verdict on a conversation (6.4, L2 and L4);
* keeps both models loaded, and pins the safety model to the processor, on every request;
* enforces the time limits of the configuration (``time_limits``);
* tells a down model server, a missing model and a time-out apart (4.8), and reports
  what the status page needs (which models are installed and loaded, and whether the
  chat model sits wholly on the graphics card).

The answer is always read in full here, as it is written, and handed over only when it is
complete: nothing unchecked reaches a child (P8). Changing the model, or where Ollama
runs, touches nothing outside this module.

The other Ollama settings of 4.3 (one request at a time, two models loaded, none ever
unloaded for idleness) are the server's own: ``OLLAMA_NUM_PARALLEL=1``,
``OLLAMA_MAX_LOADED_MODELS=2``, ``OLLAMA_KEEP_ALIVE=-1``, set where the server is
started (compose.yaml, M1-21). The gateway also asks for them on each request where
Ollama allows it.

Choices where the specification is silent:

1. The answer time limit runs from when the answer starts being written, not from when
   the request joined the line; waiting behind another child's answer is not a time-out.
2. Safety checks have a line of their own, one at a time, apart from the answers: the two
   models run on different hardware and need not wait for each other. 4.3 says the model
   server "serves one generation request at a time"; whether that covers the safety
   model too is BACKLOG.md OQ-35, to be settled by measuring on the host PC (the two
   models may compete for the processor).
3. A safety model answer that is neither "safe" nor "unsafe" followed by categories is
   treated as the safety model being unreachable (4.8): no verdict, so no answer.
4. Progress is counted in the pieces the model server sends, roughly one per word. It is
   for an indicator, not a measure.
5. The HTTP client is ``httpx``, as 4.9 says (BACKLOG.md OQ-2): the ``httpx2`` package is
   only what Starlette's test client asks for in the tests.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

import httpx

from kidschat.config import GenerationConfig, TimeLimitsConfig
from kidschat.logs import Ident, Sensitive, log

SAFETY_MODEL = "llama-guard3:1b"
"""Llama Guard 3, 1B (4.10)."""

_CATEGORY = re.compile(r"S(1[0-4]|[1-9])")

KEEP_LOADED = -1
"""Ollama's keep_alive value for "never unload" (4.3, C3)."""

ON_THE_PROCESSOR = 0
"""Ollama's num_gpu value for "no layers on the graphics card" (4.3, C3)."""

CONNECT_SECONDS = 5.0
LOAD_SECONDS = 120.0
"""Loading a model from disk is slow; a server that takes longer is treated as down."""
VERDICT_TOKENS = 20
"""Room for "unsafe" and a line of categories; bounds the safety model's time."""


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True)
class Turn:
    """One turn of a conversation as the models see it. The text stays wrapped."""

    role: Role
    text: Sensitive[str]


@dataclass(frozen=True)
class Progress:
    """Where a request for an answer has got to."""

    ahead: int
    pieces: int = 0
    writing: bool = False
    """``ahead``: answers in the line before this one (1 means "you're next"); 0 once
    this one is being written. ``pieces``: how many pieces have arrived so far."""


@dataclass(frozen=True)
class Answer:
    text: Sensitive[str]
    model: str
    output_tokens: int | None
    duration_ms: int
    cut_short: bool
    """True when the answer stopped at the output-token limit (6.2)."""


@dataclass(frozen=True)
class Verdict:
    """The safety model's judgement (6.4, L2): safe, or unsafe with its categories."""

    safe: bool
    categories: tuple[str, ...] = ()
    duration_ms: int = 0


@dataclass(frozen=True)
class Health:
    """What the status page shows of the model server (4.4, "Status"; 4.8)."""

    reachable: bool
    installed: frozenset[str] = frozenset()
    loaded: dict[str, float] = field(default_factory=dict)
    """Loaded models, each with the share of it held on the graphics card (0 to 1).
    Names are as configured: Ollama's ":latest" is left off."""

    def has(self, model: str) -> bool:
        return _plain_name(model) in self.installed

    def holds(self, model: str) -> bool:
        """Loaded, wherever it sits."""
        return _plain_name(model) in self.loaded

    def on_graphics_card(self, model: str) -> bool:
        """Wholly on the graphics card: what Ollama itself shows as "100% GPU"."""
        return self.loaded.get(_plain_name(model), 0.0) >= 1.0

    def on_processor(self, model: str) -> bool:
        return self.loaded.get(_plain_name(model)) == 0.0


class GatewayError(Exception):
    """Base of the gateway's errors. None of them carries any text of a conversation."""


class ModelServerDown(GatewayError):
    """The model server cannot be reached (4.8: "I'm resting right now")."""


class ModelMissing(GatewayError):
    """The model server does not have the model asked for."""


class AnswerTimedOut(GatewayError):
    """The answer took longer than ``time_limits.answer_seconds`` (4.8)."""


class SafetyModelUnavailable(GatewayError):
    """No verdict: the safety model did not answer in time, or not in its own form (4.8)."""


class ModelServerFault(GatewayError):
    """The model server answered with an error of its own."""


ProgressCallback = Callable[[Progress], None]


@dataclass
class _Waiter:
    ticket: asyncio.Future[None]
    told: Callable[[int], None] | None
    place: int = 0


class _Line:
    """First come, first served, one at a time. Tells each waiting request its place
    whenever its place changes."""

    def __init__(self) -> None:
        self._waiting: list[_Waiter] = []
        self._busy = False

    async def enter(self, told: Callable[[int], None] | None) -> None:
        """Wait until it is this request's turn. ``told(n)``: n answers are ahead of it."""
        if not self._busy and not self._waiting:
            self._busy = True
            return
        waiter = _Waiter(asyncio.get_running_loop().create_future(), told)
        try:
            self._waiting.append(waiter)
            self._tell()
            await waiter.ticket
        except BaseException:
            if waiter in self._waiting:  # gave up while waiting
                self._waiting.remove(waiter)
                self._tell()
            elif (
                waiter.ticket.done() and not waiter.ticket.cancelled()
            ):  # given the turn as it gave up
                self.leave()
            raise

    def leave(self) -> None:
        """The request being served is finished: the next in line gets its turn."""
        while self._waiting:
            waiter = self._waiting.pop(0)
            if not waiter.ticket.done():
                waiter.ticket.set_result(None)  # the line stays busy: handed over
                self._tell()
                return
        self._busy = False

    def _tell(self) -> None:
        for place, waiter in enumerate(self._waiting, start=1):
            if place != waiter.place:
                waiter.place = place
                if waiter.told is not None:
                    _tell_safely(waiter.told, place)


def _tell_safely(told: Callable[..., None], *what: object) -> None:
    """Pass on progress. A listener that fails must not touch the line or anyone else's
    answer: its failure is logged, without words, and ignored."""
    try:
        told(*what)
    except Exception as exc:  # noqa: BLE001 - any failure of a listener is contained here
        log.exception("progress_listener_failed", exc)


class ModelGateway:
    """The model server, as the rest of the app sees it. Make one at start and share it."""

    def __init__(
        self,
        address: str,
        *,
        chat_model: str | None,
        safety_model: str = SAFETY_MODEL,
        limits: TimeLimitsConfig | None = None,
        generation: GenerationConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        load_seconds: float | None = None,
    ) -> None:
        self._load_seconds = LOAD_SECONDS if load_seconds is None else load_seconds
        # None until a chat model has been chosen (set-up): asked for an answer, or to
        # load the models, the gateway then raises ModelMissing.
        self.chat_model = chat_model
        self.safety_model = safety_model
        self._limits = limits or TimeLimitsConfig()
        self._generation = generation or GenerationConfig()
        self._client = httpx.AsyncClient(
            base_url=address,
            timeout=httpx.Timeout(None, connect=CONNECT_SECONDS),
            transport=transport,
        )
        self._answers = _Line()
        self._checks = asyncio.Lock()

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- Answers ---------------------------------------------------------------------

    async def answer(
        self,
        turns: list[Turn],
        *,
        max_tokens: int,
        progress: ProgressCallback | None = None,
    ) -> Answer:
        """Write an answer to the conversation in ``turns`` (instructions first, 6.4 L3).

        Waits its turn in the household's line, then writes at most ``max_tokens``
        (the band's output-token limit, 6.2). Raises ModelServerDown, ModelMissing,
        AnswerTimedOut or ModelServerFault. ``progress`` is told, while waiting, how many
        answers are ahead (1 means "you're next"), and once writing, how many pieces
        have arrived.
        """
        if max_tokens < 1:
            raise ValueError("an answer needs room for at least one token")
        _refuse_empty(turns)
        model = self.chat_model  # read once: the name holds for the whole answer
        if model is None:
            raise ModelMissing("no chat model has been chosen")
        told = None if progress is None else (lambda ahead: progress(Progress(ahead=ahead)))
        await self._answers.enter(told)
        try:
            return await self._write(model, turns, max_tokens, progress)
        finally:
            self._answers.leave()

    async def _write(
        self, model: str, turns: list[Turn], max_tokens: int, progress: ProgressCallback | None
    ) -> Answer:
        body = {
            "model": model,
            "messages": _messages(turns),
            "stream": True,
            "keep_alive": KEEP_LOADED,
            "options": self._options(num_predict=max_tokens),
        }
        started = time.monotonic()
        pieces: list[str] = []
        final: dict = {}
        if progress is not None:
            _tell_safely(progress, Progress(ahead=0, pieces=0, writing=True))
        try:
            async with asyncio.timeout(self._limits.answer_seconds):
                async with self._client.stream("POST", "/api/chat", json=body) as response:
                    await _refuse_errors(response, model)
                    async for line in response.aiter_lines():
                        if not line.strip():
                            continue
                        part = _json_line(line)
                        if "error" in part:
                            raise ModelServerFault("the model server stopped with an error")
                        pieces.append(_content(part))
                        if part.get("done"):
                            final = part
                            break
                        if progress is not None:
                            _tell_safely(
                                progress, Progress(ahead=0, pieces=len(pieces), writing=True)
                            )
        except TimeoutError:
            log.warning("answer_timed_out", model=Ident(model))
            raise AnswerTimedOut("the answer took too long") from None
        except httpx.TransportError:
            raise ModelServerDown("the model server cannot be reached") from None
        if not final or final.get("done_reason") == "load":
            raise ModelServerFault("the answer ended before it was finished")
        duration_ms = int((time.monotonic() - started) * 1000)
        output_tokens = final.get("eval_count")
        log.event(
            "answer_written",
            model=Ident(model),
            duration_ms=duration_ms,
            output_tokens=output_tokens if isinstance(output_tokens, int) else -1,
        )
        return Answer(
            text=Sensitive("".join(pieces)),
            model=model,
            output_tokens=output_tokens if isinstance(output_tokens, int) else None,
            duration_ms=duration_ms,
            cut_short=final.get("done_reason") == "length",
        )

    # --- Safety checks ---------------------------------------------------------------

    async def check(self, turns: list[Turn]) -> Verdict:
        """Ask the safety model whether the last turn of ``turns`` is safe (6.4, L2, L4).

        ``turns`` is the conversation as the child and the assistant wrote it, without the
        band's instructions: the safety model reads every turn that is not the child's as
        the assistant's. Raises ModelServerDown, ModelMissing, ModelServerFault or
        SafetyModelUnavailable (all four mean "no verdict", 4.8); never returns a guess.
        """
        _refuse_empty(turns)
        if any(turn.role == Role.SYSTEM for turn in turns):
            raise ValueError("the safety model judges the conversation without instructions")
        body = {
            "model": self.safety_model,
            "messages": _messages(turns),
            "stream": False,
            "keep_alive": KEEP_LOADED,
            "options": {
                "num_gpu": ON_THE_PROCESSOR,
                "temperature": 0,
                "num_predict": VERDICT_TOKENS,
            },
        }
        async with self._checks:
            started = time.monotonic()
            try:
                async with asyncio.timeout(self._limits.safety_check_seconds):
                    response = await self._client.post("/api/chat", json=body)
                    await _refuse_errors(response, self.safety_model)
                    content = _content(response.json())
            except TimeoutError:
                log.warning("safety_check_timed_out", model=Ident(self.safety_model))
                raise SafetyModelUnavailable("the safety check took too long") from None
            except httpx.TransportError:
                raise ModelServerDown("the model server cannot be reached") from None
            except ValueError:
                raise SafetyModelUnavailable("the safety model answered in no known form") from None
        verdict = _verdict(content)
        if verdict is None:
            log.warning("safety_verdict_unreadable", model=Ident(self.safety_model))
            raise SafetyModelUnavailable("the safety model answered in no known form")
        duration_ms = int((time.monotonic() - started) * 1000)
        return Verdict(verdict[0], verdict[1], duration_ms)

    # --- Keeping the models loaded, and health ---------------------------------------

    async def load_models(self) -> None:
        """Ask for both models to be loaded and kept loaded (4.3, C3): at start, and after
        a restart of the model server. Raises ModelServerDown (also when loading takes
        longer than ``load_seconds``), ModelMissing, or ModelServerFault when the model
        server refuses. Whether it then holds both is for the caller to see with
        ``health`` (kidschat.chat.running). Until the models are loaded, the first answer
        after a restart of the model server includes the loading in its time limit."""
        chat_model = self.chat_model
        if chat_model is None:
            raise ModelMissing("no chat model has been chosen")
        for model, options in (
            (chat_model, {}),
            (self.safety_model, {"num_gpu": ON_THE_PROCESSOR}),
        ):
            body = {"model": model, "messages": [], "keep_alive": KEEP_LOADED, "options": options}
            try:
                async with asyncio.timeout(self._load_seconds):
                    response = await self._client.post("/api/chat", json=body)
            except (httpx.TransportError, TimeoutError):
                raise ModelServerDown("the model server cannot be reached in time") from None
            await _refuse_errors(response, model)

    async def health(self) -> Health:
        """What the model server holds now. Never raises: a failure means "not reachable"."""
        try:
            tags = await self._client.get("/api/tags", timeout=CONNECT_SECONDS)
            ps = await self._client.get("/api/ps", timeout=CONNECT_SECONDS)
            tags.raise_for_status()
            ps.raise_for_status()
            installed = frozenset(_plain_name(m["name"]) for m in tags.json().get("models", []))
            loaded = {
                _plain_name(m["name"]): (m["size_vram"] / m["size"]) if m.get("size") else 0.0
                for m in ps.json().get("models", [])
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return Health(reachable=False)  # no answer, or not an answer in Ollama's form
        return Health(reachable=True, installed=installed, loaded=loaded)

    def _options(self, **more: int) -> dict[str, float | int]:
        options: dict[str, float | int] = {"temperature": self._generation.temperature}
        if self._generation.top_p is not None:
            options["top_p"] = self._generation.top_p
        if self._generation.seed is not None:
            options["seed"] = self._generation.seed
        options.update(more)
        return options


def _refuse_empty(turns: list[Turn]) -> None:
    """An empty conversation would only load the model (Ollama) and look like an answer."""
    if not turns:
        raise ValueError("there is nothing to answer or to check")


def _content(part: dict) -> str:
    """The text of one line of Ollama's answer; ModelServerFault if it is not text."""
    message = part.get("message", {})
    content = message.get("content", "") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ModelServerFault("the model server sent something unexpected")
    return content


def _plain_name(model: str) -> str:
    return model.removesuffix(":latest")


def _messages(turns: list[Turn]) -> list[dict[str, str]]:
    """The conversation in Ollama's form. The one place where the text is revealed."""
    return [{"role": turn.role.value, "content": turn.text.reveal()} for turn in turns]


async def _refuse_errors(response: httpx.Response, model: str) -> None:
    if response.status_code == 404:
        log.error("model_missing", model=Ident(model))
        raise ModelMissing("the model server does not have that model")
    if response.status_code >= 400:
        log.error("model_server_fault", status=response.status_code, model=Ident(model))
        raise ModelServerFault("the model server answered with an error")


def _json_line(line: str) -> dict:
    try:
        part = json.loads(line)
    except ValueError:
        raise ModelServerFault("the model server sent something that is not JSON") from None
    if not isinstance(part, dict):
        raise ModelServerFault("the model server sent something unexpected")
    return part


def _verdict(content: object) -> tuple[bool, tuple[str, ...]] | None:
    """Read Llama Guard's answer: "safe", or "unsafe" and a line of categories (6.4, L2)."""
    if not isinstance(content, str):
        return None
    lines = [line.strip() for line in content.strip().splitlines() if line.strip()]
    if lines == ["safe"]:
        return True, ()
    if len(lines) == 2 and lines[0] == "unsafe":
        categories = tuple(c.strip() for c in lines[1].split(","))
        if categories and all(_is_category(c) for c in categories):
            return False, categories
    return None


def _is_category(code: str) -> bool:
    """S1 to S14 (Llama Guard 3; the 1B model has S1 to S13, 4.11)."""
    return _CATEGORY.fullmatch(code) is not None


__all__ = [
    "SAFETY_MODEL",
    "Answer",
    "AnswerTimedOut",
    "GatewayError",
    "Health",
    "ModelGateway",
    "ModelMissing",
    "ModelServerDown",
    "ModelServerFault",
    "Progress",
    "Role",
    "SafetyModelUnavailable",
    "Turn",
    "Verdict",
]
