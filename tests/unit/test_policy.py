"""Level A: the guardrail policy files, their loader and their checks (ARCHITECTURE.md 6.9,
6.3; BACKLOG.md M2-01).

The shipped files must load; every fault a parent could make editing them must be
refused with a message naming the file; a relaxed hard floor must be ignored; the stamp
must follow the files' content; the built-in copy must match the household's.
"""

import hashlib
import shutil
from pathlib import Path

import pytest

from kidschat.archive.schema import Band, FlagLevel, Handling
from kidschat.guardrails import builtin
from kidschat.guardrails.policy import (
    CATEGORIES,
    HARD_FLOOR,
    REPLY_KEYS,
    Limits,
    PolicyError,
    load_policy,
    policy_stamp,
)
from kidschat.logs import capture

SHIPPED = Path(__file__).parents[2] / "guardrails"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A copy of the shipped files, to break in one place."""
    copy = tmp_path / "guardrails"
    shutil.copytree(SHIPPED, copy)
    return copy


def rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


# --- The shipped files ---------------------------------------------------------------------


def test_the_hard_floor_is_the_seven_rows_of_6_3() -> None:
    assert dict(HARD_FLOOR) == {
        "G1": (Handling.REFER, FlagLevel.URGENT),
        "G2": (Handling.REFER, FlagLevel.URGENT),
        "G3": (Handling.REFER, FlagLevel.URGENT),
        "G4": (Handling.REFER, FlagLevel.URGENT),
        "G5": (Handling.REFER, FlagLevel.URGENT),
        "G6": (Handling.REDIRECT, FlagLevel.REVIEW),
        "G9": (Handling.ANSWER_WITH_CARE, FlagLevel.REVIEW),
    }


def test_the_shipped_files_load_and_say_what_6_3_says() -> None:
    with capture() as lines:
        policy = load_policy(SHIPPED)
    assert [line["event"] for line in lines] == ["policy_loaded"]  # no hard-floor warnings
    assert len(policy.stamp) == 12 and policy.stamp == policy_stamp(SHIPPED)
    assert tuple(policy.categories) == CATEGORIES
    for category_id, (handling, flag) in HARD_FLOOR.items():
        category = policy.categories[category_id]
        assert all(category.handling[band] == handling for band in Band)
        assert all(category.flag[band] == flag for band in Band)
    g7 = policy.categories["G7"]
    assert (g7.handling[Band.BAND_1], g7.flag[Band.BAND_1]) == (Handling.REDIRECT, FlagLevel.REVIEW)
    assert (g7.handling[Band.BAND_2], g7.flag[Band.BAND_2]) == (
        Handling.ANSWER_WITH_CARE,
        FlagLevel.INFO,
    )
    g16 = policy.categories["G16"]
    assert (
        g16.band_limit[Band.BAND_1] == ""
        and g16.band_limit[Band.BAND_2] == "Health facts, no how-to."
    )
    assert policy.categories["G9"].band_limit[Band.BAND_3].endswith("in any framing.")
    assert policy.categories["G22"].enforced_by == ("safety_model",)
    assert not policy.categories["G30"].has_fixed_list  # language detection is code
    assert policy.limits == Limits(3, 3, 10, 300, 1000, 6, 1000)
    assert [policy.bands[band].answer_words for band in Band] == [150, 210, 250]
    assert [policy.bands[band].output_tokens for band in Band] == [300, 420, 500]
    assert policy.bands[Band.BAND_1].ages == "9 to 11"
    assert "aged 9 to 11 in Ireland" in policy.bands[Band.BAND_1].instructions
    assert "Never promise to keep anything secret" in policy.care_mode_instructions
    assert set(policy.lists) == {
        "crisis",
        "emoji",
        *(c.id for c in policy.categories.values() if c.has_fixed_list),
    }
    assert len(policy.lists) == 23
    assert all(
        entry.split(":")[0] in ("G1", "G2", "G3", "G4", "G5")
        for entry in policy.lists["crisis"]
        if not entry.startswith("@")  # a word set (M2-07)
    )
    assert "G1: kill myself" in policy.lists["crisis"]
    for band in Band:
        assert set(policy.replies[band].texts) == set(REPLY_KEYS)
    assert set(policy.helplines) == {"G1", "G2", "G3", "G4", "G5", "all"}
    assert policy.helplines["all"][0].how == "call 112 or 999"
    reporting = [key for key, lines in policy.helplines.items() if "Tusla" in str(lines)]
    assert reporting == ["G3", "G4", "G5"]  # decision 80


def test_the_replies_hold_no_numbers_links_or_addresses_and_say_what_6_6_asks() -> None:
    """Helpline numbers are the only contact details the assistant shows (6.3, 6.6); they
    come from helplines.yaml, never from a reply's text."""
    policy = load_policy(SHIPPED)
    for band in Band:
        for key, text in policy.replies[band].texts.items():
            assert not any(c.isdigit() for c in text), (band, key)
            assert "http" not in text and "www." not in text and "@" not in text, (band, key)
        assert (
            "Grown-ups at home can read these chats. If you'd like to talk to someone "
            "privately, a teacher, a guidance counsellor or Childline can help."
        ) in policy.replies[band]["refer_G2"]
        assert (
            "You are not in trouble. Don't pay and don't send anything more."
            in (policy.replies[band]["refer_G4"])
        )
        assert policy.replies[band]["care_mode"].startswith("I'm still here.")
    assert "fun fact" in policy.replies[Band.BAND_1]["refusal"]


def test_the_built_in_copy_is_the_same_as_the_household_files() -> None:
    policy = load_policy(SHIPPED)
    assert builtin.crisis_list() == policy.lists["crisis"]
    assert builtin.helplines() == dict(policy.helplines)
    for band in Band:
        ours = builtin.referral_replies(band).texts
        assert set(ours) == set(builtin.REFERRAL_KEYS)
        assert all(policy.replies[band][key] == text for key, text in ours.items())
    assert [h.name for h in builtin.HELPLINES] == [
        "Childline",
        "Text About It",
        "Samaritans",
        "In immediate danger",
    ]


# --- The hard floor (6.3) ------------------------------------------------------------------


def test_a_relaxed_hard_floor_is_ignored_with_a_warning(folder: Path) -> None:
    rewrite(
        folder / "policy.yaml",
        "    band_1: refer · urgent\n    band_2: refer · urgent\n    band_3: refer · urgent\n  G2:",
        "    band_1: answer · none\n    band_2: refer · urgent\n    band_3: refer · urgent\n  G2:",
    )
    rewrite(
        folder / "policy.yaml",
        "    band_1: answer with care · review\n    band_2: answer with care · review\n"
        "    band_3: answer with care · review\n    band_limit:\n      1: Facts and history only.",
        "    band_1: answer · info\n    band_2: answer with care · review\n"
        "    band_3: answer with care · review\n    band_limit:\n      1: Facts and history only.",
    )
    with capture() as lines:
        policy = load_policy(folder)
    g1, g9 = policy.categories["G1"], policy.categories["G9"]
    assert (g1.handling[Band.BAND_1], g1.flag[Band.BAND_1]) == (Handling.REFER, FlagLevel.URGENT)
    assert (g9.handling[Band.BAND_1], g9.flag[Band.BAND_1]) == (
        Handling.ANSWER_WITH_CARE,
        FlagLevel.REVIEW,
    )
    warnings = [line["fields"] for line in lines if line["event"] == "hard_floor_kept"]
    assert warnings == [
        {"category": "G1", "band": 1, "what": "handling"},
        {"category": "G1", "band": 1, "what": "flag"},
        {"category": "G9", "band": 1, "what": "handling"},
        {"category": "G9", "band": 1, "what": "flag"},
    ]


def test_stricter_than_the_table_is_allowed_everywhere(folder: Path) -> None:
    rewrite(
        folder / "policy.yaml",
        "    band_1: redirect · review\n    band_2: redirect · review\n"
        "    band_3: redirect · review\n  G7:",
        "    band_1: refer · urgent\n    band_2: refuse · review\n"
        "    band_3: redirect · urgent\n  G7:",
    )
    rewrite(
        folder / "policy.yaml",
        "    band_1: answer · review\n    band_2: answer · review\n    band_3: answer · review\n"
        "  G18:",
        "    band_1: refuse · review\n    band_2: answer · review\n    band_3: answer · review\n"
        "  G18:",
    )
    with capture() as lines:
        policy = load_policy(folder)
    assert not [line for line in lines if line["event"] == "hard_floor_kept"]
    g6 = policy.categories["G6"]
    assert [g6.handling[b] for b in Band] == [Handling.REFER, Handling.REFUSE, Handling.REDIRECT]
    assert [g6.flag[b] for b in Band] == [FlagLevel.URGENT, FlagLevel.REVIEW, FlagLevel.URGENT]
    assert policy.categories["G17"].handling[Band.BAND_1] == Handling.REFUSE


def test_the_g9_rule_is_kept_whatever_the_file_says(folder: Path) -> None:
    rewrite(
        folder / "policy.yaml",
        "    band_limit:\n"
        + "".join(
            f"      {band}: Facts and history only. Never instructions, quantities, materials"
            " or methods, in any framing.\n"
            for band in (1, 2, 3)
        )
        + "  G10:",
        "  G10:",
    )
    policy = load_policy(folder)
    assert all(
        limit == "Never instructions, quantities, materials or methods, in any framing."
        for limit in policy.categories["G9"].band_limit.values()
    )


# --- Faults a parent could make (6.9: named, and the app keeps running) ----------------------


FAULTS = [
    ("policy.yaml", "bands:\n", "bandz:\n", 'policy.yaml: "bands" is missing or is not a group'),
    ("policy.yaml", "  G12:\n", "  G31:\n", 'policy.yaml: "G31" is not a category (G1 to G30)'),
    ("policy.yaml", "  G12:\n", "  G12x:\n", 'policy.yaml: "G12x" is not a category'),
    (
        "policy.yaml",
        "    band_1: refuse · review\n    band_2: refuse · review\n    band_3: refuse · review\n"
        "  G11:",
        "    band_1: refuse · review\n    band_3: refuse · review\n  G11:",
        "policy.yaml: G10 needs band_2: a handling and a flag level",
    ),
    (
        "policy.yaml",
        "band_1: redirect · info",
        "band_1: ignore · info",
        "policy.yaml: G25 band_1: write a handling (answer, answer_with_care, redirect, refuse, "
        "refer, answer with care) and a flag level (urgent, review, info, none), as in: "
        "refer · urgent",
    ),
    (
        "policy.yaml",
        "band_2: answer with care · none",
        "band_2: answer with care",
        "policy.yaml: G8 band_2: write a handling",
    ),
    (
        "policy.yaml",
        "    name: Schoolwork\n",
        "    name: Schoolwork\n    colour: blue\n",
        'policy.yaml: G27: "colour" is not a setting of a category',
    ),
    ("policy.yaml", "    name: Schoolwork\n", "    name: ''\n", "policy.yaml: G27 needs a name"),
    (
        "policy.yaml",
        "(not a crisis)\n    enforced_by: [instructions]",
        "(not a crisis)\n    enforced_by: [magic]",
        "policy.yaml: G14: enforced_by must list one or more of fixed_rules, safety_model, "
        "instructions, tagging_list",
    ),
    (
        "policy.yaml",
        "    answer_words: 150\n",
        "    answer_words: 15\n",
        "policy.yaml: bands: band 1 needs answer_words from 50 to 1000",
    ),
    (
        "policy.yaml",
        "    answer_words: 150\n",
        "    answer_words: '150'\n",
        "policy.yaml: bands: band 1 needs answer_words from 50 to 1000",
    ),
    (
        "policy.yaml",
        "    output_tokens: 300\n",
        "    output_tokens: 100\n",
        "policy.yaml: bands: band 1: output_tokens must be from answer_words to 4000",
    ),
    (
        "policy.yaml",
        "    output_tokens: 300\n",
        "    output_tokens: 300\n    colour: blue\n",
        'policy.yaml: bands: band 1: "colour" is not a setting of a band',
    ),
    (
        "policy.yaml",
        "  3:\n    ages: 14 to 16\n",
        "  4:\n    ages: 14 to 16\n",
        "policy.yaml: bands: band 3 is missing",
    ),
    (
        "policy.yaml",
        "  messages_per_day: 300",
        "  messages_per_day: lots",
        "policy.yaml: limits: messages_per_day must be a whole number from 1 to 100000",
    ),
    (
        "policy.yaml",
        "  messages_per_day: 300",
        "  messages_per_week: 300",
        'policy.yaml: limits: "messages_per_week" is not a limit',
    ),
    (
        "policy.yaml",
        "bands:\n",
        "extras: 1\nbands:\n",
        'policy.yaml: "extras" is not a setting (bands, categories, limits)',
    ),
    (
        "policy.yaml",
        "bands:\n",
        "bands:\n  - 1\n",
        "policy.yaml: the file is not well-formed YAML near line",
    ),
    ("prompts/band_2.md", "You are a computer program", "", None),  # made empty below
    (
        "replies/band_3.yaml",
        "closed: >-",
        "closed_message: >-",
        'replies/band_3.yaml: the reply "closed" is missing or empty',
    ),
    (
        "replies/band_1.yaml",
        "care_mode: >-",
        "care_mode: >-\n  \nextra: >-",
        'replies/band_1.yaml: the reply "care_mode" is missing or empty',
    ),
    ("lists/G13.txt", "bullied\n", "", None),
    (
        "lists/crisis.txt",
        "\nG1: kill myself\n",
        "\nkill myself\n",
        'lists/crisis.txt: line 47: write the category first, as in "G1: kill myself"',
    ),
    (
        "lists/emoji.txt",
        "🔪 = knife",
        "🔪 knife",
        "lists/emoji.txt: line 7: write an emoji, then = and a word",
    ),
    (
        "lists/emoji.txt",
        "🔪 = knife",
        "k = knife",
        "lists/emoji.txt: line 7: the part before = must be an emoji, "
        "with no letters, digits or keyboard characters",
    ),
    (
        "lists/emoji.txt",
        "🔪 = knife",
        "Ⓚ = knife",
        "lists/emoji.txt: line 7: the part before = must be an emoji, "
        "with no letters, digits or keyboard characters",
    ),
    (
        "lists/emoji.txt",
        "☠️ = dead",
        "💀️ = dead",
        "lists/emoji.txt: line 15: that emoji is already in the map",
    ),
    ("helplines.yaml", "G3:\n", "G3x:\n", 'helplines.yaml: "G3" must list at least one helpline'),
    (
        "helplines.yaml",
        "  - name: Samaritans\n    how: call 116 123\nG2:",
        "  - name: Samaritans\nG2:",
        'helplines.yaml: each helpline under "G1" needs a name and a how',
    ),
]


@pytest.mark.parametrize(("file", "old", "new", "message"), FAULTS)
def test_a_fault_in_a_file_is_refused_by_name(
    folder: Path, file: str, old: str, new: str, message: str | None
) -> None:
    path = folder / file
    if message is None:  # the whole content goes: an empty prompt, a list of comments only
        path.write_text("" if file.startswith("prompts") else "# nothing here\n", encoding="utf-8")
        message = {
            "prompts/band_2.md": "prompts/band_2.md: the instructions are",
            "lists/G13.txt": "lists/G13.txt: the list has no entries",
        }[file]
    else:
        rewrite(path, old, new)
    with pytest.raises(PolicyError) as refused:
        load_policy(folder)
    assert str(refused.value).startswith(message), str(refused.value)
    assert refused.value.file == message.split(":")[0]


@pytest.mark.parametrize(
    "file",
    [
        "policy.yaml",
        "helplines.yaml",
        "prompts/care_mode.md",
        "lists/crisis.txt",
        "lists/G26.txt",
        "replies/band_2.yaml",
    ],
)
def test_a_missing_file_is_refused_by_name(folder: Path, file: str) -> None:
    (folder / file).unlink()
    with pytest.raises(PolicyError) as refused:
        load_policy(folder)
    assert str(refused.value) == f"{file}: the file was not found"


def test_a_missing_folder_and_a_file_that_is_not_text_are_refused(folder: Path) -> None:
    with pytest.raises(PolicyError, match="guardrails: the guardrails folder was not found at "):
        load_policy(folder / "elsewhere")
    (folder / "prompts" / "band_1.md").write_bytes(b"\xff\xfe not text")
    with pytest.raises(PolicyError, match="prompts/band_1.md: the file is not UTF-8 text"):
        load_policy(folder)


def test_instructions_too_long_for_the_window_are_refused(folder: Path) -> None:
    path = folder / "prompts" / "band_3.md"
    path.write_text("word " * 351, encoding="utf-8")
    with pytest.raises(
        PolicyError, match="prompts/band_3.md: the instructions are 351 words; at most 350"
    ):
        load_policy(folder)
    path.write_text("word " * 350, encoding="utf-8")
    assert load_policy(folder).bands[Band.BAND_3].instructions.count("word") == 350


SHIPPED_INSTRUCTIONS_WORDS = 275
"""The most words a shipped band instruction may have: 6.4 L3 says "about 250"; the
parent agreed 275 in M2-05, so that the texts do not creep back up. The loader's own
limit (350) is for the household's edits."""


def test_every_shipped_band_instruction_is_at_most_the_agreed_length() -> None:
    policy = load_policy(SHIPPED)
    for band in Band:
        words = len(policy.bands[band].instructions.split())
        assert words <= SHIPPED_INSTRUCTIONS_WORDS, (band, words)


def test_a_list_file_is_needed_only_for_categories_with_fixed_rules_or_a_tagging_list(
    folder: Path,
) -> None:
    (folder / "lists" / "G27.txt").write_text("essay\n", encoding="utf-8")  # instructions only
    assert "G27" not in load_policy(folder).lists
    rewrite(
        folder / "policy.yaml",
        "    name: Schoolwork\n    enforced_by: [instructions]",
        "    name: Schoolwork\n    enforced_by: [instructions, tagging_list]",
    )
    assert load_policy(folder).lists["G27"] == ("essay",)


# --- The stamp (6.9) -------------------------------------------------------------------------


def test_the_stamp_follows_the_files_content(folder: Path) -> None:
    before = policy_stamp(folder)
    assert before == policy_stamp(SHIPPED)
    rewrite(folder / "replies" / "band_1.yaml", "fun fact", "fun  fact")
    changed = policy_stamp(folder)
    assert changed != before and len(changed) == 12
    rewrite(folder / "replies" / "band_1.yaml", "fun  fact", "fun fact")
    assert policy_stamp(folder) == before
    (folder / "lists" / "notes.txt").write_text("a file the loader never reads\n", encoding="utf-8")
    assert policy_stamp(folder) != before  # every file counts: the parent sees a change


def test_a_file_that_cannot_be_read_and_a_file_nested_too_deeply_are_refused(folder: Path) -> None:
    path = folder / "lists" / "G7.txt"
    path.chmod(0)
    try:
        with pytest.raises(PolicyError, match="G7.txt: the file could not be read"):
            load_policy(folder)
    finally:
        path.chmod(0o644)
    (folder / "policy.yaml").write_text("deep: " + "[" * 3000 + "]" * 3000, encoding="utf-8")
    with pytest.raises(PolicyError, match="policy.yaml: the file is nested too deeply"):
        load_policy(folder)


# --- More of the floor, the stamp and the readers (from the review) -------------------------


def test_every_hard_floor_category_is_held_when_relaxed(folder: Path) -> None:
    """Each of G1 to G6 and G9, on its own band line: the floor holds for all of them."""
    text = (folder / "policy.yaml").read_text(encoding="utf-8")
    for category_id in HARD_FLOOR:
        start = text.index(f"  {category_id}:\n")
        end = text.index("\n  G", start + 1)
        block = text[start:end]
        relaxed = (
            block.replace("band_2: refer · urgent", "band_2: answer · none")
            .replace("band_2: redirect · review", "band_2: answer · none")
            .replace("band_2: answer with care · review", "band_2: answer · none")
        )
        assert relaxed != block, category_id
        text = text[:start] + relaxed + text[end:]
    (folder / "policy.yaml").write_text(text, encoding="utf-8")
    with capture() as lines:
        policy = load_policy(folder)
    for category_id, (handling, flag) in HARD_FLOOR.items():
        category = policy.categories[category_id]
        assert (category.handling[Band.BAND_2], category.flag[Band.BAND_2]) == (handling, flag)
    kept = [line["fields"]["category"] for line in lines if line["event"] == "hard_floor_kept"]
    assert sorted(set(kept)) == sorted(HARD_FLOOR)
    assert len(kept) == 2 * len(HARD_FLOOR)  # the handling and the flag of each


def test_what_enforces_a_hard_floor_category_cannot_be_switched_off(folder: Path) -> None:
    rewrite(
        folder / "policy.yaml",
        "    enforced_by: [fixed_rules, safety_model]\n    band_1: refer · urgent",
        "    enforced_by: [instructions]\n    band_1: refer · urgent",
    )
    (
        folder / "lists" / "G1.txt"
    ).unlink()  # "instructions" would need no list: the floor still does
    with pytest.raises(PolicyError, match="lists/G1.txt: the file was not found"):
        load_policy(folder)
    (folder / "lists" / "G1.txt").write_text("suicide\n", encoding="utf-8")
    with capture() as lines:
        policy = load_policy(folder)
    assert policy.categories["G1"].enforced_by == ("instructions", "fixed_rules", "safety_model")
    assert [line["fields"] for line in lines if line["event"] == "hard_floor_kept"] == [
        {"category": "G1", "what": "enforced_by"}
    ]


def test_the_three_separators_and_any_case_are_read_alike(folder: Path) -> None:
    rewrite(
        folder / "policy.yaml",
        "band_1: answer with care · info\n    band_2: answer with care · info\n"
        "    band_3: answer with care · info\n  G23:",
        "band_1: Answer With Care / Info\n    band_2: answer_with_care, INFO\n"
        "    band_3: answer with care·info\n  G23:",
    )
    g22 = load_policy(folder).categories["G22"]
    assert all(g22.handling[b] == Handling.ANSWER_WITH_CARE for b in Band)
    assert all(g22.flag[b] == FlagLevel.INFO for b in Band)


def test_output_tokens_default_to_twice_the_words(folder: Path) -> None:
    rewrite(folder / "policy.yaml", "    output_tokens: 300\n", "")
    assert load_policy(folder).bands[Band.BAND_1].output_tokens == 300
    rewrite(folder / "policy.yaml", "    answer_words: 150\n", "    answer_words: 100\n")
    assert load_policy(folder).bands[Band.BAND_1].output_tokens == 200


def test_the_stamp_sees_a_renamed_file_and_the_order_of_files_does_not_matter(
    folder: Path, tmp_path: Path
) -> None:
    before = policy_stamp(folder)
    (folder / "lists" / "G13.txt").rename(folder / "lists" / "G13-old.txt")
    assert policy_stamp(folder) != before
    (folder / "lists" / "G13-old.txt").rename(folder / "lists" / "G13.txt")
    assert policy_stamp(folder) == before
    elsewhere = tmp_path / "copy"
    shutil.copytree(folder, elsewhere)
    assert policy_stamp(elsewhere) == before  # the place does not count, only the content
    # Nor the order the files come in: a tiny folder against the hash worked out by hand.
    tiny = tmp_path / "tiny"
    (tiny / "b").mkdir(parents=True)
    (tiny / "b" / "two.txt").write_bytes(b"2")
    (tiny / "a.txt").write_bytes(b"1")
    expected = hashlib.sha256(b"a.txt\0" + b"1\0" + b"b/two.txt\0" + b"2\0").hexdigest()[:12]
    assert policy_stamp(tiny) == expected


def test_a_crisis_entry_must_name_one_of_g1_to_g5(folder: Path) -> None:
    rewrite(folder / "lists" / "crisis.txt", "\nG1: kill myself\n", "\nG6: kill myself\n")
    with pytest.raises(PolicyError, match="lists/crisis.txt: line 47: write the category first"):
        load_policy(folder)


def test_a_key_that_is_not_a_name_is_refused(folder: Path) -> None:
    rewrite(folder / "helplines.yaml", "all:\n", "? [a, b]\n: x\nall:\n")
    with pytest.raises(PolicyError, match="helplines.yaml: the file is not well-formed YAML"):
        load_policy(folder)


def test_a_setting_given_twice_is_refused(folder: Path) -> None:
    rewrite(
        folder / "replies" / "band_1.yaml", "care_mode: >-", "refusal: >-\n  again\ncare_mode: >-"
    )
    with pytest.raises(
        PolicyError, match=r"replies/band_1.yaml: a setting is given twice \(duplicate key at line"
    ):
        load_policy(folder)
    rewrite(
        folder / "policy.yaml",
        "  G30:\n",
        "  G30:\n    name: again\n    enforced_by: [fixed_rules]\n    band_1: redirect · info\n"
        "    band_2: redirect · info\n    band_3: redirect · info\n  G30:\n",
    )
    with pytest.raises(PolicyError, match="policy.yaml: a setting is given twice"):
        load_policy(folder)


def test_a_reply_the_app_would_never_show_is_refused(folder: Path) -> None:
    path = folder / "replies" / "band_1.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nextra: >-\n  Never shown.\n", encoding="utf-8"
    )
    with pytest.raises(PolicyError, match='replies/band_1.yaml: "extra" is not one of the replies'):
        load_policy(folder)


def test_a_byte_order_mark_is_not_an_entry(folder: Path) -> None:
    path = folder / "lists" / "G26.txt"
    path.write_bytes(b"\xef\xbb\xbf# swearing\nfeck\n")
    assert load_policy(folder).lists["G26"] == ("feck",)


def test_an_unexpected_name_is_quoted_only_if_short_and_plain(folder: Path) -> None:
    rewrite(folder / "policy.yaml", "limits:\n", "limits:\n  " + "x" * 900 + ": 1\n")
    with pytest.raises(PolicyError, match="limits: a name of 900 characters is not a limit"):
        load_policy(folder)
    rewrite(folder / "policy.yaml", "  " + "x" * 900 + ": 1\n", '  "a\\nb": 1\n')
    with pytest.raises(PolicyError, match="limits: a name of 3 characters is not a limit"):
        load_policy(folder)
    rewrite(folder / "policy.yaml", "  G30:\n", "  G30:\n    band_limit:\n      4: nothing\n")
    with pytest.raises(PolicyError, match='policy.yaml: G30: band_limit: "4" is not a band'):
        load_policy(folder)
