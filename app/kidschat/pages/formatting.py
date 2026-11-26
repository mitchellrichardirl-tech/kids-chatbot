"""Turning an answer's text into what the page shows (ARCHITECTURE.md 7.6, "Output").

"Model answers and children's messages are rendered as plain text with HTML escaping. A
limited formatting subset (paragraphs, lists, bold, italics) is converted on the server
and sanitised; links are never rendered."

How: **every character of the text is escaped first**, so nothing in it can be read by a
browser as a tag, an attribute or a character reference. Only then are the marks of the
subset, as a model writes them, turned into tags — and the only tags this module ever
writes are ``p``, ``br``, ``ul``, ``ol``, ``li``, ``strong`` and ``em``, none with any
attribute. A link written as ``[words](address)`` or as a bare address stays as the text
it is. Outside the subset: a heading is shown as a line in bold; a table as its text;
code between fences as its text, line by line with its indentation, the fences left
off and nothing in it read as a mark.

The subset, as models write it:

* a blank line starts a new paragraph; a single line break stays a line break;
* lines beginning ``- ``, ``* `` or ``• `` are a list; lines beginning ``1. `` or ``1) `` a
  numbered list, whose numbers are shown as the model wrote them; blank lines between
  the items of a list do not break it;
* ``**bold**``; ``*italics*`` or ``_italics_`` (not inside a word: 3*4*5,
  snake_case_names and __init__ are left alone). Italics are read inside bold and
  outside it, never across its edge, so the tags always nest.

An answer that is nothing but marks is shown as the text it is, never as an empty
bubble.

A child's own message is never formatted: it is shown as typed, escaped by the page.
"""

from __future__ import annotations

import html
import re

LONGEST_FORMATTED_LINE = 2000

# Each is matched against a whole line with the spaces at its ends taken off, and has one
# open-ended part only, so that no line, however long or odd, takes long to read.
_BULLET = re.compile(r"[-*•][ \t]+(\S.*)")
_NUMBERED = re.compile(r"(\d{1,3}[.)])[ \t]+(\S.*)")
_HEADING = re.compile(r"#{1,6}[ \t]+(\S.*)")
_FENCE = re.compile(r"(?:```|~~~)[\w+.-]{0,20}")  # the fence, and at most a language's name
# A mark counts only at the edge of a word, with no space just inside it.
_BOLD = re.compile(r"(?<![\w*])\*\*(?=\S)(.+?)(?<=\S)\*\*(?![\w*])")
_ITALIC = re.compile(
    r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])"
    r"|(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])"
)


def to_html(text: str) -> str:
    """The text of an answer as safe HTML in the subset above."""
    blocks: list[str] = []
    paragraph: list[str] = []
    items: list[str] = []
    list_tag = ""

    def end_paragraph() -> None:
        if paragraph:
            blocks.append("<p>" + "<br>".join(paragraph) + "</p>")
            paragraph.clear()

    def end_list() -> None:
        nonlocal list_tag
        if items:
            inner = "".join(f"<li>{item}</li>" for item in items)
            blocks.append(f"<{list_tag}>{inner}</{list_tag}>")
            items.clear()
        list_tag = ""

    in_code = False
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if _FENCE.fullmatch(line):
            in_code = not in_code  # the marks around code are left off
            end_paragraph()
            end_list()
            continue
        if in_code:  # code is shown as it is: no marks read, its indentation kept
            indent = len(raw) - len(raw.lstrip(" "))
            paragraph.append("\u00a0" * indent + html.escape(raw.strip(" "), quote=True))
            continue
        if not line:
            end_paragraph()  # a list goes on past a blank line if another item follows
            continue
        bullet, numbered = _BULLET.fullmatch(line), _NUMBERED.fullmatch(line)
        if bullet or numbered:
            tag = "ul" if bullet else "ol"
            end_paragraph()
            if list_tag != tag:
                end_list()
                list_tag = tag
            if bullet:
                items.append(_inline(bullet.group(1)))
            elif numbered:  # the number stays as it was written
                items.append(html.escape(numbered.group(1)) + " " + _inline(numbered.group(2)))
            continue
        end_list()
        heading = _HEADING.fullmatch(line)
        title = heading.group(1).rstrip("#").rstrip() if heading else ""
        if title:  # not in the subset: shown as a line of bold text
            end_paragraph()
            blocks.append(f"<p><strong>{_inline(title)}</strong></p>")
            continue
        paragraph.append(_inline(line))
    end_paragraph()
    end_list()
    if not blocks and text.strip():  # nothing but marks: shown as the text it is
        return "<p>" + html.escape(text.strip(), quote=True).replace("\n", "<br>") + "</p>"
    return "".join(blocks)


def _inline(text: str) -> str:
    """One line: escaped, then bold, and italics inside and outside the bold (never
    across its edge, so that the tags always nest). A line too long for a sentence is
    left without them, so that the time this takes stays small whatever the text."""
    escaped = html.escape(text, quote=True)
    if len(text) > LONGEST_FORMATTED_LINE:
        return escaped
    made: list[str] = []
    done = 0
    for bold in _BOLD.finditer(escaped):
        made.append(_italics(escaped[done : bold.start()]))
        made.append("<strong>" + _italics(bold.group(1)) + "</strong>")
        done = bold.end()
    made.append(_italics(escaped[done:]))
    return "".join(made)


def _italics(escaped: str) -> str:
    return _ITALIC.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", escaped)
