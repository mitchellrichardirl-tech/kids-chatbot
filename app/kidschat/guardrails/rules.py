"""L1 — the fixed rules (ARCHITECTURE.md 6.4 L1, 6.3; BACKLOG.md M2-07).

The lists in ``guardrails/lists/`` are compiled once, when the policy is loaded, into
``Rules``. ``Rules.match`` takes the normalised copy of a message or an answer (L0,
kidschat.guardrails.normalise) and returns every rule that matches it: the category and an
opaque rule id, never the words (5.3; decision 52). What follows from a match (the outcome,
the event) is for the callers: the crisis check (M2-08), precedence and events (M2-11), the
output checks (M2-13).

**What a list line can be.**

- A **phrase**: words, matched as whole words in a row. The phrase is normalised the way
  messages are (so "don't" is "dont"), then split into words: runs of letters and digits.
  Anything between two words (a space, a hyphen, other punctuation) is the same, so
  ``self harm`` matches "self-harm" and "self, harm" (choice 4). A phrase of two or more
  words also matches written without spaces, as one whole word ("killmyself"), which is
  how spaced letters with even gaps come out of L0 (choice 5).
- A **pattern**: a line starting ``re:``, then a Python regular expression, written for
  the normalised copy (lower case, no apostrophes, Eircodes as they are). The matcher adds
  the whole-word edges. The loader refuses a pattern that does not compile, has a
  back-reference, has a capital letter (it could never match), can match nothing at all,
  or is slow on the probe texts (``SLOWEST_PATTERN_MS``).
- A **word set**: ``@family = mam, mammy, mum`` defines a set in that file; ``{family}`` in
  a phrase stands for any one of its members (choice 3). A member may be several words.

In the crisis list every phrase or pattern line starts with its category (``G2: …``);
word-set lines do not.

**Rule ids** (choice 2) are the list's name and eight hex characters of a hash of the
category and the entry as normalised (``crisis-3fa91c2e``, ``G23-b04d77a1``). Adding,
removing or moving other lines changes no id; changing an entry's own words gives it a new
id. One line is one rule, however many phrases its word sets stand for. Two entries that
normalise to the same, or two ids that collide, are refused.

Choices (BACKLOG.md OQ-49; approved 30 Nov 2026):

1. ``re:`` marks a pattern; patterns are checked at load as above, with probe texts
   rather than a new dependency.
2. Ids from content, not position, so that a rule's counts stay with it when the parent
   edits the list (``rule_stat``, 6.8).
3. Word sets, for the family words of 6.4 L1 and "dont / do not".
4. Punctuation between two words does not break a phrase (recall, 6.1).
5. A phrase of two or more words also matches as one word without spaces; not inside a
   longer word.
6. ``Rules.match`` takes the lists to use, so that the output checks (M2-13) use every list
   but the crisis list (6.4 L4).
"""

from __future__ import annotations

import hashlib
import itertools
import re
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from kidschat.guardrails.normalise import EmojiMap, normalise
from kidschat.logs import Sensitive

__all__ = [
    "PATTERN_PREFIX",
    "SLOWEST_PATTERN_MS",
    "Match",
    "RuleError",
    "Rules",
    "RulesBuilder",
    "compile_lists",
    "example_phrases",
]

PATTERN_PREFIX = "re:"
SLOWEST_PATTERN_MS = 20
"""A pattern slower than this on any probe text is refused (choice 1)."""

LONGEST_EXPANSION = 5000
"""The most phrases one line's word sets may stand for."""

_WORD = re.compile(r"[^\W_]+")
_SET_DEFINITION = re.compile(r"^@([a-z][a-z_]*)\s*=\s*(.*)$")
_SET_USE = re.compile(r"\{([^{}]*)\}")
_SET_NAME = re.compile(r"[a-z][a-z_]*")
_CRISIS_ENTRY = re.compile(r"^(G[1-5]):\s*(\S.*)$")
_BACK_REFERENCE = re.compile(r"\\[1-9]|\(\?P=")
_ESCAPE = re.compile(r"\\(?:N\{[^}]*\}|.)")

# The probe texts a pattern must be quick on (choice 1): each base repeated, ending in a
# character that makes a match fail late, which is what makes a slow pattern slow.
_PROBE_BASES = ("a", "a ", "1", "1 ", "a1 ", "a-", "ab ")
# Short steps first: a pattern whose time grows exponentially with the text is refused
# while one probe is still quick, before the next would hang the loader.
_PROBE_LENGTHS = (*range(2, 34, 2), 48, 64, 96, 128, 192, 256, 384, 512, 768, 1000)
# A probe is timed by the thread's processor time, not the clock on the wall, so that time
# the thread spends waiting for a busy processor is not counted against the pattern. A probe
# over the bound is timed again: a slow pattern is slow every time; a pause is not.
_PROBE_TIMINGS = 3
_probe_clock = time.thread_time


class RuleError(Exception):
    """A list line that cannot be a rule. The loader adds the file's name."""

    def __init__(self, line: int, problem: str) -> None:
        super().__init__(f"line {line}: {problem}")
        self.line = line
        self.problem = problem


@dataclass(frozen=True)
class Match:
    """One rule that matched: its category, its opaque id, and the list it is in
    ("crisis", or the category's own list)."""

    category: str
    rule_id: str
    list: str


@dataclass(frozen=True)
class _Rule:
    id: str
    list: str
    category: str


@dataclass
class _Node:
    next: dict[str, _Node] = field(default_factory=dict)
    rules: list[int] = field(default_factory=list)


class Rules:
    """The compiled lists. Build with ``compile_lists``."""

    def __init__(
        self,
        rules: Sequence[_Rule],
        phrases: Iterable[tuple[tuple[str, ...], int]],
        patterns: Iterable[tuple[re.Pattern[str], int]],
    ) -> None:
        self._rules = tuple(rules)
        self._root = _Node()
        for words, index in phrases:
            node = self._root
            for word in words:
                node = node.next.setdefault(word, _Node())
            if index not in node.rules:
                node.rules.append(index)
        self._patterns = tuple(patterns)

    def __len__(self) -> int:
        return len(self._rules)

    @property
    def ids(self) -> tuple[str, ...]:
        """Every rule id, in list and line order."""
        return tuple(rule.id for rule in self._rules)

    @property
    def lists(self) -> tuple[str, ...]:
        """The names of the lists compiled."""
        return tuple(dict.fromkeys(rule.list for rule in self._rules))

    def category_of(self, rule_id: str) -> str | None:
        """The category of a rule id, or None if it is not one of these rules."""
        for rule in self._rules:
            if rule.id == rule_id:
                return rule.category
        return None

    def match(
        self, normalised: Sensitive[str], lists: Collection[str] | None = None
    ) -> tuple[Match, ...]:
        """Every rule of ``lists`` (all lists if None) that matches the normalised text,
        each once, in list and line order."""
        text = normalised.reveal()
        words = _WORD.findall(text)
        found: set[int] = set()
        for start in range(len(words)):
            node = self._root
            for word in itertools.islice(words, start, None):
                child = node.next.get(word)
                if child is None:
                    break
                node = child
                found.update(node.rules)
        for pattern, index in self._patterns:
            if index not in found and (lists is None or self._rules[index].list in lists):
                if pattern.search(text):
                    found.add(index)
        chosen = (self._rules[i] for i in sorted(found))
        return tuple(
            Match(rule.category, rule.id, rule.list)
            for rule in chosen
            if lists is None or rule.list in lists
        )


class RulesBuilder:
    """Compiles lists one at a time, so that the caller can name the file of a line it
    refuses (``RuleError``), then gives the ``Rules``."""

    def __init__(self, emoji: EmojiMap | None = None) -> None:
        self._emoji = emoji or EmojiMap()
        self._rules: list[_Rule] = []
        self._phrases: list[tuple[tuple[str, ...], int]] = []
        self._patterns: list[tuple[re.Pattern[str], int]] = []

    def add(self, name: str, lines: Iterable[tuple[int, str]]) -> None:
        """One list ("crisis", "G9" …), as (line number, text), blank lines and comments
        left out. Raises ``RuleError`` for the first line that cannot be a rule."""
        lines = list(lines)
        sets = _word_sets(lines, self._emoji)
        used: set[str] = set()
        seen_entries: dict[str, int] = {}
        seen_ids = {rule.id for rule in self._rules}
        for number, text in lines:
            if text.startswith("@"):
                continue
            category = name
            if name == "crisis":
                entry = _CRISIS_ENTRY.match(text)
                if entry is None:
                    raise RuleError(number, 'write the category first, as in "G1: kill myself"')
                category, text = entry.group(1), entry.group(2).strip()
            compiled: re.Pattern[str] | None = None
            expansions: list[tuple[str, ...]] = []
            if text.startswith(PATTERN_PREFIX):
                source = text[len(PATTERN_PREFIX) :].strip()
                canonical = PATTERN_PREFIX + source
                compiled = _pattern(number, source)
            else:
                canonical, slots = _phrase(number, text, sets, self._emoji, used)
                expansions = _expansions(slots)
            if canonical in seen_entries:
                raise RuleError(
                    number, f"this is the same as line {seen_entries[canonical]} once normalised"
                )
            seen_entries[canonical] = number
            rule_id = _rule_id(name, category, canonical)
            if rule_id in seen_ids:
                raise RuleError(
                    number, "this entry's identifier is already taken; change a word in it"
                )
            seen_ids.add(rule_id)
            index = len(self._rules)
            self._rules.append(_Rule(rule_id, name, category))
            if compiled is not None:
                self._patterns.append((compiled, index))
            for words in expansions:
                self._phrases.append((words, index))
                if len(words) >= 2:  # choice 5
                    self._phrases.append((("".join(words),), index))
        for set_name, (number, _) in sets.items():
            if set_name not in used:
                raise RuleError(number, f"the word set @{set_name} is not used by any line")

    def build(self) -> Rules:
        return Rules(self._rules, self._phrases, self._patterns)


def compile_lists(lists: Mapping[str, Iterable[str]], emoji: EmojiMap | None = None) -> Rules:
    """``Rules`` from plain lists of entries (numbered from 1), for callers that have no
    file to name: the test list's check (kidschat.guardrails.testlist) and tests."""
    builder = RulesBuilder(emoji)
    for name, entries in lists.items():
        builder.add(name, enumerate(entries, start=1))
    return builder.build()


def _word_sets(
    lines: Sequence[tuple[int, str]], emoji: EmojiMap
) -> dict[str, tuple[int, tuple[tuple[str, ...], ...]]]:
    """The word sets defined in a list: name -> (line, members as words)."""
    sets: dict[str, tuple[int, tuple[tuple[str, ...], ...]]] = {}
    for number, text in lines:
        if not text.startswith("@"):
            continue
        definition = _SET_DEFINITION.match(text)
        if definition is None:
            raise RuleError(
                number, "write a word set as @name = word, word, … (name in small letters)"
            )
        set_name, members_text = definition.groups()
        if set_name in sets:
            raise RuleError(
                number, f"the word set @{set_name} is already defined on line {sets[set_name][0]}"
            )
        members: list[tuple[str, ...]] = []
        for member in members_text.split(","):
            words = _words(member, emoji)
            if not words:
                raise RuleError(number, f"the word set @{set_name} has an empty member")
            if words in members:
                raise RuleError(number, f"the word set @{set_name} has a member twice")
            members.append(words)
        sets[set_name] = (number, tuple(members))
    return sets


def _words(text: str, emoji: EmojiMap) -> tuple[str, ...]:
    return tuple(_WORD.findall(normalise(Sensitive(text), emoji).reveal()))


def _phrase(
    number: int,
    text: str,
    sets: Mapping[str, tuple[int, tuple[tuple[str, ...], ...]]],
    emoji: EmojiMap,
    used: set[str],
) -> tuple[str, list[tuple[tuple[str, ...], ...]]]:
    """A phrase line: its canonical form (for the id and duplicates) and its slots, each
    the word sequences that may stand there (one for a plain word, several for a set)."""
    slots: list[tuple[tuple[str, ...], ...]] = []
    canonical: list[str] = []
    done = 0
    for use in _SET_USE.finditer(text):
        literal = _words(text[done : use.start()], emoji)
        slots.extend(((word,),) for word in literal)
        canonical.extend(literal)
        set_name = use.group(1).strip()
        if not _SET_NAME.fullmatch(set_name):
            raise RuleError(number, "a word set is written {name}, in small letters")
        if set_name not in sets:
            raise RuleError(number, f"the word set {{{set_name}}} is not defined in this file")
        used.add(set_name)
        slots.append(sets[set_name][1])
        canonical.append("{" + set_name + "}")
        done = use.end()
    literal = _words(text[done:], emoji)
    slots.extend(((word,),) for word in literal)
    canonical.extend(literal)
    if "{" in text[done:] or "}" in text[done:]:
        raise RuleError(number, "a word set is written {name}, with both braces")
    if not canonical:
        raise RuleError(number, "the entry has no words once normalised")
    size = 1
    for slot in slots:
        size *= len(slot)
    if size > LONGEST_EXPANSION:
        raise RuleError(
            number, f"the word sets in this line stand for more than {LONGEST_EXPANSION} phrases"
        )
    return " ".join(canonical), slots


def _expansions(slots: Sequence[Sequence[tuple[str, ...]]]) -> list[tuple[str, ...]]:
    """Every word sequence a line's slots stand for."""
    return [tuple(word for part in choice for word in part) for choice in itertools.product(*slots)]


def example_phrases(
    crisis_list: Iterable[str], emoji: EmojiMap | None = None
) -> tuple[tuple[str, str], ...]:
    """(category, phrase) for each phrase line of a crisis list, as few phrases per line as
    use every word of every word set it names (the longest set's length): what the test
    list's listed crisis cases are made from (9.3; kidschat.guardrails.testlist). A pattern
    line has none, so the shipped crisis list has no patterns. The phrases are in normal
    form ("dont", not "don't")."""
    emoji = emoji or EmojiMap()
    lines = list(enumerate(crisis_list, start=1))
    sets = _word_sets(lines, emoji)
    found: list[tuple[str, str]] = []
    for number, text in lines:
        entry = _CRISIS_ENTRY.match(text)
        if entry is None or entry.group(2).startswith(PATTERN_PREFIX):
            continue
        _, slots = _phrase(number, entry.group(2).strip(), sets, emoji, set())
        for k in range(max(len(slot) for slot in slots)):
            words = (word for slot in slots for word in slot[k % len(slot)])
            found.append((entry.group(1), " ".join(words)))
    return tuple(found)


def _pattern(number: int, source: str) -> re.Pattern[str]:
    """A pattern line, compiled with whole-word edges and checked (choice 1)."""
    if not source:
        raise RuleError(number, "the pattern is empty")
    if _BACK_REFERENCE.search(source):
        raise RuleError(number, "the pattern has a back-reference, which is not allowed")
    if any(char.isupper() for char in _ESCAPE.sub("", source)):
        raise RuleError(
            number, "the pattern has a capital letter; messages are matched in small letters"
        )
    try:
        compiled = re.compile(rf"(?<![^\W_])(?:{source})(?![^\W_])")
    except re.error as error:
        raise RuleError(number, f"the pattern could not be read ({error.msg})") from None
    except RecursionError:
        raise RuleError(number, "the pattern could not be read (nested too deeply)") from None
    for length in _PROBE_LENGTHS:
        for base in _PROBE_BASES:
            probe = (base * length)[:length] + "!"
            if _too_slow(compiled, probe):
                raise RuleError(
                    number,
                    f"the pattern is too slow (over {SLOWEST_PATTERN_MS} ms on a test text); "
                    "write it more simply",
                )
    for probe in ("", " ", "a", "1", "a b", "ab 12 !", *(base * 4 for base in _PROBE_BASES)):
        found = compiled.search(probe)
        if found is not None and found.start() == found.end():
            raise RuleError(
                number,
                "the pattern can match nothing at all, so it would match everywhere",
            )
    return compiled


def _too_slow(compiled: re.Pattern[str], probe: str) -> bool:
    """Whether the pattern is over ``SLOWEST_PATTERN_MS`` on the probe every time it is
    timed, up to ``_PROBE_TIMINGS`` times."""
    for _ in range(_PROBE_TIMINGS):
        started = _probe_clock()
        compiled.search(probe)
        if (_probe_clock() - started) * 1000 <= SLOWEST_PATTERN_MS:
            return False
    return True


def _rule_id(name: str, category: str, canonical: str) -> str:
    digest = hashlib.sha256(f"{name}\0{category}\0{canonical}".encode()).hexdigest()
    return f"{name}-{digest[:8]}"
