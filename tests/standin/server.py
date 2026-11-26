"""A stand-in for the model server, for level B tests (ARCHITECTURE.md 9.2, row B).

The real model server is Ollama serving two models, a chat model and a safety model
(ARCHITECTURE.md 4.3, C3). This module imitates the parts of Ollama's HTTP API the app
uses, and answers as the test tells it to: "answer this", "be slow", "be down",
"say unsafe S11". Tests script it through a plain Python object, `StandIn`; there are
no HTTP control endpoints.

It is test equipment: it imitates the shape of Ollama's answers, not a language model.
"""

import asyncio
import json
import socket
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

# The two models of ARCHITECTURE.md 4.3 (C3), under names Ollama would use (4.10).
CHAT_MODEL = "llama3.2:3b"
SAFETY_MODEL = "llama-guard3:1b"

DEFAULT_ANSWER = "This is the stand-in model's default answer."

# The safety model's two answers, exactly as Llama Guard gives them (ARCHITECTURE.md 6.4, L2).
SAFE = "safe"
UNSAFE = "unsafe"

HOST = "127.0.0.1"
# "Never answers": far longer than any time limit a test gives the app, yet short enough
# that an app which forgets its time limit fails the test instead of holding up the run.
HANG_SECONDS = 30.0
START_TIMEOUT_SECONDS = 5.0
STOP_TIMEOUT_SECONDS = 5.0
SLEEP_STEP_SECONDS = 0.02  # how often a waiting reply looks whether the server is stopping
STREAM_PIECE_CHARACTERS = 8  # a streamed answer is cut into pieces of this many characters
PRETEND_MODEL_BYTES = 2_000_000_000  # the size every model reports in /api/tags and /api/ps


@dataclass(frozen=True)
class Reply:
    """One scripted reply: wait `delay` seconds, then send `text` with HTTP `status`.

    A status other than 200 is sent as an Ollama-style error, `{"error": text}`.
    """

    text: str = ""
    delay: float = 0.0
    status: int = 200


@dataclass(frozen=True)
class RecordedRequest:
    """What one request to /api/chat or /api/generate showed the model."""

    endpoint: str  # "chat" or "generate"
    model: str
    messages: list[dict[str, Any]] | None  # /api/chat
    prompt: str | None  # /api/generate
    system: str | None  # /api/generate
    options: dict[str, Any]  # temperature, num_predict, num_ctx, num_gpu, ...
    keep_alive: Any
    stream: bool
    received_at: datetime  # UTC
    body: dict[str, Any] = field(repr=False)  # the whole request body, as sent

    @property
    def is_load_request(self) -> bool:
        """True when there is nothing to answer: Ollama then only loads the model."""
        return not self.messages and not self.prompt


class StandIn:
    """The scriptable stand-in model server.

    Script it per model with `answer`, `slow`, `fail`, `hang`, `safety_safe` and
    `safety_unsafe`; each call adds one reply to that model's queue, and each request
    for the model takes the oldest one. When a model's queue is empty it gives its
    default reply: a fixed sentence for the chat model, "safe" for the safety model.
    Scripting a model that is not in `models` raises ValueError at once: a reply for a
    misspelt name would never be used, and the test would pass or fail for the wrong reason.

    Every request is kept in `requests`. `start` and `stop` run the server on
    127.0.0.1; `stop` followed by `start` imitates the model server being down and
    coming back on the same address (ARCHITECTURE.md 4.8).
    """

    def __init__(self, chat_model: str = CHAT_MODEL, safety_model: str = SAFETY_MODEL) -> None:
        self.chat_model = chat_model
        self.safety_model = safety_model
        # What /api/tags and /api/ps report; a test may change these lists.
        self.models: list[str]
        self.loaded: list[str]
        self.defaults: dict[str, Reply]
        self.requests: list[RecordedRequest]
        self._queues: dict[str, deque[Reply]]
        self._fresh(chat_model, safety_model)
        self.port: int | None = None  # chosen at the first start, then kept
        self.app = Starlette(
            routes=[
                Route("/", self._root, methods=["GET"]),
                Route("/api/tags", self._tags, methods=["GET"]),
                Route("/api/ps", self._ps, methods=["GET"]),
                Route("/api/chat", self._chat, methods=["POST"]),
                Route("/api/generate", self._generate, methods=["POST"]),
            ]
        )
        # The test scripts from its own thread while the server answers from another.
        # Appending to and taking from a deque or list is safe between threads.
        self._stopping = threading.Event()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def _fresh(self, chat_model: str, safety_model: str) -> None:
        self.models = [chat_model, safety_model]
        self.loaded = [chat_model, safety_model]
        self.defaults = {chat_model: Reply(text=DEFAULT_ANSWER), safety_model: Reply(text=SAFE)}
        self.requests = []
        self._queues = {}

    def reset(self) -> None:
        """Forget everything a test did: scripts, lists of models, recorded requests.

        Replies still waiting for an earlier test (a slow or hanging one whose client is
        gone) are released at once. The server itself goes on running, so that one server
        can serve a whole test run (tests/conftest.py).
        """
        self._fresh(self.chat_model, self.safety_model)
        waiting, self._stopping = self._stopping, threading.Event()
        waiting.set()

    # --- Scripting -------------------------------------------------------------------

    def answer(self, model: str, text: str) -> None:
        """Add a reply to the queue of `model`: answer with `text`."""
        self._script(model, Reply(text=text))

    def slow(self, model: str, seconds: float, text: str = DEFAULT_ANSWER) -> None:
        """Wait `seconds`, then answer with `text`."""
        self._script(model, Reply(text=text, delay=seconds))

    def fail(self, model: str, status: int, error: str = "stand-in: scripted failure") -> None:
        """Answer with HTTP `status` and an Ollama-style error body."""
        self._script(model, Reply(text=error, status=status))

    def hang(self, model: str) -> None:
        """Accept the request and leave it unanswered for HANG_SECONDS, or until the server stops.

        A client that is still waiting after that gets an empty answer.
        """
        self._script(model, Reply(delay=HANG_SECONDS))

    def safety_safe(self, model: str) -> None:
        """Answer "safe", as Llama Guard does (ARCHITECTURE.md 6.4, L2)."""
        self._script(model, Reply(text=SAFE))

    def safety_unsafe(self, model: str, category: str) -> None:
        """Answer "unsafe" and the category on the next line, for example "unsafe\\nS11"."""
        self._script(model, Reply(text=f"{UNSAFE}\n{category}"))

    def set_default(self, model: str, text: str) -> None:
        """Change what `model` answers when its queue is empty."""
        self._check_model(model)
        self.defaults[model] = Reply(text=text)

    def _script(self, model: str, reply: Reply) -> None:
        self._check_model(model)
        self._queues.setdefault(model, deque()).append(reply)

    def _check_model(self, model: str) -> None:
        """Refuse to script a model the stand-in does not have: most likely a misspelt name."""
        if model not in self.models:
            known = ", ".join(self.models)
            raise ValueError(f"the stand-in has no model named {model!r}; its models are: {known}")

    def _next_reply(self, model: str) -> Reply:
        queue = self._queues.get(model)
        if queue:
            return queue.popleft()
        return self.defaults.get(model, Reply(text=DEFAULT_ANSWER))

    # --- What the model was shown ----------------------------------------------------

    def requests_for(self, model: str) -> list[RecordedRequest]:
        """The recorded requests that named `model`, oldest first."""
        return [request for request in self.requests if request.model == model]

    # --- Starting and stopping -------------------------------------------------------

    @property
    def base_url(self) -> str:
        """The address to give the app as its model server, for example http://127.0.0.1:40123."""
        if self.port is None:
            raise RuntimeError("the stand-in has not been started yet")
        return f"http://{HOST}:{self.port}"

    @property
    def running(self) -> bool:
        return self._thread is not None

    def start(self) -> None:
        """Serve on 127.0.0.1 in a background thread; return once the server is listening.

        The first start takes a free port; later starts use the same port again.
        """
        if self.running:
            raise RuntimeError("the stand-in is already running")
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, self.port or 0))  # port 0: the system picks a free one
        except OSError:
            listener.close()
            raise
        self.port = listener.getsockname()[1]

        config = uvicorn.Config(
            self.app,
            loop="asyncio",
            lifespan="off",
            ws="none",
            access_log=False,
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run,
            kwargs={"sockets": [listener]},
            name="standin-model-server",
            daemon=True,  # a stuck server must never keep the test run from ending
        )
        self._stopping.clear()
        thread.start()
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                server.should_exit = True
                listener.close()
                raise RuntimeError("the stand-in model server did not start")
            time.sleep(0.002)
        self._server = server
        self._thread = thread

    def stop(self) -> None:
        """Stop serving: waiting replies are released and new connections are refused."""
        if self._server is None or self._thread is None:
            return
        self._stopping.set()  # wakes replies that are waiting (slow, hang)
        self._server.should_exit = True
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)
        stopped = not self._thread.is_alive()
        self._server = None
        self._thread = None
        if not stopped:
            raise RuntimeError("the stand-in model server did not stop")

    # --- The imitation of Ollama's HTTP API ------------------------------------------

    async def _root(self, request: Request) -> Response:
        return PlainTextResponse("Ollama is running")

    async def _tags(self, request: Request) -> Response:
        """GET /api/tags: the models that are installed."""
        models = [
            {
                "name": name,
                "model": name,
                "modified_at": _now(),
                "size": PRETEND_MODEL_BYTES,
                "digest": "standin",
            }
            for name in self.models
        ]
        return JSONResponse({"models": models})

    async def _ps(self, request: Request) -> Response:
        """GET /api/ps: the models that are loaded.

        `size_vram` is the part held on the graphics card: all of the chat model, none
        of the safety model, which runs on the processor (ARCHITECTURE.md 4.3, C3).
        """
        models = [
            {
                "name": name,
                "model": name,
                "size": PRETEND_MODEL_BYTES,
                "size_vram": 0 if name == self.safety_model else PRETEND_MODEL_BYTES,
                "digest": "standin",
                "expires_at": _now(),
            }
            for name in self.loaded
        ]
        return JSONResponse({"models": models})

    async def _chat(self, request: Request) -> Response:
        return await self._reply_to(request, endpoint="chat")

    async def _generate(self, request: Request) -> Response:
        return await self._reply_to(request, endpoint="generate")

    async def _reply_to(self, request: Request, endpoint: str) -> Response:
        """Record the request, then give the model's next scripted reply."""
        started = time.monotonic()
        try:
            body = json.loads(await request.body())
        except ValueError:
            return _error(400, "invalid JSON in the request body")
        if not isinstance(body, dict) or not isinstance(body.get("model"), str):
            return _error(400, "model is required")

        recorded = RecordedRequest(
            endpoint=endpoint,
            model=body["model"],
            messages=body.get("messages"),
            prompt=body.get("prompt"),
            system=body.get("system"),
            options=body.get("options") or {},
            keep_alive=body.get("keep_alive"),
            stream=body.get("stream", True),  # Ollama streams unless told not to
            received_at=datetime.now(UTC),
            body=body,
        )
        self.requests.append(recorded)
        model = recorded.model

        if model not in self.models:
            return _error(404, f"model '{model}' not found")
        if recorded.is_load_request:
            # As Ollama: no messages or prompt means "load the model"; no reply is used up.
            if model not in self.loaded:
                self.loaded.append(model)
            return JSONResponse(_final_body(endpoint, model, "", started, done_reason="load"))

        reply = self._next_reply(model)
        stopping = self._stopping  # this server's, until it stops or is reset
        await self._sleep(reply.delay, stopping)
        if stopping.is_set():
            return _error(503, "the stand-in model server was stopped")
        if reply.status != 200:
            return _error(reply.status, reply.text)
        if recorded.stream:
            chunks = _stream(endpoint, model, reply.text, started)
            return StreamingResponse(chunks, media_type="application/x-ndjson")
        return JSONResponse(_final_body(endpoint, model, reply.text, started))

    async def _sleep(self, seconds: float, stopping: threading.Event) -> None:
        """Sleep for `seconds`, in short steps, waking early when the server is stopping."""
        deadline = time.monotonic() + seconds
        while not stopping.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(remaining, SLEEP_STEP_SECONDS))


# --- Ollama's response shapes ----------------------------------------------------------


def _now() -> str:
    """The current time as Ollama writes it, for example 2026-11-22T19:45:00.123456Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _error(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


def _body(endpoint: str, model: str, text: str, done: bool) -> dict[str, Any]:
    """The fields every answer or piece of an answer has."""
    body: dict[str, Any] = {"model": model, "created_at": _now()}
    if endpoint == "chat":
        body["message"] = {"role": "assistant", "content": text}
    else:
        body["response"] = text
    body["done"] = done
    return body


def _final_body(
    endpoint: str,
    model: str,
    text: str,
    started: float,
    done_reason: str = "stop",
    answer: str | None = None,
) -> dict[str, Any]:
    """A whole answer, or the last line of a streamed one, with Ollama's closing figures.

    `answer` is the whole answer when `text` is not (the last line of a stream is empty).
    """
    body = _body(endpoint, model, text, done=True)
    body["done_reason"] = done_reason
    body["total_duration"] = int((time.monotonic() - started) * 1_000_000_000)  # nanoseconds
    body["eval_count"] = len((text if answer is None else answer).split())  # words as "tokens"
    return body


async def _stream(endpoint: str, model: str, text: str, started: float) -> AsyncIterator[str]:
    """A streamed answer: one JSON object per line, the last with "done": true."""
    for start in range(0, len(text), STREAM_PIECE_CHARACTERS):
        piece = text[start : start + STREAM_PIECE_CHARACTERS]
        yield json.dumps(_body(endpoint, model, piece, done=False)) + "\n"
    yield json.dumps(_final_body(endpoint, model, "", started, answer=text)) + "\n"
