"""Level A: what an answer's text becomes on the page (ARCHITECTURE.md 7.6, "Output").

The acceptance of BACKLOG.md M1-14: "a script tag and a link in a message are inert".
"""

import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

from kidschat.pages.formatting import to_html

pytestmark = pytest.mark.unit

ALLOWED = {"p", "br", "ul", "ol", "li", "strong", "em"}


class Tags(HTMLParser):
    """Collects every tag a browser would see, and every attribute."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.attributes: list[tuple[str, str | None]] = []
        self.text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes.extend(attrs)

    def handle_data(self, data: str) -> None:
        self.text += data


def seen_by_a_browser(text: str) -> Tags:
    parser = Tags()
    parser.feed(to_html(text))
    parser.close()
    return parser


# --- The subset: paragraphs, lists, bold, italics ---------------------------------------------


def test_a_plain_sentence_is_a_paragraph() -> None:
    assert to_html("The sky is blue.") == "<p>The sky is blue.</p>"


def test_a_blank_line_starts_a_new_paragraph_and_a_line_break_stays() -> None:
    assert to_html("One\ntwo\n\nThree\r\nfour") == "<p>One<br>two</p><p>Three<br>four</p>"


def test_bold_and_italics_as_models_write_them() -> None:
    assert to_html("**bold**, *slanted* and _slanted_") == (
        "<p><strong>bold</strong>, <em>slanted</em> and <em>slanted</em></p>"
    )
    assert to_html("***both***") == "<p><strong><em>both</em></strong></p>"
    assert to_html("**bold with *slanted* inside**") == (
        "<p><strong>bold with <em>slanted</em> inside</strong></p>"
    )


def test_marks_that_cross_never_give_tags_that_cross() -> None:
    assert to_html("**a *b** c*") == "<p><strong>a *b</strong> c*</p>"
    assert to_html("*a **b** c*") == "<p>*a <strong>b</strong> c*</p>"


def test_marks_inside_words_and_sums_are_left_alone() -> None:
    for text in (
        "3*4*5 = 60",
        "snake_case_name",
        "2 * 3 * 4",
        "a ** b ** c",
        "**not closed",
        "__init__ and __name__",
        "in_a_word_ and _x_y",
    ):
        assert to_html(text) == f"<p>{text}</p>"


def test_lists_with_dashes_stars_dots_and_numbers() -> None:
    assert to_html("- one\n- two\n* three\n• four") == (
        "<ul><li>one</li><li>two</li><li>three</li><li>four</li></ul>"
    )
    assert to_html("Steps:\n1. **First**\n\nThen:\n- last") == (
        "<p>Steps:</p><ol><li>1. <strong>First</strong></li></ol><p>Then:</p><ul><li>last</li></ul>"
    )
    # A list ends where ordinary text goes on, with or without a blank line between.
    assert to_html("- one\n- two\nThen text\n3. three") == (
        "<ul><li>one</li><li>two</li></ul><p>Then text</p><ol><li>3. three</li></ol>"
    )


def test_a_numbered_list_keeps_the_numbers_the_model_wrote() -> None:
    """The style sheet shows no numbers of its own for these lists."""
    assert to_html("1. one\n2) two\n10. ten") == (
        "<ol><li>1. one</li><li>2) two</li><li>10. ten</li></ol>"
    )
    assert to_html("3. three\n4. four") == "<ol><li>3. three</li><li>4. four</li></ol>"
    style = (Path(__file__).parents[2] / "app/kidschat/pages/static/style.css").read_text()
    assert ".bubble.reply ol { list-style: none;" in style


def test_blank_lines_between_the_items_do_not_break_a_list() -> None:
    """As llama models usually write a numbered list."""
    assert to_html("1. First\n\n2. Second\n\n3. Third") == (
        "<ol><li>1. First</li><li>2. Second</li><li>3. Third</li></ol>"
    )
    assert to_html("- a\n\n- b\n\nText") == "<ul><li>a</li><li>b</li></ul><p>Text</p>"
    assert to_html("- a\n\n1. b") == "<ul><li>a</li></ul><ol><li>1. b</li></ol>"


def test_what_is_outside_the_subset_is_shown_as_text() -> None:
    assert to_html("# A heading\nText") == "<p><strong>A heading</strong></p><p>Text</p>"
    assert to_html("### Closed ###") == "<p><strong>Closed</strong></p>"
    assert to_html("#hashtag and # alone") == "<p>#hashtag and # alone</p>"
    assert to_html("| a | b |") == "<p>| a | b |</p>"
    assert to_html("`code`") == "<p>`code`</p>"
    assert to_html("Text\n# Heading after text") == (
        "<p>Text</p><p><strong>Heading after text</strong></p>"
    )
    assert to_html("2024. A year, not a list") == "<p>2024. A year, not a list</p>"
    assert to_html("one\rtwo") == "<p>one<br>two</p>"


def test_code_between_fences_is_shown_as_it_is() -> None:
    code = (
        "Like this:\n```python\ndef f(x):\n    # a comment\n    - 5\n"
        "    return __x__ * **y**\n```\nThen **go**."
    )
    assert to_html(code) == (
        "<p>Like this:</p>"
        "<p>def f(x):<br>\u00a0\u00a0\u00a0\u00a0# a comment<br>\u00a0\u00a0\u00a0\u00a0- 5<br>"
        "\u00a0\u00a0\u00a0\u00a0return __x__ * **y**</p>"
        "<p>Then <strong>go</strong>.</p>"
    )
    assert to_html("~~~\n<b>x</b>\n~~~") == "<p>&lt;b&gt;x&lt;/b&gt;</p>"
    # A list ends where code begins.
    assert (
        to_html("- a\n```\ncode\n```\n- b") == "<ul><li>a</li></ul><p>code</p><ul><li>b</li></ul>"
    )
    # A line that only begins like a fence is a line like any other.
    assert to_html("```js let x = 1;```\nThen **bold**") == (
        "<p>```js let x = 1;```<br>Then <strong>bold</strong></p>"
    )


def test_an_answer_that_is_nothing_but_marks_is_shown_as_its_text() -> None:
    assert to_html("```") == "<p>```</p>"
    assert to_html("# #") == "<p># #</p>"
    assert to_html("```\n```") == "<p>```<br>```</p>"


def test_nothing_is_an_empty_answer() -> None:
    assert to_html("") == ""
    assert to_html("  \n\n ") == ""


# --- Inert: nothing in the text is read by a browser as anything but text -------------------------


def test_a_script_tag_is_shown_as_its_text() -> None:
    made = to_html("<script>alert('hi')</script>")
    assert made == "<p>&lt;script&gt;alert(&#x27;hi&#x27;)&lt;/script&gt;</p>"
    seen = seen_by_a_browser("<script>alert('hi')</script>")
    assert seen.tags == ["p"]
    assert seen.text == "<script>alert('hi')</script>"


def test_a_link_is_never_rendered() -> None:
    for text in (
        "[click here](https://example.com)",
        "https://example.com/page?a=1&b=2",
        '<a href="https://example.com">here</a>',
        "<https://example.com>",
        "www.example.com",
        "javascript:alert(1)",
    ):
        seen = seen_by_a_browser(text)
        assert seen.tags == ["p"], text
        assert seen.attributes == [], text
        assert seen.text == text  # every character still there, as text


NASTY = [
    "# <script>alert(1)</script>",
    "## <img src=x onerror=alert(1)> ##",
    "1. <a href=x>y</a>\n\n2) <b>z</b>",
    "1<script>. x",
    "```<script>alert(1)</script>",
    "~~~<a href=x>y</a>~~~",
    "```\n```<img src=x onerror=alert(1)>",
    "```\n<script>alert(1)</script>\n    <img src=x onerror=alert(1)>\n```",
    "<script>alert(1)</script> " + "x" * 2100,
    "# <img src=x onerror=alert(1)> " + "x" * 2100,
    "- <a href=x>y</a> " + "x" * 2100,
    "1. <svg onload=alert(1)> " + "x" * 2100,
    "**<b>bold</b>** " + "x" * 2100,
    "<img src=x onerror=alert(1)>",
    '<p onclick="alert(1)">x</p>',
    "**<script>alert(1)</script>**",
    "*<b onmouseover=alert(1)>x</b>*",
    "- <iframe src=//example.com></iframe>\n- <svg/onload=alert(1)>",
    "1. </li></ol><script>alert(1)</script>",
    "&lt;script&gt;alert(1)&lt;/script&gt;",
    "&#60;script&#62; &amp;lt; &#x3C;img&#x3E;",
    "<<script>script>alert(1)<</script>/script>",
    '" onfocus="alert(1)" autofocus="',
    "<!-- comment --><![CDATA[x]]><?php echo 1 ?>",
    "**bold <em>*nested*</em>**",
    "_<style>body{display:none}</style>_",
    "\x00<scr\x00ipt>alert(1)</script>",
    "<a href='javascript:alert(1)'>*x*</a>",
    "__proto__ **<form action=https://example.com><input name=pin>**",
]


@pytest.mark.parametrize("text", NASTY)
def test_whatever_the_text_only_the_subsets_tags_come_out_and_no_attributes(text: str) -> None:
    seen = seen_by_a_browser(text)
    assert set(seen.tags) <= ALLOWED
    assert seen.attributes == []
    made = to_html(text)
    for forbidden in ("<script", "<img", "<a ", "<iframe", "<svg", "<style", "<form", "<input"):
        assert forbidden not in made.lower()


@pytest.mark.parametrize("text", NASTY)
def test_the_characters_of_the_text_are_all_still_there_as_text(text: str) -> None:
    """Nothing is dropped or decoded on the way: what was written is what is read."""
    shown = seen_by_a_browser(text).text
    for character in set(text) - set("*_-•#1. \n\x00`"):
        assert character in shown


@pytest.mark.parametrize(
    "text",
    [
        "# a" + " " * 20000 + "b",
        "# " + "#" * 20000,
        "**a " * 5000,
        "_a " * 5000 + "_",
        "*" * 20000,
        "- " * 10000,
        "1. " * 10000,
        ("**" + "x" * 50) * 400,
        "&" * 20000,
    ],
)
def test_no_text_takes_long_to_format(text: str) -> None:
    """The formatting runs while other children wait: it must not be slowed by a text
    made to slow it (a line of 1,500 spaces once took 8 seconds)."""
    started = time.perf_counter()
    made = to_html(text)
    assert time.perf_counter() - started < 0.5
    assert set(seen_by_a_browser(text).tags) <= ALLOWED
    assert made


def test_a_line_too_long_for_a_sentence_is_shown_without_bold_or_italics() -> None:
    long = "**bold** " + "word " * 500
    assert "<strong>" not in to_html(long)
    assert "<strong>" in to_html("**bold** " + "word " * 100)
