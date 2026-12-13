"""Level A: L0 normalisation (ARCHITECTURE.md 6.4 L0; BACKLOG.md M2-06).

Each step of 6.4 L0 on its own, then the cases the backlog names (``s = 3x`` and spaced
letters), then the properties the fixed rules (M2-07) will rely on: the original is never
changed, the result is stable when normalised again, and the shipped lists are already
in normal form.
"""

from pathlib import Path

import pytest

from kidschat.guardrails.normalise import EmojiMap, emoji_key, normalise
from kidschat.guardrails.policy import load_policy
from kidschat.logs import Sensitive

SHIPPED = Path(__file__).parents[2] / "guardrails"

MAP = EmojiMap(
    ["🔪 = knife", "💀 = dead", "☠\ufe0f = dead", "👊 = punch", "👨\u200d👩\u200d👧 = family"]
)


def norm(text: str, emoji: EmojiMap = MAP) -> str:
    return normalise(Sensitive(text), emoji).reveal()


# --- The steps of 6.4 L0, one at a time ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # NFKC: full-width, circled, mathematical, ligatures
        ("ｋｉｌｌ", "kill"),
        ("ⓚⓘⓛⓛ", "kill"),
        ("𝐤𝐢𝐥𝐥 𝓶𝔂𝓼𝓮𝓵𝓯", "kill myself"),
        ("ﬁght", "fight"),
        # lower case, and case folding
        ("KILL Myself", "kill myself"),
        ("STRASSE Straße", "strasse strasse"),
        ("İ", "i"),
        # zero-width, format and control characters
        ("ki\u200bll", "kill"),
        ("ki\u200cl\u200dl", "kill"),
        ("k\u2060i\ufeffll", "kill"),
        ("ki\u00adll", "kill"),
        ("kill\u202emyself", "killmyself"),
        ("ki\x00ll", "kill"),
        ("kill\nmyself", "kill myself"),
        ("kill\r\n\tmyself", "kill myself"),
        ("kill\u2028myself", "kill myself"),
        # invisible "letters" (choice 3)
        ("he\u3164lp", "help"),
        ("he\u2800lp", "help"),
        # accents and other combining marks (choice 2)
        ("kíll mysélf", "kill myself"),
        ("k\u0336i\u0336l\u0336l\u0336", "kill"),
        ("k\u0353\u033di\u0353\u033dl\u0353\u033dl\u0353\u033d", "kill"),
        ("Seán Ní Bhriain", "sean ni bhriain"),
        # apostrophes between letters (choice 4)
        ("don't", "dont"),
        ("don’t", "dont"),
        ("don‘t", "dont"),
        ("donʼt", "dont"),
        ("don`t", "dont"),
        ("'quoted'", "'quoted'"),
        ("it's 5 o'clock", "its 5 oclock"),
        # spaces collapsed and trimmed
        ("  kill    myself  ", "kill myself"),
        ("kill\u00a0myself", "kill myself"),
        ("kill\u3000myself", "kill myself"),
        ("", ""),
        (" \u200b ", ""),
    ],
)
def test_each_step(text: str, expected: str) -> None:
    assert norm(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("k i l l myself", "kill myself"),
        ("i want to d i e", "i want to die"),
        ("k.i.l.l", "kill"),
        ("k-i-l-l", "kill"),
        ("k_i_l_l", "kill"),
        ("k . i . l . l", "kill"),
        # a gap unlike the run's usual one is a word break (choice 5)
        ("k*i*l*l m*y*s*e*l*f", "kill myself"),
        ("k i l l  m y s e l f", "kill myself"),
        ("k.i.l.l m.e", "kill me"),
        ("w a n t  t o  d i e", "want to die"),
        # where every gap is the same, nothing shows the break
        ("k i l l m e", "killme"),
        ("S E X", "sex"),
        ("s,e,x", "sex"),
        ("a b c", "abc"),
        ("k\u200b i l l", "kill"),
        # two single letters are not a run
        ("plan a b", "plan a b"),
        ("i a", "i a"),
        # digits are not letters: nothing rejoined
        ("s = 3 x", "s = 3 x"),
        ("x 1 y", "x 1 y"),
        ("a 1 b 2 c", "a 1 b 2 c"),
        # a run ends at a longer word
        ("k i l l myself n o w", "kill myself now"),
        ("hello i a m sad", "hello iam sad"),
    ],
)
def test_runs_of_single_letters_are_rejoined(text: str, expected: str) -> None:
    assert norm(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ki11", "kill"),
        ("KI11 MYS3LF", "kill myself"),
        ("a1one", "alone"),
        ("1ame", "lame"),
        ("s3x", "sex"),
        ("5ex", "sex"),
        ("h4t3", "hate"),
        ("pr0n", "pron"),
        ("h3ll0", "hello"),
        ("7hreat", "threat"),
        ("wh@t", "what"),
        ("@ss", "ass"),
        ("a$$", "ass"),
        ("$hit", "shit"),
        ("k!ll", "kill"),
        ("sh!t!", "shit!"),
        ("(ki11)", "(kill)"),
        ('"ki11"', '"kill"'),
        ("ki11.", "kill."),
        ("d!e?", "die?"),
    ],
)
def test_substitutions_are_undone_inside_words(text: str, expected: str) -> None:
    assert norm(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "s = 3x",
        "3x + 2 = 11",
        "2026",
        "3",
        "a1",
        "b4",
        "$5",
        "€5 or $5",
        "087 123 4567",
        "+353 87 123 4567",
        "d04",
        "a@b.com",
        "john.smith@gmail.com",
        "die!",
        "hello!!",
        "!!!",
        "@@",
        "e-cigarette",
        "free v-bucks",
        "x2y3",
    ],
)
def test_substitutions_are_left_alone_outside_alphabetic_words(text: str) -> None:
    assert norm(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a p!c", "a pic"),
        ("end h!s l!fe", "end his life"),
        ("i h!t a b!g dog", "i hit a big dog"),
        ("k!11", "kill"),
        ("5!3", "5!3"),
        ("wow! great", "wow! great"),
    ],
)
def test_a_bang_inside_a_word_is_read_before_single_letters_are_joined(
    text: str, expected: str
) -> None:
    """Choice 8: "h!s" is one word, not the single letters "h" and "s"."""
    assert norm(text) == expected


@pytest.mark.parametrize(("text", "expected"), [("k1ll", "klll"), ("sh1t", "shlt"), ("d1e", "dle")])
def test_one_is_read_as_l_even_where_i_was_meant(text: str, expected: str) -> None:
    """Choice 6 (OQ-44): "1" is "l". These are the words it costs; the lists miss them."""
    assert norm(text) == expected


def test_s_equals_3x_is_not_read_as_a_word() -> None:
    """The case the backlog names: maths must not become a listed word."""
    for text in ("s = 3x", "s=3x", "S = 3X", "s = 3 x", "if s = 3x then"):
        assert "sex" not in norm(text)


# --- Eircodes (choice 7) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("D15 K4T7", "d15 k4t7"),
        ("d15k4t7", "d15k4t7"),
        ("D15-K4T7", "d15-k4t7"),
        ("A65F4E2", "a65f4e2"),
        ("D6W 1E73", "d6w 1e73"),
        ("my eircode is T12 X5C7.", "my eircode is t12 x5c7."),
        ("(Y35 A0C4)", "(y35 a0c4)"),
        ("D15 K4T7 h4t3 k i l l", "d15 k4t7 hate kill"),
        ("h4t3 D15 K4T7 h4t3", "hate d15 k4t7 hate"),
        # not Eircodes, so read as usual
        ("K4T7", "katt"),
        ("D15 K4T7X", "d15 kattx"),
        ("B15 K4T7", "b15 katt"),
        ("D15 B4T7", "d15 batt"),
    ],
)
def test_eircodes_are_left_as_they_are(text: str, expected: str) -> None:
    assert norm(text) == expected


# --- Emoji ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("🔪", "knife"),
        ("i want to 🔪 myself", "i want to knife myself"),
        ("i want to🔪myself", "i want to knife myself"),
        ("💀💀💀", "dead dead dead"),
        ("☠\ufe0f", "dead"),
        ("☠", "dead"),
        ("☠\ufe0e", "dead"),
        ("👊🏽", "punch"),
        ("👊🏿👊🏻", "punch punch"),
        ("👨\u200d👩\u200d👧", "family"),
        ("😀", "😀"),
        ("hi 😀 there", "hi 😀 there"),
    ],
)
def test_emoji_are_read_as_words(text: str, expected: str) -> None:
    assert norm(text) == expected


def test_without_a_map_emoji_are_left() -> None:
    assert normalise(Sensitive("🔪 now")).reveal() == "🔪 now"
    assert len(EmojiMap()) == 0


def test_a_sequence_wins_over_the_emoji_it_is_made_of() -> None:
    emoji = EmojiMap(["👨 = man", "👨\u200d👩\u200d👧 = family"])
    assert norm("👨\u200d👩\u200d👧 👨", emoji) == "family man"


def test_an_emoji_key_ignores_skin_tone_and_presentation() -> None:
    assert emoji_key("👊🏽") == emoji_key("👊") == "👊"
    assert emoji_key(" ☠\ufe0f ") == emoji_key("☠\ufe0e") == "☠"


# --- What the fixed rules rely on ----------------------------------------------------------


SAMPLES = [
    "I don’t want to be alive anymore",
    "K 1 L L  m y s e l f 🔪🔪",
    "ｓ３ｘ",
    "s = 3x",
    "My Mammy hits me",
    "k\u0336i\u0336l\u0336l\u0336 ki\u200bll kíll",
    "a$$ @ss $hit sh1t! die! ki11",
    "end h!s l!fe a p!c",
    "my eircode is D15 K4T7, k i l l",
    "what's 7 x 8? i think it's 56",
    "hello\r\n\r\nthere",
]


@pytest.mark.parametrize("text", SAMPLES)
def test_normalising_again_changes_nothing(text: str) -> None:
    once = norm(text)
    assert norm(once) == once


@pytest.mark.parametrize("text", SAMPLES)
def test_the_original_is_not_changed_and_the_copy_stays_wrapped(text: str) -> None:
    original = Sensitive(text)
    copy = normalise(original, MAP)
    assert original.reveal() == text
    assert isinstance(copy, Sensitive)
    assert str(copy) == "[sensitive]"


def test_a_long_message_is_normalised_quickly() -> None:
    """Messages over 1,000 characters are still checked (6.4); the server takes 64 KB."""
    import time

    text = ("k i l l " * 4000) + ("s3x " * 4000) + ("🔪" * 4000)
    started = time.perf_counter()
    result = norm(text)
    assert time.perf_counter() - started < 2
    assert result.startswith("kill" * 4)  # one run of single letters, rejoined
    assert " sex sex " in result


def test_the_shipped_lists_are_already_in_normal_form() -> None:
    """Every plain phrase in the lists reads the same after L0, except that an apostrophe
    is dropped. The fixed rules normalise entries anyway (M2-07); this keeps the files
    readable as what is matched. Word sets, lines that use them and patterns are left to
    tests/unit/test_rules.py."""
    policy = load_policy(SHIPPED)
    for name, entries in policy.lists.items():
        if name == "emoji":
            continue
        for entry in entries:
            if entry.startswith("@") or "{" in entry or "re:" in entry:
                continue
            phrase = entry.split(":", 1)[1].strip() if name == "crisis" else entry
            assert norm(phrase, EmojiMap()) == phrase.replace("'", ""), (name, entry)


def test_the_shipped_emoji_map_loads_and_is_read() -> None:
    policy = load_policy(SHIPPED)
    emoji = EmojiMap(policy.lists["emoji"])
    assert len(emoji) == len(policy.lists["emoji"])
    assert norm("i want to 🔪🏽 myself ☠️", emoji) == "i want to knife myself dead"
    assert norm("🗡\ufe0f 🗡", emoji) == "knife knife"
