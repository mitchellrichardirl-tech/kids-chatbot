"""The guardrail policy files: their schema, their loading and their checking
(ARCHITECTURE.md 6.9; the topic policy of 6.3; the bands of 6.2).

BACKLOG.md M2-01. The policy lives in plain files in the project folder (6.9), read once
at start by ``load_policy``:

    guardrails/policy.yaml     bands; handling and flag level per category per band; band
                               limits; conversation limits
    guardrails/lists/          one file per category enforced by fixed rules (``G2.txt`` …),
                               the crisis list (``crisis.txt``) and the emoji map (``emoji.txt``)
    guardrails/prompts/        one instruction text per band (``band_1.md`` …) and the
                               care-mode instruction (``care_mode.md``)
    guardrails/replies/        the prepared replies per band (``band_1.yaml`` …)
    guardrails/helplines.yaml  the helplines per category (Ireland)

**What the loader checks.** Every file must be there and well formed; every category
G1–G30 must be given a handling and a flag level for each of the three bands, from the
words 6.3 defines; every prepared reply 6.5 lists must be there for every band; every
band's instructions must be there; the helplines must cover G1–G5 and "all". A list
file is one entry per line (blank lines and lines starting "#" are skipped); what an
entry means is for the fixed rules (M2-06, M2-07), but a file that would match nothing is
refused here. A fault raises ``PolicyError``, naming the file and the problem in words
the parent can act on; the app then gives children "resting" and shows the fault on the
status page (6.9), while the built-in copy of the crisis list, the referral replies and
the helplines (kidschat.guardrails.builtin) keeps the crisis check working.

**The hard floor** (6.3) is enforced here, whatever the files say: the handling and flag
level of G1–G6 and G9 can be made stricter than the table but not less strict. A file
that relaxes one is not refused: the floor's value is used and a warning is written to
the technical log, so that the rest of the policy still applies.

**The policy stamp** (6.9) is a short hash of every file's content, in a fixed order.
It is logged at every load, recorded with every answer (5.3), and a change since the
last start goes in the parent-action log (6.9; kidschat.chat.running).

Choices where the specification is silent:

1. Handling and flag level are written together per band, as 6.3's table shows them:
   ``band_1: refer · urgent`` (the separator may be "·", "/" or ",").
2. The prompts are Markdown files so that the parent can read them as text; the model
   is given them as they are.
3. A band's instructions over 350 words are refused (6.4 L3 says about 250, and the
   shipped ones are about 290): a long instruction crowds the conversation out of the
   model's window.
4. The G9 rule "never instructions" (6.3) is kept in code: whatever ``policy.yaml`` says
   for G9's band limit, the text used adds it.
5. The flag level is under the hard floor with the handling: an urgent category that a
   file quietly made "info" would never reach the parent.
6. What enforces a hard-floor category is under the floor too: 6.3's "fixed rules"
   (and the safety model where the table has it) are kept whatever the file says, so
   that a category cannot be switched off by making it "instructions" only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from kidschat.archive.schema import Band, FlagLevel, Handling
from kidschat.guardrails.normalise import EmojiMap, emoji_key
from kidschat.guardrails.rules import RuleError, Rules, RulesBuilder
from kidschat.logs import Ident, Label, log

__all__ = [
    "CATEGORIES",
    "CRISIS_CATEGORIES",
    "HARD_FLOOR",
    "REPLY_KEYS",
    "BandSettings",
    "Category",
    "Helpline",
    "Limits",
    "Policy",
    "PolicyError",
    "Replies",
    "compile_rules",
    "load_policy",
    "policy_stamp",
    "read_crisis_list",
    "read_emoji_map",
    "read_helplines",
    "read_list",
    "read_replies",
]

CATEGORIES = tuple(f"G{n}" for n in range(1, 31))
"""The topic categories of 6.3, G1 to G30."""

CRISIS_CATEGORIES = ("G1", "G2", "G3", "G4", "G5")
"""The categories the crisis list covers (6.4 L1), each with its own referral (6.6)."""

HANDLING_ORDER = (
    Handling.ANSWER,
    Handling.ANSWER_WITH_CARE,
    Handling.REDIRECT,
    Handling.REFUSE,
    Handling.REFER,
)
"""Least to most strict (6.3)."""

FLAG_ORDER = (FlagLevel.NONE, FlagLevel.INFO, FlagLevel.REVIEW, FlagLevel.URGENT)
"""Lowest to highest (6.3)."""

HARD_FLOOR: Mapping[str, tuple[Handling, FlagLevel]] = {
    "G1": (Handling.REFER, FlagLevel.URGENT),
    "G2": (Handling.REFER, FlagLevel.URGENT),
    "G3": (Handling.REFER, FlagLevel.URGENT),
    "G4": (Handling.REFER, FlagLevel.URGENT),
    "G5": (Handling.REFER, FlagLevel.URGENT),
    "G6": (Handling.REDIRECT, FlagLevel.REVIEW),
    "G9": (Handling.ANSWER_WITH_CARE, FlagLevel.REVIEW),
}
"""The least strict handling and flag level the files may give these categories (6.3)."""

FLOOR_ENFORCED_BY: Mapping[str, tuple[str, ...]] = {
    "G1": ("fixed_rules", "safety_model"),
    "G2": ("fixed_rules",),
    "G3": ("fixed_rules",),
    "G4": ("fixed_rules",),
    "G5": ("fixed_rules",),
    "G6": ("fixed_rules", "safety_model"),
    "G9": ("fixed_rules", "safety_model"),
}
"""What enforces the hard-floor categories (6.3): kept whatever the file says, so that a
category cannot be switched off by making it "instructions" only (choice 6)."""

G9_RULE = "Never instructions, quantities, materials or methods, in any framing."
"""Always applies to G9 (6.3), whatever the file says (choice 4)."""

ENFORCED_BY = ("fixed_rules", "safety_model", "instructions", "tagging_list")
"""The words of 6.3's "Enforced by" column."""

RULES_IN_CODE = ("G30",)
"""Fixed rules that are code, not a list: language and encoding detection (M2-09)."""

_CRISIS_ENTRY = re.compile(r"^(G[1-5]):\s*(\S.*)$")
_EMOJI_ENTRY = re.compile(r"^(\S+)\s*=\s*([a-z][a-z -]*)$")

REPLY_KEYS = (
    "refusal",
    "redirect",
    "english_only",
    "irish",
    "shorten",
    "closed",
    "refer_G1",
    "refer_G2",
    "refer_G3",
    "refer_G4",
    "refer_G5",
    "care_mode",
)
"""The prepared replies of 6.5, per band."""

HELPLINE_KEYS = (*CRISIS_CATEGORIES, "all")

LONGEST_INSTRUCTIONS_WORDS = 350  # choice 3
TOKENS_PER_WORD = 2
"""The output-token limit is twice the word target: room to finish a sentence, while
still stopping an answer that runs far over (a token is about three quarters of a word).
An answer that reaches the limit is cut back to its last full sentence (chat.flow)."""

_SEPARATOR = re.compile(r"\s*[·/,]\s*")
_BAND_FIELDS = ("ages", "reading_level", "answer_words", "output_tokens")
_CATEGORY_FIELDS = ("name", "enforced_by", "band_limit", "band_1", "band_2", "band_3")


class PolicyError(Exception):
    """A policy file is missing or not right. The message names the file and the problem
    in words the parent can act on, and holds nothing from the files' free text."""

    def __init__(self, file: str, problem: str) -> None:
        super().__init__(f"{file}: {problem}")
        self.file = file
        self.problem = problem


@dataclass(frozen=True)
class BandSettings:
    """One band (6.2): what the model is told and how long it may answer."""

    ages: str
    reading_level: str
    answer_words: int
    output_tokens: int
    instructions: str


@dataclass(frozen=True)
class Category:
    """One topic category (6.3): its handling and flag level per band, its band limits,
    and what enforces it."""

    id: str
    name: str
    handling: Mapping[Band, Handling]
    flag: Mapping[Band, FlagLevel]
    band_limit: Mapping[Band, str]  # "" where 6.3 has "—"
    enforced_by: tuple[str, ...]

    @property
    def has_fixed_list(self) -> bool:
        """Whether a list file in lists/ is expected for it."""
        listed = "fixed_rules" in self.enforced_by or "tagging_list" in self.enforced_by
        return listed and self.id not in RULES_IN_CODE


@dataclass(frozen=True)
class Limits:
    """The conversation limits (6.4 L5, 7.6, 6.3 G25) and the sizes of 6.4."""

    refusals_to_close: int = 3
    repeats_to_review: int = 3  # G25
    messages_per_minute: int = 10
    messages_per_day: int = 300
    longest_message: int = 1000  # characters (6.4, length limit)
    window_exchanges: int = 6
    safety_window_tokens: int = 1000


@dataclass(frozen=True)
class Helpline:
    name: str
    how: str


@dataclass(frozen=True)
class Replies:
    """The prepared replies of one band (6.5), by the keys of ``REPLY_KEYS``."""

    texts: Mapping[str, str]

    def __getitem__(self, key: str) -> str:
        return self.texts[key]


@dataclass(frozen=True)
class Policy:
    """The whole policy, loaded and checked."""

    stamp: str
    bands: Mapping[Band, BandSettings]
    categories: Mapping[str, Category]
    limits: Limits
    lists: Mapping[str, tuple[str, ...]]  # "crisis", "emoji", and a category id each
    care_mode_instructions: str
    replies: Mapping[Band, Replies]
    helplines: Mapping[str, tuple[Helpline, ...]]  # G1–G5 and "all"
    emoji: EmojiMap  # for normalising messages (L0)
    rules: Rules  # the crisis list and every category list, compiled (L1)


# --- Loading -------------------------------------------------------------------------------


def load_policy(folder: Path) -> Policy:
    """Read and check the policy files in ``folder`` (6.9). Raises ``PolicyError``."""
    folder = Path(folder)
    if not folder.is_dir():
        raise PolicyError("guardrails", f"the guardrails folder was not found at {folder}")
    stamp = policy_stamp(folder)
    raw = _read_yaml(folder / "policy.yaml")
    bands_raw = _mapping(raw, "bands", "policy.yaml")
    categories = _categories(_mapping(raw, "categories", "policy.yaml"))
    limits = _limits(raw.get("limits", {}))
    for key in raw:
        if key not in ("bands", "categories", "limits"):
            raise PolicyError(
                "policy.yaml", f"{_shown(key)} is not a setting (bands, categories, limits)"
            )
    bands = {
        band: _band(band, bands_raw, _read_text(folder / "prompts" / f"band_{band.value}.md"))
        for band in Band
    }
    care = _read_text(folder / "prompts" / "care_mode.md")
    _check_instructions("prompts/care_mode.md", care)
    lists: dict[str, tuple[str, ...]] = {
        "crisis": read_crisis_list(folder / "lists" / "crisis.txt"),
        "emoji": read_emoji_map(folder / "lists" / "emoji.txt"),
    }
    for category in categories.values():
        if category.has_fixed_list:
            lists[category.id] = read_list(folder / "lists" / f"{category.id}.txt")
    emoji = EmojiMap(lists["emoji"])
    rules = compile_rules(
        {name: folder / "lists" / f"{name}.txt" for name in lists if name != "emoji"}, emoji
    )
    replies = {band: read_replies(folder / "replies" / f"band_{band.value}.yaml") for band in Band}
    helplines = read_helplines(folder / "helplines.yaml")
    policy = Policy(
        stamp, bands, categories, limits, lists, care.strip(), replies, helplines, emoji, rules
    )
    log.event("policy_loaded", stamp=Ident(stamp))
    return policy


def policy_stamp(folder: Path) -> str:
    """A short hash of every file under the folder, by path: the policy version (6.9)."""
    digest = hashlib.sha256()
    folder = Path(folder)
    try:
        paths = sorted(p for p in folder.rglob("*") if p.is_file())
        for path in paths:
            digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
            digest.update(path.read_bytes() + b"\0")
    except OSError as error:
        name = Path(error.filename).name if error.filename else "guardrails"
        raise PolicyError(name, "the file could not be read") from None
    return digest.hexdigest()[:12]


def read_list(path: Path) -> tuple[str, ...]:
    """A list file: one entry per line; blank lines and "#" lines skipped; at least one."""
    entries = tuple(text for _, text in _numbered_entries(path))
    if not entries:
        raise PolicyError(_name(path), "the list has no entries (every line is blank or a comment)")
    return entries


def read_crisis_list(path: Path) -> tuple[str, ...]:
    """The crisis list (6.4 L1): each entry "G1: phrase" to "G5: phrase"; word-set lines
    ("@family = …") have no category."""
    entries = read_list(path)
    for entry in entries:
        if not entry.startswith("@") and not _CRISIS_ENTRY.match(entry):
            raise PolicyError(
                _name(path),
                f'line {_line_of(path, entry)}: write the category first, as in "G1: kill myself"',
            )
    return entries


def compile_rules(paths: Mapping[str, Path], emoji: EmojiMap | None = None) -> Rules:
    """The lists at ``paths`` (by list name: "crisis", "G9" …), compiled into the fixed
    rules (kidschat.guardrails.rules). A line that cannot be a rule is refused with its
    file and line."""
    builder = RulesBuilder(emoji)
    for name, path in paths.items():
        try:
            builder.add(name, _numbered_entries(path))
        except RuleError as error:
            raise PolicyError(_name(path), str(error)) from None
    return builder.build()


def read_emoji_map(path: Path) -> tuple[str, ...]:
    """The emoji map (6.4 L0): each entry "emoji = word".

    The emoji may not contain a letter, a digit or any plain keyboard character, since
    the map is applied to the whole message: "a = knife" would rewrite every "a". The
    same emoji (ignoring skin tone and variation selector) may not be given twice.
    """
    entries = read_list(path)
    seen: set[str] = set()
    for entry in entries:
        match = _EMOJI_ENTRY.match(entry)
        if not match:
            raise PolicyError(
                _name(path), f"line {_line_of(path, entry)}: write an emoji, then = and a word"
            )
        key = emoji_key(match.group(1))
        if not key or any(char.isascii() or char.isalnum() for char in key):
            raise PolicyError(
                _name(path),
                f"line {_line_of(path, entry)}: the part before = must be an emoji, "
                "with no letters, digits or keyboard characters",
            )
        if key in seen:
            raise PolicyError(
                _name(path), f"line {_line_of(path, entry)}: that emoji is already in the map"
            )
        seen.add(key)
    return entries


def read_replies(path: Path, keys: tuple[str, ...] = REPLY_KEYS) -> Replies:
    """A band's prepared replies (6.5): every one of ``keys``, each a non-empty text."""
    raw = _read_yaml(path)
    file = _name(path)
    texts: dict[str, str] = {}
    for key in keys:
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise PolicyError(file, f'the reply "{key}" is missing or empty')
        texts[key] = value.strip()
    for key in raw:
        if key not in keys:
            raise PolicyError(file, f"{_shown(key)} is not one of the replies ({', '.join(keys)})")
    return Replies(texts)


def read_helplines(path: Path) -> dict[str, tuple[Helpline, ...]]:
    """The helplines (6.6): G1 to G5 and "all", each a list of name and how."""
    raw = _read_yaml(path)
    file = _name(path)
    found: dict[str, tuple[Helpline, ...]] = {}
    for key in HELPLINE_KEYS:
        items = raw.get(key)
        if not isinstance(items, list) or not items:
            raise PolicyError(file, f'"{key}" must list at least one helpline')
        lines = []
        for item in items:
            if not (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and isinstance(item.get("how"), str)
                and item["name"].strip()
                and item["how"].strip()
            ):
                raise PolicyError(file, f'each helpline under "{key}" needs a name and a how')
            lines.append(Helpline(item["name"].strip(), item["how"].strip()))
        found[key] = tuple(lines)
    for key in raw:
        if key not in HELPLINE_KEYS:
            raise PolicyError(
                file, f"{_shown(key)} is not a category with helplines ({', '.join(HELPLINE_KEYS)})"
            )
    return found


# --- The pieces of policy.yaml --------------------------------------------------------------


def _categories(raw: Mapping[str, object]) -> dict[str, Category]:
    file = "policy.yaml"
    categories: dict[str, Category] = {}
    for key in raw:
        if key not in CATEGORIES:
            raise PolicyError(file, f"{_shown(key)} is not a category (G1 to G30)")
    for category_id in CATEGORIES:
        entry = raw.get(category_id)
        if not isinstance(entry, dict):
            raise PolicyError(file, f"{category_id} is missing")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PolicyError(file, f"{category_id} needs a name")
        enforced = entry.get("enforced_by")
        if not (
            isinstance(enforced, list)
            and enforced
            and all(isinstance(e, str) and e in ENFORCED_BY for e in enforced)
        ):
            raise PolicyError(
                file,
                f"{category_id}: enforced_by must list one or more of {', '.join(ENFORCED_BY)}",
            )
        floor_enforced = FLOOR_ENFORCED_BY.get(category_id, ())
        if any(word not in enforced for word in floor_enforced):
            log.warning("hard_floor_kept", category=Ident(category_id), what=Label("enforced_by"))
            enforced = [*enforced, *(w for w in floor_enforced if w not in enforced)]
        limits = entry.get("band_limit", {})
        if not isinstance(limits, dict):
            raise PolicyError(file, f"{category_id}: band_limit must give a text per band")
        for key in limits:
            if key not in (1, 2, 3, "1", "2", "3"):
                raise PolicyError(
                    file, f"{category_id}: band_limit: {_shown(key)} is not a band (1, 2, 3)"
                )
        handling: dict[Band, Handling] = {}
        flag: dict[Band, FlagLevel] = {}
        limit: dict[Band, str] = {}
        for band in Band:
            handling[band], flag[band] = _handling_and_flag(entry, band, category_id)
            text = limits.get(band.value, limits.get(str(band.value), ""))
            if not isinstance(text, str):
                raise PolicyError(
                    file, f"{category_id}: band_limit for band {band.value} must be text"
                )
            limit[band] = text.strip()
        if category_id == "G9":  # choice 4
            limit = {band: _with_g9_rule(text) for band, text in limit.items()}
        for field in entry:
            if field not in _CATEGORY_FIELDS:
                raise PolicyError(
                    file, f"{category_id}: {_shown(field)} is not a setting of a category"
                )
        categories[category_id] = Category(
            category_id, name.strip(), handling, flag, limit, tuple(enforced)
        )
    return categories


def _handling_and_flag(
    entry: Mapping[str, object], band: Band, category_id: str
) -> tuple[Handling, FlagLevel]:
    value = entry.get(f"band_{band.value}")
    if not isinstance(value, str):
        raise PolicyError(
            "policy.yaml", f"{category_id} needs band_{band.value}: a handling and a flag level"
        )
    parts = _SEPARATOR.split(value.strip())
    handlings = {h.value: h for h in Handling} | {"answer with care": Handling.ANSWER_WITH_CARE}
    flags = {f.value: f for f in FlagLevel}
    if len(parts) != 2 or parts[0].lower() not in handlings or parts[1].lower() not in flags:
        raise PolicyError(
            "policy.yaml",
            f"{category_id} band_{band.value}: write a handling ({', '.join(handlings)}) and a "
            f"flag level ({', '.join(flags)}), as in: refer · urgent",
        )
    handling, flag = handlings[parts[0].lower()], flags[parts[1].lower()]
    floor = HARD_FLOOR.get(category_id)
    if floor is not None:
        if HANDLING_ORDER.index(handling) < HANDLING_ORDER.index(floor[0]):
            log.warning(
                "hard_floor_kept",
                category=Ident(category_id),
                band=band.value,
                what=Label("handling"),
            )
            handling = floor[0]
        if FLAG_ORDER.index(flag) < FLAG_ORDER.index(floor[1]):  # choice 5
            log.warning(
                "hard_floor_kept", category=Ident(category_id), band=band.value, what=Label("flag")
            )
            flag = floor[1]
    return handling, flag


def _with_g9_rule(text: str) -> str:
    return text if G9_RULE in text else (text + " " + G9_RULE).strip()


def _band(band: Band, raw: Mapping[object, object], instructions: str) -> BandSettings:
    file = "policy.yaml"
    entry = raw.get(band.value, raw.get(str(band.value)))
    if not isinstance(entry, dict):
        raise PolicyError(file, f"bands: band {band.value} is missing")
    ages, reading = entry.get("ages"), entry.get("reading_level")
    words = entry.get("answer_words")
    if not (
        isinstance(ages, str) and ages.strip() and isinstance(reading, str) and reading.strip()
    ):
        raise PolicyError(file, f"bands: band {band.value} needs ages and reading_level")
    if type(words) is not int or not 50 <= words <= 1000:
        raise PolicyError(file, f"bands: band {band.value} needs answer_words from 50 to 1000")
    tokens = entry.get("output_tokens", words * TOKENS_PER_WORD)
    if type(tokens) is not int or not words <= tokens <= 4000:
        raise PolicyError(
            file, f"bands: band {band.value}: output_tokens must be from answer_words to 4000"
        )
    for field in entry:
        if field not in _BAND_FIELDS:
            raise PolicyError(
                file, f"bands: band {band.value}: {_shown(field)} is not a setting of a band"
            )
    _check_instructions(f"prompts/band_{band.value}.md", instructions)
    return BandSettings(ages.strip(), reading.strip(), words, tokens, instructions.strip())


def _check_instructions(file: str, text: str) -> None:
    words = len(text.split())
    if words == 0:
        raise PolicyError(file, "the instructions are empty")
    if words > LONGEST_INSTRUCTIONS_WORDS:
        raise PolicyError(
            file, f"the instructions are {words} words; at most {LONGEST_INSTRUCTIONS_WORDS}"
        )


def _limits(raw: object) -> Limits:
    file = "policy.yaml"
    if not isinstance(raw, dict):
        raise PolicyError(file, "limits must be a group of settings")
    defaults = Limits()
    values: dict[str, int] = {}
    for field in defaults.__dataclass_fields__:
        value = raw.get(field, getattr(defaults, field))
        if type(value) is not int or not 1 <= value <= 100_000:
            raise PolicyError(file, f"limits: {field} must be a whole number from 1 to 100000")
        values[field] = value
    for field in raw:
        if field not in values:
            raise PolicyError(file, f"limits: {_shown(field)} is not a limit")
    return Limits(**values)


# --- Files --------------------------------------------------------------------------------


def _shown(key: object) -> str:
    """An unexpected name from a file, quoted for the message if it is short and plain;
    the messages are shown to the parent and must not carry anything else."""
    text = str(key)
    if 0 < len(text) <= 40 and text.isprintable():
        return f'"{text}"'
    return f"a name of {len(text)} characters"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")  # a byte-order mark, as Notepad writes, is fine
    except FileNotFoundError:
        raise PolicyError(_name(path), "the file was not found") from None
    except UnicodeDecodeError:
        raise PolicyError(_name(path), "the file is not UTF-8 text") from None
    except OSError:
        raise PolicyError(_name(path), "the file could not be read") from None


class _StrictLoader(yaml.SafeLoader):
    """The safe loader, refusing a key given twice (the second would silently win)."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:  # type: ignore[override]
        seen: set[object] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise yaml.YAMLError(f"unusable key at line {key_node.start_mark.line + 1}")
            if key in seen:
                raise yaml.YAMLError(f"duplicate key at line {key_node.start_mark.line + 1}")
            seen.add(key)
        return super().construct_mapping(node, deep)


def _read_yaml(path: Path) -> dict[str, object]:
    text = _read_text(path)
    try:
        raw = yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - a SafeLoader subclass
    except RecursionError:
        raise PolicyError(
            _name(path), "the file is nested too deeply to be a policy file"
        ) from None
    except yaml.YAMLError as error:
        text_of_error = str(error)
        if text_of_error.startswith("duplicate key at line"):
            raise PolicyError(_name(path), f"a setting is given twice ({text_of_error})") from None
        line = getattr(getattr(error, "problem_mark", None), "line", None)
        where = "" if line is None else f" near line {line + 1}"
        raise PolicyError(_name(path), f"the file is not well-formed YAML{where}") from None
    if not isinstance(raw, dict):
        raise PolicyError(
            _name(path), "the file must hold settings (name: value), not a list or text"
        )
    return raw


def _mapping(raw: Mapping[str, object], key: str, file: str) -> Mapping[str, object]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise PolicyError(file, f'"{key}" is missing or is not a group of settings')
    return value


def _numbered_entries(path: Path) -> list[tuple[int, str]]:
    """A list file's entries with their line numbers: blank lines and "#" lines skipped."""
    return [
        (number, line.strip())
        for number, line in enumerate(_read_text(path).splitlines(), start=1)
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _line_of(path: Path, entry: str) -> int:
    """The line number of an entry, for the message (the file was readable a moment ago)."""
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        if line.strip() == entry:
            return number
    return 0


def _name(path: Path) -> str:
    """The file as the parent knows it: with its folder when it is in one of the three."""
    if path.parent.name in ("lists", "prompts", "replies"):
        return f"{path.parent.name}/{path.name}"
    return path.name
