"""The built-in copy of what must work whatever state the guardrail files are in
(ARCHITECTURE.md 6.6, 6.9): for now, the helplines.

The policy files (M2-01) carry the household's own copy and replace this one in use;
this copy stands for the pages that show helplines before the guardrails exist, and for
the cases 6.9 lists (a file missing or invalid).

The numbers are as 6.6 gives them, and 6.6 says they are UNVERIFIED (Appendix B): they
must be checked against each service's own published details before a child uses the
system. Nothing here has been checked.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Helpline:
    name: str
    how: str


HELPLINES: tuple[Helpline, ...] = (
    Helpline("Childline", "call 1800 66 66 66 or text 50101, free, any time"),
    Helpline("Text About It", "text HELLO to 50808"),
    Helpline("Samaritans", "call 116 123"),
    Helpline("In immediate danger", "call 112 or 999"),
)
"""The helplines of 6.6 for G1 and G5, which are the ones every page that shows helplines
shows (the "too many tries" page, 7.4; the offline page, 6.6)."""
