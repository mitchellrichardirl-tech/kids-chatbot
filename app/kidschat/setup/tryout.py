"""The try-out's set-up command: ``make try-setup`` (MVP.md, step 1; temporary).

Until the real set-up (M1-18) exists, this short command does the three things the
try-out needs, in the development database (``data/chat.db``, or KIDSCHAT_DATA):

1. makes the parent account (a password of at least 12 characters, 7.4);
2. makes the parent's own chat account (a first name, a PIN or password, the band —
   Band 3 unless another is chosen, as M1-18 will default it — and a colour);
3. records which chat model to use (the "active model" setting, 4.4), and asks the model
   server named in ``config.yaml`` whether it has that model and the safety model.

Run again once the accounts exist, it only asks for the model (and makes whichever of
the two accounts is still missing, if an earlier run was stopped half-way). The rules of each PIN or
password are shown before it is typed (7.4), and a refusal names the rule. Nothing typed
is shown on the screen or written anywhere but as its Argon2id hash.

It is thrown away with the development database: the real installation starts from an
empty database and the real set-up. The app reads the model when it starts, so restart
``make run`` after changing it.
"""

from __future__ import annotations

import asyncio
import getpass
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kidschat.accounts import credentials
from kidschat.accounts.hashing import CredentialHasher
from kidschat.accounts.service import (
    AccountService,
    CredentialRejected,
    InvalidName,
    NameProblem,
    clean_name,
)
from kidschat.archive.db import Database
from kidschat.archive.schema import AccountKind, CredentialKind, SettingKey
from kidschat.archive.settings import read_setting, write_setting
from kidschat.config import Config, ConfigError, load_config
from kidschat.gateway.gateway import ModelGateway
from kidschat.logs import Sensitive, is_token
from kidschat.pages.render import COLOURS
from kidschat.startup import open_archive

SUGGESTED_MODEL = "llama3.2:3b"
"""The fastest of the candidates on the host PC in the parent's trial of 25 Nov 2026."""

NAME_PROBLEMS = {
    NameProblem.EMPTY: "A name is needed.",
    NameProblem.TOO_LONG: "At most 30 characters.",
    NameProblem.NOT_PRINTABLE: "Letters, numbers and punctuation only.",
    NameProblem.TAKEN: "Another account has that name.",
}


@dataclass
class Terminal:
    """Where the questions go and the answers come from (a test gives its own)."""

    ask: Callable[[str], str] = input
    secret: Callable[[str], str] = getpass.getpass
    say: Callable[[str], None] = print


class GaveUp(Exception):
    """The person asked to stop, or the same question failed too often."""


TRIES = 5


async def set_up(
    db: Database, accounts: AccountService, config: Config | None, terminal: Terminal
) -> None:
    """The whole conversation. Raises GaveUp if it cannot go on."""
    say = terminal.say
    say("Set-up for the try-out (MVP.md step 1). Temporary: the real set-up replaces it.")
    existing = await accounts.list_accounts()
    parent = next((a for a in existing if a.kind == AccountKind.PARENT), None)
    chats = [a for a in existing if a.kind == AccountKind.CHAT]
    if parent is None:
        await _make_parent(accounts, terminal)
    if not chats:
        await _make_chat_account(accounts, terminal)
    if parent is not None and chats:
        names = ", ".join(a.display_name for a in [parent, *chats])
        say(f"The accounts are made already ({names}). Only the model can be changed here.")
    model = _ask_model(db, terminal)
    await asyncio.to_thread(write_setting, db, SettingKey.ACTIVE_MODEL, model)
    say(f"The model to use is {model}.")
    if config is not None:
        await _look_for_models(config, model, say)
    say("Done. Start the app with: make run (restart it if it is running: it reads the model")
    say("when it starts). Then open the family side and the parent side in a browser:")
    ports = (8000, 8001) if config is None else (config.app.family_port, config.app.parent_port)
    say(f"  http://localhost:{ports[0]}/   and   http://localhost:{ports[1]}/")


async def _make_parent(accounts: AccountService, terminal: Terminal) -> None:
    terminal.say("")
    terminal.say("1. The parent password, for the parent pages.")
    terminal.say("   " + credentials.summary_for(CredentialKind.PASSWORD, parent=True))
    for _ in range(TRIES):
        password = _secret_twice(terminal, "   Parent password: ")
        if password is None:
            continue
        try:
            await accounts.create_parent_account(password)
        except CredentialRejected as refused:
            _say_rules(terminal, refused)
            continue
        terminal.say("   The parent account is made.")
        return
    raise GaveUp("no parent password was accepted")


async def _make_chat_account(accounts: AccountService, terminal: Terminal) -> None:
    say = terminal.say
    say("")
    say("2. Your own chat account, to try the chat as a child would.")
    taken = {a.display_name.casefold() for a in await accounts.list_accounts()}
    name = _ask_until(terminal, "   Your first name: ", lambda answer: _name_problem(answer, taken))
    kind = CredentialKind(
        _ask_until(
            terminal,
            "   Sign in with a PIN or a password? [pin]: ",
            lambda answer: None if answer in ("pin", "password") else 'Type "pin" or "password".',
            default="pin",
        )
    )
    band = int(
        _ask_until(
            terminal,
            "   Age band, 1 (9 to 11), 2 (12 to 13) or 3 (14 to 16)? [3]: ",
            lambda answer: None if answer in ("1", "2", "3") else "Type 1, 2 or 3.",
            default="3",
        )
    )
    colour = _ask_until(
        terminal,
        f"   Colour, one of {', '.join(COLOURS)}? [blue]: ",
        lambda answer: None if answer in COLOURS else "One of the colours listed, please.",
        default="blue",
    )
    what = "PIN" if kind == CredentialKind.PIN else "password"
    say("   " + credentials.summary_for(kind))
    for _ in range(TRIES):
        secret = _secret_twice(terminal, f"   Your {what}: ")
        if secret is None:
            continue
        try:
            await accounts.create_chat_account(
                name, band=band, credential_kind=kind, credential=secret, colour=colour
            )
        except CredentialRejected as refused:
            _say_rules(terminal, refused)
            continue
        except InvalidName as refused:  # taken since it was checked: start again
            raise GaveUp(NAME_PROBLEMS[refused.problem]) from None
        say(f"   Your chat account is made: {name}, Band {band}, {colour}.")
        return
    raise GaveUp(f"no {what} was accepted")


def _ask_model(db: Database, terminal: Terminal) -> str:
    current = read_setting(db, SettingKey.ACTIVE_MODEL)
    default = current or SUGGESTED_MODEL
    terminal.say("")
    terminal.say("3. The chat model, by the name Ollama knows it (as in: ollama list).")
    return _ask_until(
        terminal,
        f"   Model [{default}]: ",
        lambda answer: (
            None
            if is_token(answer)
            else "Letters, numbers and _ . : - only, at most 64 (no / for now)."
        ),
        default=default,
    )


async def _look_for_models(config: Config, model: str, say: Callable[[str], None]) -> None:
    """Tell the parent whether the model server has what it needs. Changes nothing."""
    gateway = ModelGateway(config.model_server.address, chat_model=model)
    try:
        health = await gateway.health()
    finally:
        await gateway.aclose()
    where = config.model_server.address
    if not health.reachable:
        say(f"   The model server at {where} cannot be reached now: is Ollama running,")
        say("   and is model_server.address in config.yaml right? The app will say")
        say('   "resting" until it can reach it.')
        return
    for name in (model, gateway.safety_model):
        if health.has(name):
            say(f"   The model server has {name}.")
        else:
            say(f"   The model server does not have {name}: fetch it with  ollama pull {name}")


def _secret_twice(terminal: Terminal, prompt: str) -> Sensitive[str] | None:
    first = terminal.secret(prompt)
    if first == "":
        terminal.say("   Nothing was typed.")
        return None
    if terminal.secret("   The same again: ") != first:
        terminal.say("   The two were not the same. Again, please.")
        return None
    return Sensitive(first)


def _say_rules(terminal: Terminal, refused: CredentialRejected) -> None:
    for rule in refused.failed:
        terminal.say("   " + rule.message)


def _ask_until(
    terminal: Terminal,
    prompt: str,
    problem: Callable[[str], str | None],
    default: str | None = None,
) -> str:
    for _ in range(TRIES):
        answer = terminal.ask(prompt).strip()
        if answer == "" and default is not None:
            answer = default
        found = problem(answer)
        if found is None:
            return answer
        terminal.say("   " + found)
    raise GaveUp("the same question was answered wrongly too often")


def _name_problem(answer: str, taken: set[str]) -> str | None:
    try:
        name = clean_name(answer)
    except InvalidName as refused:
        return NAME_PROBLEMS[refused.problem]
    if name.casefold() in taken:  # 7.4: unique regardless of case
        return NAME_PROBLEMS[NameProblem.TAKEN]
    return None


def main() -> None:
    data = Path(os.environ.get("KIDSCHAT_DATA", "data"))
    config_file = os.environ.get("KIDSCHAT_CONFIG", "config.yaml")
    try:
        config: Config | None = load_config(config_file)
    except ConfigError as error:
        print(f"(The model server is not checked: {config_file} could not be used.)")
        print(str(error))
        config = None
    hasher = CredentialHasher()
    try:
        with open_archive(data) as db:
            asyncio.run(set_up(db, AccountService(db, hasher), config, Terminal()))
    except (GaveUp, KeyboardInterrupt, EOFError) as stopped:
        print()
        print(f"Stopped{': ' + str(stopped) if str(stopped) else ''}. Nothing more was changed.")
        sys.exit(1)
    finally:
        hasher.close()


if __name__ == "__main__":
    main()
