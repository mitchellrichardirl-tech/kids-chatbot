"""The built-in copy of what must work whatever state the guardrail files are in
(ARCHITECTURE.md 6.9): the crisis list, the referral replies and the helplines.

BACKLOG.md M2-01. The household's files (kidschat.guardrails.policy) are what the app
uses; this copy, part of the app image, is for the cases 6.9 lists — a file missing or
invalid — so that the crisis check (6.4; M2-08) still refers a child to help, and for the
pages that show helplines before the guardrails run (the "too many tries" page, 7.4; the
offline page, 6.6). The files here are read with the same readers as the household's,
so that the two cannot drift in form; keeping their content the same is for the person
who edits the household's copy (6.9: the numbers are UNVERIFIED, Appendix B, and must be
checked before a child uses the system; nothing here has been checked).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

from kidschat.archive.schema import Band
from kidschat.guardrails import policy
from kidschat.guardrails.policy import Replies
from kidschat.guardrails.rules import Rules

BUILTIN_FOLDER = Path(__file__).with_name("builtin")

REFERRAL_KEYS = ("refer_G1", "refer_G2", "refer_G3", "refer_G4", "refer_G5", "care_mode")
"""The replies the built-in copy holds: the referrals of 6.6 and the care-mode reply."""


@dataclass(frozen=True)
class Helpline:
    name: str
    how: str


@cache
def crisis_list() -> tuple[str, ...]:
    """The built-in crisis list (6.4 L1), as lists/crisis.txt is read."""
    return policy.read_crisis_list(BUILTIN_FOLDER / "crisis.txt")


@cache
def crisis_rules() -> Rules:
    """The built-in crisis list compiled (6.4 L1), for the crisis check while the
    household's files are invalid (M2-08). No emoji map: 6.9 does not include one."""
    return policy.compile_rules({"crisis": BUILTIN_FOLDER / "crisis.txt"})


@cache
def referral_replies(band: Band) -> Replies:
    """The built-in referral and care-mode replies of one band (6.6, 6.5)."""
    return policy.read_replies(
        BUILTIN_FOLDER / "replies" / f"band_{band.value}.yaml", REFERRAL_KEYS
    )


@cache
def helplines() -> dict[str, tuple[policy.Helpline, ...]]:
    """The built-in helplines (6.6), by category and "all"."""
    return policy.read_helplines(BUILTIN_FOLDER / "helplines.yaml")


HELPLINES: tuple[Helpline, ...] = tuple(
    Helpline(line.name, line.how) for key in ("G1", "all") for line in helplines()[key]
)
"""The helplines of 6.6 for G1 and G5, which are the ones every page that shows helplines
shows (the "too many tries" page, 7.4; the offline page, 6.6), with "all"."""
