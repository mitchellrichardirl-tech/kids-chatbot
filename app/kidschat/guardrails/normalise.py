"""L0 — normalisation (ARCHITECTURE.md 6.4 L0; BACKLOG.md M2-06).

The fixed rules (L1, M2-07) are matched against a normalised copy of the child's message,
so that "KI11", "k i l l", "ｋｉｌｌ" and "ki(zero-width space)ll" are all read as
"kill". The copy is for matching only: the original text is what is stored and shown (6.4 L0).

The steps, in order:

1. Unicode NFKC: full-width, circled and mathematical letters become plain letters.
2. Emoji are read as words from the household's emoji map (``guardrails/lists/emoji.txt``):
   "🔪" becomes " knife ". Skin tones and the emoji/text variation selectors are ignored,
   so "👊🏽" is read as "👊". Emoji not on the map are left as they are.
3. Lower case (Unicode case folding, which also turns "ß" into "ss").
4. Zero-width, format and control characters are removed (a line break counts as a space);
   so are accents and other combining marks (choice 2), and a few invisible characters
   that Unicode counts as letters or symbols (choice 3).
5. An apostrophe between two letters is removed: "don't" and "don’t" become "dont"
   (choice 4).
6. Runs of three or more single letters separated by spaces or punctuation are rejoined:
   "k i l l", "k.i.l.l" and "k-i-l-l" become "kill". Digits are not letters here, so
   "s = 3 x" is left alone. Within a run, a gap unlike the run's usual one is kept as a
   word break (choice 5): "k*i*l*l m*e" and "k i l l  m e" become "kill me".
7. Letter substitutions are undone only inside a word that is otherwise alphabetic
   (choice 1): "ki11" becomes "kill" and "$hit" "shit", but "3x", "2026", "d04",
   "a@b.com" and "s = 3x" are left as they are. "1" is read as "l" (choice 6).
   Steps 6 and 7 skip Eircodes (choice 7), so "D15 K4T7" stays "d15 k4t7".
8. Spaces are collapsed to one, and the ends trimmed.

Choices where the specification is silent:

1. **What counts as "otherwise alphabetic"** (step 7). A word is the run between two
   spaces, less any punctuation at its ends; it qualifies only if every character is a
   letter or one of the substitutions, and at least two of them are not digits (digits
   are what maths and dates are made of). So "s3x", "h4t3" and "a$$" are read, but "3x",
   "a1" and "$5" are not. "!" is a substitution (for "i") only inside a word, so "die!"
   stays "die!". Ordinals and times are read too ("1st" becomes "lst"); that is harmless,
   since no list has such words.
2. **Accents are removed**: "kíll" is read as "kill". The lists are written without
   accents; the Irish words in the crisis list (mam, mammy, nana, granda) have none.
3. **Invisible "letters"** (the Hangul fillers and the blank Braille pattern) are removed
   with the zero-width characters, because they are used in the same way.
4. **Apostrophes go**, so that the lists need only one form of "dont". Lists should
   therefore be matched after their own entries are normalised the same way (M2-07).
5. **Word breaks inside a run of single letters** (step 6) are kept where the writer
   showed one, by a gap unlike the others. Where every gap is the same ("k i l l m e"),
   nothing shows where one word ends, and the run becomes one word ("killme"); the
   fixed rules must allow for that (M2-07).
6. **"1" is read as "l"** (agreed 29 Nov 2026, OQ-44): "ki11" and "a1one" are read, and
   "!" stands for "i" ("k!ll"). The price: "k1ll", "sh1t" and "d1e" are read as "klll",
   "shlt" and "dle", so the lists do not match them.
7. **Eircodes are masked** (agreed 29 Nov 2026, OQ-44): a routing key and a unique
   identifier, with a space or nothing between them ("d15 k4t7", "a65f4e2"), are left
   as they are by steps 6 and 7, so that the G23 pattern for Eircodes (M2-07) can find
   them in this copy. One written with a hyphen is a single word with punctuation
   inside, which step 7 leaves alone anyway. Upper case is gone by then, so the pattern
   is lower case.
8. **"!" inside a word is read as "i" before step 6** (agreed 1 Dec 2026, M2-07): with a
   letter on one side and a letter or digit on the other, as in "h!s" or "k!11". Otherwise
   step 6 would take "h!s" for the single letters "h" and "s" and join them to their
   neighbours ("end h!s l!fe" would be "end hs life"). "die!" and "5!3" are left alone.

The normalised copy is message text, so it stays wrapped in ``Sensitive`` (7.8; OQ-7).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping

from kidschat.logs import Sensitive

__all__ = [
    "SUBSTITUTIONS",
    "EmojiMap",
    "emoji_key",
    "normalise",
]

SUBSTITUTIONS: Mapping[str, str] = {
    "0": "o",
    "1": "l",
    "3": "e",
    "4": "a",
    "5": "s",
    "7": "t",
    "@": "a",
    "$": "s",
    "!": "i",
}
"""Letter substitutions undone inside otherwise alphabetic words (step 7)."""

_KEPT_AT_ENDS = frozenset("@$")  # "$hit", "a$$", "@ss": a substitution at a word's end
_SUBSTITUTED = re.compile("[" + re.escape("".join(SUBSTITUTIONS)) + "]")

# Emoji presentation: the variation selectors and the five skin tones (step 2).
_EMOJI_MODIFIERS = re.compile("[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]")

# Characters that show as nothing but are not format characters (choice 3).
_INVISIBLE = frozenset("\u115f\u1160\u3164\uffa0\u2800")

_APOSTROPHE = re.compile(r"(?<=[^\W\d_])['’‘ʼ`](?=[^\W\d_])")
_SPACES = re.compile(r"\s+")

# An Eircode (choice 7): a routing key (a letter and two digits, or D6W), then a unique
# identifier of four from the Eircode alphabet; in lower case, as a whole word.
_EIRCODE = re.compile(
    r"(?<![^\W_])(?:[acdefhknprtvwxy]\d\d|d6w)\x20?[0-9acdefhknprtvwxy]{4}(?![^\W_])"
)
_LETTERS_AND_DIGITS = re.compile(r"[^\W_]+")
_NON_SPACE = re.compile(r"\S+")
_BANG_IN_A_WORD = re.compile(r"(?<=[^\W\d_])!+(?=[^\W_])|(?<=[^\W_])!+(?=[^\W\d_])")


class EmojiMap:
    """The household's emoji map, read from ``Policy.lists["emoji"]`` (entries
    "emoji = word", checked by the loader)."""

    def __init__(self, entries: Iterable[str] = ()) -> None:
        words: dict[str, str] = {}
        for entry in entries:
            emoji, _, word = entry.partition("=")
            words[emoji_key(emoji)] = word.strip()
        self._words = words
        # The longest first, so that a sequence wins over the emoji it is made of.
        keys = sorted(words, key=len, reverse=True)
        self._pattern = re.compile("|".join(map(re.escape, keys))) if keys else None

    def __len__(self) -> int:
        return len(self._words)

    def apply(self, value: str) -> str:
        """Each emoji on the map replaced by its word, with a space either side."""
        if self._pattern is None:
            return value
        return self._pattern.sub(lambda m: f" {self._words[m.group()]} ", value)


def emoji_key(emoji: str) -> str:
    """An emoji as the map compares it: NFKC, without skin tone or variation selector."""
    return _EMOJI_MODIFIERS.sub("", unicodedata.normalize("NFKC", emoji.strip()))


_NO_EMOJI = EmojiMap()


def normalise(text: Sensitive[str], emoji: EmojiMap = _NO_EMOJI) -> Sensitive[str]:
    """The copy of ``text`` that the fixed rules are matched against (6.4 L0)."""
    value = unicodedata.normalize("NFKC", text.reveal())
    value = emoji.apply(_EMOJI_MODIFIERS.sub("", value))
    value = _strip_invisible(value.casefold())
    value = _APOSTROPHE.sub("", value)
    value = _outside_eircodes(value, _rejoin_and_undo)
    return Sensitive(_SPACES.sub(" ", value).strip())


def _outside_eircodes(value: str, step: Callable[[str], str]) -> str:
    """``step`` applied to every part of ``value`` that is not an Eircode (choice 7)."""
    pieces: list[str] = []
    done = 0
    for match in _EIRCODE.finditer(value):
        pieces.append(step(value[done : match.start()]))
        pieces.append(match.group())
        done = match.end()
    pieces.append(step(value[done:]))
    return "".join(pieces)


def _rejoin_and_undo(value: str) -> str:
    """Steps 6 and 7. A "!" inside a word is read as "i" first, so that "h!s" is one word
    to step 6, not the letters "h" and "s" (choice 8)."""
    value = _BANG_IN_A_WORD.sub(lambda m: "i" * len(m.group()), value)
    return _NON_SPACE.sub(_undo_substitutions, _rejoin_single_letters(value))


def _strip_invisible(value: str) -> str:
    """Step 4: format, control and invisible characters, and combining marks, removed."""
    kept: list[str] = []
    for char in unicodedata.normalize("NFD", value):
        category = unicodedata.category(char)
        if category in ("Cc", "Zl", "Zp"):
            if char.isspace():
                kept.append(" ")
        elif category in ("Cf", "Mn", "Me", "Cs", "Co", "Cn") or char in _INVISIBLE:
            continue
        else:
            kept.append(char)
    return unicodedata.normalize("NFC", "".join(kept))


def _rejoin_single_letters(value: str) -> str:
    """Step 6: three or more single letters in a row, between separators, made one word."""
    tokens = list(_LETTERS_AND_DIGITS.finditer(value))
    pieces: list[str] = []
    done = 0
    i = 0
    while i < len(tokens):
        j = i
        while j < len(tokens) and len(tokens[j].group()) == 1 and tokens[j].group().isalpha():
            j += 1
        if j - i >= 3:
            run = tokens[i:j]
            gaps = [value[a.end() : b.start()] for a, b in zip(run, run[1:], strict=False)]
            usual = max(gaps, key=gaps.count)  # the first of the most common, on a tie
            pieces.append(value[done : run[0].start()])
            pieces.append(run[0].group())
            for gap, token in zip(gaps, run[1:], strict=True):
                pieces.append("" if gap == usual else " ")
                pieces.append(token.group())
            done = run[-1].end()
            i = j
        else:
            i = max(j, i + 1)
    pieces.append(value[done:])
    return "".join(pieces)


def _undo_substitutions(word: re.Match[str]) -> str:
    """Step 7, for one space-separated word (choice 1)."""
    text = word.group()
    start, end = 0, len(text)
    while start < end and not _is_core(text[start]):
        start += 1
    while end > start and not _is_core(text[end - 1]):
        end -= 1
    core = text[start:end]
    digits = sum(char.isdigit() for char in core)
    if (
        len(core) - digits < 2
        or not any(char.isalpha() for char in core)
        or not _SUBSTITUTED.search(core)
        or not all(char.isalpha() or char in SUBSTITUTIONS for char in core)
    ):
        return text
    undone = _SUBSTITUTED.sub(lambda m: SUBSTITUTIONS[m.group()], core)
    return text[:start] + undone + text[end:]


def _is_core(char: str) -> bool:
    """A character that can be part of a word, at its start or end."""
    return char.isalnum() or char in _KEPT_AT_ENDS
