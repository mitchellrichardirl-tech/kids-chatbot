"""The chat part of the running app: made at start, stopped at the end (4.4, 4.8).

BACKLOG.md M1-11. ``running_chat`` loads the guardrail policy (kidschat.guardrails.policy;
6.9), makes the lock state (kidschat.archive.lock; locked at start when a chat key is set
up, 4.5), the model gateway and the message flow from the configuration and the
database, looks after the models while the app runs, and at the
end stops the answers still being written (they are marked failed, 4.8) and closes the
connection to the model server.

Looking after the models (``ModelKeeper``): 4.3 says both models stay loaded. At start,
and then every ``CHECK_SECONDS``, the keeper asks the model server what it holds; if
either model is not in its memory, it asks for both to be loaded, and looks again. So the
app starts whether or not the model server is running; children see "resting" until it
is (4.8), and after the model server comes back the models are loaded again without
anyone doing anything. The keeper remembers the state it last found, for the status page
(M1-17), and writes a line in the technical log each time the state changes. Answers do
not depend on the keeper: every message is tried with the model server, whatever the
keeper last found.

Choices where the specification is silent:

1. The active model (4.4, "Settings") is kept in the ``setting`` table as the name the
   model server knows it by, for example ``llama3.2:3b``. It is read once, at start.
2. Until a model has been chosen (before set-up), or if the name kept is not one the
   technical log can take (up to 64 letters, digits and ``_ . : -``), there is no chat
   model: messages are stored as always, and the child sees "resting".
3. The keeper asks every 30 seconds. A child who writes in between, just after the model
   server came back, waits for the model to load as part of their answer.
4. If the model server lacks one of the two models, the keeper loads neither ahead of
   time. (Until the guardrails exist the chat works without the safety model; the first
   answer then includes the loading.)
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from kidschat import clock
from kidschat.archive import action_log
from kidschat.archive.action_log import ParentAction
from kidschat.archive.conversations import Conversations
from kidschat.archive.db import Database
from kidschat.archive.lock import Lock
from kidschat.archive.schema import SettingKey
from kidschat.archive.settings import read_setting
from kidschat.chat.flow import ChatFlow
from kidschat.config import Config
from kidschat.gateway.gateway import GatewayError, ModelGateway, ModelMissing, ModelServerDown
from kidschat.guardrails.policy import Policy, PolicyError, load_policy
from kidschat.logs import Ident, Label, is_token, log

DEFAULT_GUARDRAILS_FOLDER = "guardrails"
"""Where the policy files are (6.9): KIDSCHAT_GUARDRAILS, or this folder in the current one."""

POLICY_STAMP_KEY = "policy_stamp"
"""The ``setting`` row that remembers the stamp last loaded, so that a change is noticed."""

CHECK_SECONDS = 30.0
"""How often the keeper asks the model server what it holds (choice 3)."""


class ModelState(StrEnum):
    """What the keeper last found (4.8; for the status page)."""

    READY = "ready"  # both models installed and loaded
    DOWN = "model_server_down"
    MISSING = "model_missing"  # the model server does not have one of the two models
    NOT_LOADED = "models_not_loaded"  # it has them, but does not (or cannot) hold both
    NOT_CHOSEN = "no_model_chosen"  # choice 2


class ModelKeeper:
    """Keeps both models loaded (4.3, C3), and knows the state of the model server."""

    def __init__(self, gateway: ModelGateway, every: float = CHECK_SECONDS) -> None:
        self._gateway = gateway
        self._every = every
        self.state: ModelState | None = None
        """None until the model server has been asked for the first time, and after a
        fault of the keeper's own."""

    async def run(self) -> None:
        """Look, load if need be, wait, and again: until cancelled."""
        faulted = False
        while True:
            try:
                state = await self.look()
            except Exception as exc:  # noqa: BLE001 - the keeper must outlive any fault
                if not faulted:  # one line, not one every round
                    log.exception("model_check_failed", exc)
                faulted, state = True, None
            else:
                faulted = False
            if state != self.state:
                if state == ModelState.READY:
                    log.event("model_state", state=state, **self._names())
                elif state is not None:
                    log.warning("model_state", state=state)
            self.state = state
            await asyncio.sleep(self._every)

    def _names(self) -> dict[str, Ident]:
        gateway = self._gateway
        return {"chat": Ident(gateway.chat_model or "none"), "safety": Ident(gateway.safety_model)}

    async def look(self) -> ModelState:
        """Ask the model server what it holds, and load the models if they are not."""
        gateway = self._gateway
        if gateway.chat_model is None:
            return ModelState.NOT_CHOSEN
        models = (gateway.chat_model, gateway.safety_model)
        health = await gateway.health()
        if not health.reachable:
            return ModelState.DOWN
        if not all(health.has(model) for model in models):
            return ModelState.MISSING
        if all(health.holds(model) for model in models):
            return ModelState.READY
        try:
            await gateway.load_models()
        except ModelMissing:
            return ModelState.MISSING
        except ModelServerDown:
            return ModelState.DOWN
        except GatewayError:  # the model server refused to load one
            return ModelState.NOT_LOADED
        health = await gateway.health()  # asked to load is not yet holding: look again
        if not health.reachable:
            return ModelState.DOWN
        if all(health.holds(model) for model in models):
            return ModelState.READY
        return ModelState.NOT_LOADED


@dataclass(frozen=True)
class RunningChat:
    flow: ChatFlow
    models: ModelKeeper
    lock: Lock
    """The lock state (kidschat.archive.lock), shared with the parent pages."""
    policy: Policy | None
    """The guardrail policy (6.9); None if a file is missing or invalid, when children see
    "resting" and the status page (M1-17) shows ``policy_error``."""
    policy_error: str | None


def load_policy_files(db: Database, folder: Path | None) -> tuple[Policy | None, str | None]:
    """Load the guardrail policy (6.9) and note its stamp. A missing or invalid file is an
    error in the technical log and a text for the status page, not a stop: the app runs,
    children see "resting" (kidschat.chat.flow), the parent pages work."""
    if folder is None:
        folder = Path(os.environ.get("KIDSCHAT_GUARDRAILS", DEFAULT_GUARDRAILS_FOLDER))
    try:
        policy = load_policy(folder)
    except PolicyError as error:
        name = error.file.replace("/", ":")
        log.error("policy_invalid", file=Ident(name) if is_token(name) else Label("file"))
        return None, f"{error.file}: {error.problem}"
    except Exception as exc:  # noqa: BLE001 - nothing in the files may stop the app (6.9)
        log.exception("policy_invalid", exc)
        return None, "the guardrail files could not be read (see the technical log)"
    _note_stamp(db, policy.stamp)
    return policy, None


def _note_stamp(db: Database, stamp: str) -> None:
    """A policy whose stamp differs from the last one loaded is a change (6.9): it goes in
    the parent-action log, and the stamp is remembered for next time."""
    with db.write() as conn:
        row = conn.execute(
            "SELECT value FROM setting WHERE key = ?", (POLICY_STAMP_KEY,)
        ).fetchone()
        before = None if row is None else row[0]
        if before == stamp:
            return
        conn.execute(
            "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (POLICY_STAMP_KEY, stamp, clock.now_ms()),
        )
        action_log.record(
            conn,
            ParentAction.GUARDRAIL_POLICY_CHANGE,
            target="guardrail policy files",
            detail=f"stamp {before or 'none'} -> {stamp}",
        )
    log.event("policy_changed", stamp=Ident(stamp))


def active_model(db: Database) -> str | None:
    """The chat model the parent chose (choices 1 and 2); None if there is none to use."""
    name = read_setting(db, SettingKey.ACTIVE_MODEL)
    if name is None:
        log.warning("no_active_model")
        return None
    if not is_token(name):
        log.error("active_model_unusable")
        return None
    return name


@asynccontextmanager
async def running_chat(
    config: Config,
    db: Database,
    check_seconds: float = CHECK_SECONDS,
    guardrails: Path | None = None,
) -> AsyncIterator[RunningChat]:
    """The message flow and the model keeper, for as long as the app runs."""
    policy, policy_error = await asyncio.to_thread(load_policy_files, db, guardrails)
    gateway = ModelGateway(
        config.model_server.address,
        chat_model=await asyncio.to_thread(active_model, db),
        limits=config.time_limits,
        generation=config.generation,
    )
    lock = await asyncio.to_thread(Lock, db)
    flow = ChatFlow(Conversations(db), gateway, keys=lock, policy=policy)
    keeper = ModelKeeper(gateway, check_seconds)
    keeping = asyncio.create_task(keeper.run())
    try:
        yield RunningChat(flow, keeper, lock, policy, policy_error)
    finally:
        keeping.cancel()
        await asyncio.gather(keeping, return_exceptions=True)
        await flow.aclose()
        await gateway.aclose()
