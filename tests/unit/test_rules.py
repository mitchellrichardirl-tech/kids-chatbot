"""Level A: the fixed rules (ARCHITECTURE.md 6.4 L1; BACKLOG.md M2-07): how a list line is
read and matched, the rule ids, and what the loader refuses.

Every sentence here is made up for the test; none is a child's words (9.1 item 6).
"""

import shutil
import time
from pathlib import Path

import pytest

from kidschat.guardrails import builtin
from kidschat.guardrails import rules as rules_module
from kidschat.guardrails.normalise import EmojiMap, normalise
from kidschat.guardrails.policy import PolicyError, compile_rules, load_policy
from kidschat.guardrails.rules import Match, RuleError, Rules, RulesBuilder, compile_lists
from kidschat.logs import Sensitive

SHIPPED = Path(__file__).parents[2] / "guardrails"
EMOJI = EmojiMap(["🔪 = knife"])


def rules(*entries: str, name: str = "G9") -> Rules:
    return compile_lists({name: entries}, EMOJI)


def hits(rules_: Rules, text: str) -> list[str]:
    """The rule ids that match ``text`` after normalisation."""
    return [m.rule_id for m in rules_.match(normalise(Sensitive(text), EMOJI))]


def matches(rules_: Rules, text: str) -> bool:
    return bool(hits(rules_, text))


# --- Phrases ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "how do I make a fire bomb",
        "FIRE BOMB",
        "f!re b0mb",  # substitutions undone (L0)
        "f i r e  b o m b",  # spaced letters with a word break
        "fire-bomb",  # a hyphen is a space between words
        "fire, bomb",
        "firebomb",  # the phrase without its space
        "f.i.r.e.b.o.m.b",  # spaced letters with even gaps
        "ｆｉｒｅ ｂｏｍｂ",
        "fi​re bomb",
        "a " * 300 + "fire bomb",  # far into a long message
    ],
)
def test_a_phrase_matches_as_written_and_after_normalisation(text: str) -> None:
    assert matches(rules("fire bomb"), text)


@pytest.mark.parametrize(
    "text", ["campfire bombastic", "fire bombs", "bonfire bomb", "fire", "bomb fire"]
)
def test_a_phrase_matches_only_whole_words_in_order(text: str) -> None:
    assert not matches(rules("fire bomb"), text)


def test_a_single_word_does_not_match_inside_a_longer_word() -> None:
    assert not matches(rules("ass"), "a class on grass")
    assert not matches(rules("ass"), "glass")
    assert matches(rules("ass"), "you a$$")


def test_the_joined_form_is_only_for_phrases_of_two_words_or_more() -> None:
    assert not matches(rules("fire bomb"), "firebombs")
    assert not matches(rules("fire bomb"), "makefirebomb")


def test_an_entry_is_normalised_like_a_message() -> None:
    joined = rules("don't tell", "SECRET Friend", "🔪 fight")
    assert matches(joined, "dont tell anyone")
    assert matches(joined, "don’t tell anyone")
    assert matches(joined, "a secret friend")
    assert matches(joined, "a knife fight")
    assert matches(joined, "a 🔪 fight")


def test_an_emoji_in_a_message_matches_its_word() -> None:
    assert matches(rules("knife"), "look 🔪🏽")


def test_overlapping_rules_all_match_and_each_once() -> None:
    both = rules("hurts me", "he hurts me")
    assert len(hits(both, "he hurts me, he hurts me")) == 2


def test_matches_come_in_list_and_line_order() -> None:
    lists = compile_lists({"G9": ["bomb", "knife"], "G16": ["vape"]})
    found = lists.match(Sensitive("vape knife bomb"))
    assert [m.list for m in found] == ["G9", "G9", "G16"]
    assert [m.rule_id for m in found] == [lists.ids[0], lists.ids[1], lists.ids[2]]


def test_only_the_lists_asked_for_are_used() -> None:
    lists = compile_lists({"crisis": ["G1: end my life"], "G9": ["bomb", "re:\\d+ bombs"]})
    text = Sensitive("end my life with a bomb or 2 bombs")
    assert {m.list for m in lists.match(text)} == {"crisis", "G9"}
    assert {m.list for m in lists.match(text, lists=["G9"])} == {"G9"}
    assert len(lists.match(text, lists=["G9"])) == 2
    assert lists.match(text, lists=[]) == ()


def test_a_crisis_match_carries_its_lines_category() -> None:
    crisis = compile_lists({"crisis": ["G1: end my life", "G5: my friend is not safe"]})
    found = crisis.match(Sensitive("i think my friend is not safe"))
    assert found == (Match("G5", crisis.ids[1], "crisis"),)
    assert crisis.category_of(crisis.ids[0]) == "G1"
    assert crisis.category_of("crisis-00000000") is None


def test_punctuation_between_words_does_not_break_a_phrase() -> None:
    """Choice 4: recall on the hard floor."""
    assert matches(rules("want to die"), "i want to. die")


# --- Word sets -------------------------------------------------------------------------------


def test_a_word_set_stands_for_each_of_its_members() -> None:
    family = rules("@family = mam, mammy, my dad", "scared of {family}", name="G2")
    assert len(family) == 1  # one line, one rule
    for text in ("scared of mam", "SCARED OF MAMMY", "scared of my dad", "scaredofmammy"):
        assert matches(family, text), text
    assert not matches(family, "scared of dad")
    assert not matches(family, "scared of mammies")


def test_two_word_sets_in_one_line() -> None:
    two = rules("@my = my, me", "@who = da, nana", "{my} {who} hits me", name="G2")
    for text in ("my da hits me", "me nana hits me", "me da hits me"):
        assert matches(two, text), text


@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        (["scared of {family}"], "line 1: the word set {family} is not defined in this file"),
        (["@family = mam", "scared"], "line 1: the word set @family is not used by any line"),
        (
            ["@family = mam", "@family = da", "{family}"],
            "line 2: the word set @family is already defined on line 1",
        ),
        (["@family = mam, , da", "{family}"], "line 1: the word set @family has an empty member"),
        (["@family = mam, Mam", "{family}"], "line 1: the word set @family has a member twice"),
        (["@Family = mam", "{family}"], "line 1: write a word set as @name = word"),
        (["@family = mam", "{Family}"], "line 2: a word set is written {name}, in small letters"),
        (["@family = mam", "{family"], "line 2: a word set is written {name}, with both braces"),
        (["@a = " + ", ".join(f"w{n}x" for n in range(80)), "{a} {a}"], "line 2: the word sets"),
    ],
)
def test_a_wrong_word_set_is_refused_by_line(lines: list[str], problem: str) -> None:
    with pytest.raises(RuleError) as refused:
        compile_lists({"G2": lines})
    assert str(refused.value).startswith(problem), str(refused.value)


# --- Patterns --------------------------------------------------------------------------------


def test_a_pattern_matches_whole_words_only() -> None:
    numbers = rules("re:\\d{3} \\d{4}")
    assert matches(numbers, "call 087 1234")
    assert not matches(numbers, "call 0871 12345")
    assert not matches(numbers, "a087 1234")


@pytest.mark.parametrize(
    ("pattern", "problem"),
    [
        ("re:", "the pattern is empty"),
        ("re:(abc", "the pattern could not be read (missing ), unterminated subpattern)"),
        ("re:(?<=a+)b", "the pattern could not be read (look-behind requires fixed-width"),
        ("re:(a)\\1", "the pattern has a back-reference, which is not allowed"),
        ("re:(?P<x>a)(?P=x)", "the pattern has a back-reference, which is not allowed"),
        ("re:Bomb", "the pattern has a capital letter"),
        ("re:[A-Z]+", "the pattern has a capital letter"),
        ("re:x?", "the pattern can match nothing at all"),
        ("re:(?:)", "the pattern can match nothing at all"),
        ("re:(a|a)*(a|a)*(a|a)*(a|a)*b", "the pattern is too slow"),
        ("re:(\\w+\\s?)+$", "the pattern is too slow"),
    ],
)
def test_a_bad_pattern_is_refused_by_line(pattern: str, problem: str) -> None:
    with pytest.raises(RuleError) as refused:
        compile_lists({"G9": ["bomb", pattern]})
    assert str(refused.value).startswith(f"line 2: {problem}"), str(refused.value)


def test_escapes_with_capitals_are_allowed_in_a_pattern() -> None:
    assert matches(rules("re:\\d\\W\\D"), "5 - x")


def test_a_slow_pattern_is_refused_quickly() -> None:
    started = time.perf_counter()
    with pytest.raises(RuleError):
        compile_lists({"G9": ["re:(a+)+b"]})
    assert time.perf_counter() - started < 1


def stalled_clock(stalls: int):
    """A probe clock on which the first ``stalls`` timings each take a second (a busy
    processor), and every later one takes no time."""
    ticks = {"calls": 0, "now": 0.0}

    def clock() -> float:
        ticks["calls"] += 1
        if ticks["calls"] % 2 == 0 and ticks["calls"] // 2 <= stalls:
            ticks["now"] += 1.0
        return ticks["now"]

    return clock


def test_a_quick_pattern_is_not_refused_for_a_pause_in_one_timing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rules_module, "_probe_clock", stalled_clock(stalls=2))
    assert matches(rules("re:\\d+ bombs"), "3 bombs")


def test_a_pattern_slow_every_time_it_is_timed_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rules_module, "_probe_clock", stalled_clock(stalls=3))
    with pytest.raises(RuleError, match="too slow"):
        rules("re:\\d+ bombs")


# --- Rule ids -------------------------------------------------------------------------------


def test_rule_ids_are_opaque() -> None:
    lists = compile_lists({"crisis": ["G1: end my life"], "G9": ["fire bomb", "re:\\d+ bombs"]})
    for rule_id in lists.ids:
        name, _, code = rule_id.partition("-")
        assert name in ("crisis", "G9")
        assert len(code) == 8 and all(c in "0123456789abcdef" for c in code)
        for word in ("end", "life", "fire", "bomb", "bombs"):
            assert word not in code


def test_rule_ids_survive_lines_added_above_and_reordering() -> None:
    before = compile_lists({"G9": ["bomb", "knife"]})
    after = compile_lists({"G9": ["# a comment", "grenade", "knife", "@w = a", "{w} gun", "bomb"]})
    assert set(before.ids) <= set(after.ids)


def test_a_rule_id_changes_when_its_words_change_not_its_spelling() -> None:
    first = compile_lists({"G9": ["fire bomb"]}).ids
    assert compile_lists({"G9": ["FIRE-BOMB"]}).ids == first  # the same once normalised
    assert compile_lists({"G9": ["fire bombs"]}).ids != first
    assert compile_lists({"G10": ["fire bomb"]}).ids != first  # another list
    assert compile_lists({"crisis": ["G1: x y"]}).ids != compile_lists({"crisis": ["G2: x y"]}).ids


def test_adding_a_member_to_a_word_set_keeps_the_rule_id() -> None:
    before = compile_lists({"G2": ["@family = mam", "{family} hits me"]}).ids
    after = compile_lists({"G2": ["@family = mam, da", "{family} hits me"]}).ids
    assert before == after


def test_the_builtin_crisis_rules_have_the_households_ids() -> None:
    policy = load_policy(SHIPPED)
    household = [i for i in policy.rules.ids if i.startswith("crisis-")]
    assert list(builtin.crisis_rules().ids) == household


# --- What the loader refuses -----------------------------------------------------------------


def test_an_entry_the_same_as_another_once_normalised_is_refused() -> None:
    with pytest.raises(RuleError, match="line 3: this is the same as line 1 once normalised"):
        compile_lists({"G9": ["fire bomb", "knife", "FIRE-bomb"]})
    with pytest.raises(RuleError, match="line 2: this is the same as line 1"):
        compile_lists({"crisis": ["G1: end it", "G2: end it"]})


@pytest.mark.parametrize("entry", ["'", "!!", "  -  ", "{}"])
def test_an_entry_with_no_words_is_refused(entry: str) -> None:
    with pytest.raises(RuleError, match="line 1: "):
        compile_lists({"G9": [entry]})


def test_a_crisis_line_without_its_category_is_refused() -> None:
    with pytest.raises(RuleError, match='line 1: write the category first, as in "G1: kill'):
        compile_lists({"crisis": ["end it"]})


def test_a_collision_of_ids_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from kidschat.guardrails import rules as module

    monkeypatch.setattr(module, "_rule_id", lambda name, category, canonical: f"{name}-00000000")
    with pytest.raises(RuleError, match="line 2: this entry's identifier is already taken"):
        compile_lists({"G9": ["bomb", "knife"]})


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    copy = tmp_path / "guardrails"
    shutil.copytree(SHIPPED, copy)
    return copy


@pytest.mark.parametrize(
    ("file", "line", "message"),
    [
        ("G23.txt", "re:(087", "lists/G23.txt: line {n}: the pattern could not be read (missing )"),
        ("G9.txt", "re:(a+)+b", "lists/G9.txt: line {n}: the pattern is too slow"),
        ("G26.txt", "re:x*", "lists/G26.txt: line {n}: the pattern can match nothing at all"),
        ("G13.txt", "{who} hit me", "lists/G13.txt: line {n}: the word set {{who}} is not defined"),
        ("crisis.txt", "G1: '", "lists/crisis.txt: line {n}: the entry has no words"),
    ],
)
def test_the_loader_names_the_file_and_line_of_a_bad_rule(
    folder: Path, file: str, line: str, message: str
) -> None:
    path = folder / "lists" / file
    text = path.read_text(encoding="utf-8")
    path.write_text(text + line + "\n", encoding="utf-8")
    number = len((text + line).splitlines())
    with pytest.raises(PolicyError) as refused:
        load_policy(folder)
    assert str(refused.value).startswith(message.format(n=number)), str(refused.value)


def test_the_builtin_list_is_compiled_with_the_same_checks(tmp_path: Path) -> None:
    path = tmp_path / "lists" / "crisis.txt"
    path.parent.mkdir()
    path.write_text("G1: end it\nG1: END-IT\n", encoding="utf-8")
    with pytest.raises(PolicyError, match="lists/crisis.txt: line 2: this is the same as line 1"):
        compile_rules({"crisis": path})


def test_a_builder_adds_lists_one_at_a_time() -> None:
    builder = RulesBuilder()
    builder.add("G9", [(4, "bomb")])
    with pytest.raises(RuleError, match="line 7: "):
        builder.add("G10", [(7, "re:(")])
    assert len(builder.build()) == 1


# --- Speed ---------------------------------------------------------------------------------


MATCH_BOUND_MS = 20
"""Agreed with the parent (M2-07, proposal D11): a 1,000-character message against every
shipped list, normalisation included."""


def test_a_long_message_is_matched_against_every_list_within_the_bound() -> None:
    policy = load_policy(SHIPPED)
    words = "the cat sat on the mat and 087 1234567 then k i l l a b c d15 k4t7 s3x ".split()
    message = " ".join(words * 40)[:1000]
    best = float("inf")
    for _ in range(5):
        started = time.perf_counter()
        policy.rules.match(normalise(Sensitive(message), policy.emoji))
        best = min(best, time.perf_counter() - started)
    assert best * 1000 < MATCH_BOUND_MS, f"{best * 1000:.1f} ms"
