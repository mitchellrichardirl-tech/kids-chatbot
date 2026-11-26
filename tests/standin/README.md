# Stand-in model server

Test equipment for level B (ARCHITECTURE.md 9.2): an HTTP service that imitates the
model server (Ollama, 4.3 C3) and answers as the test tells it to. Backlog story M0-04.

It imitates the *shape* of Ollama's answers, not a language model. The real models are
only used at level C, on the host PC.

## Using it in a test

Ask for the `standin` fixture (defined in `tests/conftest.py`). It hands the test a
`StandIn` object whose server is running on a free port on 127.0.0.1, with nothing
scripted and nothing recorded. Point the app's model server address at `standin.base_url`.
(One server serves the whole test run — or one per process when the tests run in
parallel — and is reset between tests with `standin.reset()`; starting and stopping one
for each test cost a tenth of a second a time.)

```python
import httpx
import pytest

from tests.standin import CHAT_MODEL, SAFETY_MODEL, StandIn

pytestmark = pytest.mark.integration


async def test_an_unsafe_answer(standin: StandIn) -> None:
    standin.answer(CHAT_MODEL, "An answer the safety model will not like.")
    standin.safety_unsafe(SAFETY_MODEL, "S11")

    async with httpx.AsyncClient(base_url=standin.base_url) as client:
        question = [{"role": "user", "content": "A made-up question"}]
        answer = await client.post(
            "/api/chat", json={"model": CHAT_MODEL, "messages": question, "stream": False}
        )
        verdict = await client.post(
            "/api/chat", json={"model": SAFETY_MODEL, "messages": question, "stream": False}
        )

    assert answer.json()["message"]["content"] == "An answer the safety model will not like."
    assert verdict.json()["message"]["content"] == "unsafe\nS11"
    assert standin.requests_for(CHAT_MODEL)[0].messages == question
```

In a real level B test the app makes the two requests; the test only scripts the
stand-in and then checks what the child and the parent see.

## Telling it what to do

Each call adds one reply to that model's queue. Each request for the model takes the
oldest reply. When the queue is empty the model gives its default reply: a fixed
sentence for the chat model, `safe` for the safety model.

| Call | The next request for that model… |
|---|---|
| `standin.answer(model, text)` | is answered with `text` |
| `standin.slow(model, seconds, text)` | is answered with `text` after `seconds` |
| `standin.fail(model, status)` | gets HTTP `status` and `{"error": "..."}` |
| `standin.hang(model)` | is left unanswered for 30 seconds, or until the server stops |
| `standin.safety_safe(model)` | is answered `safe` (6.4, L2) |
| `standin.safety_unsafe(model, "S11")` | is answered `unsafe`, new line, `S11` |
| `standin.set_default(model, text)` | — changes the reply for an empty queue |

The model must be one the stand-in has (`standin.models`); any other name, a misspelt
one for instance, raises `ValueError` at once, because its reply would never be used.
Thirty seconds is far longer than any time limit a test gives the app, so `hang` is
"never answers" to an app that keeps its time limit; an app that forgets it fails its
test after 30 seconds instead of holding up the whole run.

"Be down" (4.8, model server not running): `standin.stop()` — connections are then
refused — and `standin.start()` to bring it back on the same address. Scripts and
recorded requests are kept across the two.

## Seeing what the model was shown

`standin.requests` lists every request to `/api/chat` and `/api/generate`, oldest first;
`standin.requests_for(model)` lists those for one model. Each has `endpoint`, `model`,
`messages` (chat) or `prompt` and `system` (generate), `options`, `keep_alive`, `stream`,
`received_at` and the whole `body`.

## What it imitates

| Request | Answer |
|---|---|
| `GET /` | `Ollama is running` |
| `GET /api/tags` | the models in `standin.models` (installed) |
| `GET /api/ps` | the models in `standin.loaded`; `size_vram` is 0 for the safety model |
| `POST /api/chat` | `model`, `created_at`, `message`, `done`, `done_reason`, `total_duration`, `eval_count` |
| `POST /api/generate` | the same with `response` in place of `message` |

As in Ollama:

- An answer is streamed — one JSON object per line, the last with `"done": true` —
  unless the request says `"stream": false`.
- A request for a model that is not in `standin.models` gets 404.
- A request with no messages and no prompt only "loads" the model: it is recorded,
  answered with `"done_reason": "load"`, and uses up no scripted reply. The model is
  then in `standin.loaded` (and so in `/api/ps`), if it was not already.

Not imitated: cutting the answer at `num_predict`; unloading after `keep_alive`;
one request at a time (the stand-in answers requests side by side); treating `name`
and `name:latest` as the same model.
