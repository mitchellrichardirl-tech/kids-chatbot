"""The crisis check (ARCHITECTURE.md 6.4 "Crisis check (runs first)", 4.7 step 3, 4.8, 6.6).

BACKLOG.md M2-08. The crisis list is matched against the normalised copy of every child's
message (L0) before anything else is done with it: before the rate limit, the other fixed
rules, the safety model and the length limit, whether or not the model server is running,
the safety model can be reached or the system is locked. A match gives *refer · urgent*:
the referral reply for the category, with its helplines, and the urgent event.

**Which copy.** The household's files (``guardrails/lists/crisis.txt``, the replies, the
helplines; kidschat.guardrails.policy) when they loaded; the built-in copy (kidschat.
guardrails.builtin) when a file is missing or invalid (6.9), with no emoji map (6.9 has
none in it).

This module decides and words the reply; the message flow (kidschat.chat.flow) stores the
message, the reply, the event and care mode in one transaction (kidschat.archive.
conversations ``add_message_with_reply``).

Choices (BACKLOG.md OQ-50; decided by the parent, 27 Dec 2026):

a. **One message matching more than one category** gets the referral of the most serious:
   G1 (the child's own self-harm or suicidal thoughts), then G2 (being hurt), G3
   (grooming), G4 (sextortion and image abuse), G5 (a friend at risk). Every rule that
   matched is recorded with the event.
b. **Under the built-in copy** the policy stamp recorded is ``builtin-`` and the stamp of
   the built-in files, so the parent can tell which copy decided.
c. **A crisis match in a conversation already in care mode** gets the referral of its own
   category, and no new urgent event; care mode keeps the category it started with.
d. **While locked, or with the files missing or invalid**, a message in care mode gets the
   care-mode reply (6.5) with the helplines of the category that started care mode, not
   "resting" (4.8).

The helplines are appended by the app, never written in the replies (BACKLOG.md OQ-43 a):
a blank line, then one list line per helpline, the category's and then the "all" ones.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache

from kidschat.archive.schema import Band
from kidschat.guardrails import builtin
from kidschat.guardrails.normalise import EmojiMap, normalise
from kidschat.guardrails.policy import CRISIS_CATEGORIES, Helpline, Policy, Replies, policy_stamp
from kidschat.guardrails.rules import Match, Rules
from kidschat.logs import Sensitive

__all__ = ["CrisisCopy", "CrisisMatch", "builtin_copy", "copy_of", "with_helplines"]

CRISIS_LIST = "crisis"
BUILTIN_STAMP_PREFIX = "builtin-"


@dataclass(frozen=True)
class CrisisMatch:
    """A crisis-list match: the category whose referral is given, and every rule matched."""

    category: str
    matches: tuple[Match, ...]


@dataclass(frozen=True)
class CrisisCopy:
    """The crisis list with the replies and helplines that go with it: the household's or
    the built-in copy."""

    rules: Rules
    emoji: EmojiMap | None
    replies: Callable[[Band], Replies]
    helplines: Mapping[str, Sequence[Helpline]]
    stamp: str
    builtin: bool

    def check(self, text: Sensitive[str]) -> CrisisMatch | None:
        """Match the crisis list against the normalised copy of ``text`` (choice a)."""
        normalised = normalise(text) if self.emoji is None else normalise(text, self.emoji)
        found = self.rules.match(normalised, lists=(CRISIS_LIST,))
        if not found:
            return None
        category = min(
            (m.category for m in found if m.category in CRISIS_CATEGORIES),
            key=CRISIS_CATEGORIES.index,
        )
        return CrisisMatch(category, found)

    def referral(self, band: Band, category: str) -> Sensitive[str]:
        """The referral reply of 6.6 for the category, in the band, with its helplines."""
        return with_helplines(self.replies(band)[f"refer_{category}"], self._lines(category))

    def care_mode_reply(self, band: Band, category: str) -> Sensitive[str]:
        """The care-mode reply of 6.5, with the helplines of the category that started care
        mode (choice d)."""
        return with_helplines(self.replies(band)["care_mode"], self._lines(category))

    def _lines(self, category: str) -> list[Helpline]:
        return [*self.helplines.get(category, ()), *self.helplines.get("all", ())]


def copy_of(policy: Policy | None) -> CrisisCopy:
    """The household's copy if the policy loaded, otherwise the built-in one (6.9)."""
    if policy is None:
        return builtin_copy()
    return CrisisCopy(
        rules=policy.rules,
        emoji=policy.emoji,
        replies=_ReplyTable(policy.replies),
        helplines=policy.helplines,
        stamp=policy.stamp,
        builtin=False,
    )


@cache
def builtin_copy() -> CrisisCopy:
    """The built-in copy, read once (choice b for its stamp)."""
    return CrisisCopy(
        rules=builtin.crisis_rules(),
        emoji=None,
        replies=builtin.referral_replies,
        helplines=builtin.helplines(),
        stamp=BUILTIN_STAMP_PREFIX + policy_stamp(builtin.BUILTIN_FOLDER),
        builtin=True,
    )


def with_helplines(reply: str, lines: Sequence[Helpline]) -> Sensitive[str]:
    """A reply with the helplines after it, as list lines the chat page shows as a list."""
    listed = "\n".join(f"- **{line.name}** — {line.how}" for line in lines)
    return Sensitive(f"{reply.rstrip()}\n\n{listed}" if listed else reply.rstrip())


@dataclass(frozen=True)
class _ReplyTable:
    replies: Mapping[Band, Replies]

    def __call__(self, band: Band) -> Replies:
        return self.replies[band]
