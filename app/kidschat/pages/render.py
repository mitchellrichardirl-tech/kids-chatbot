"""Rendering pages (ARCHITECTURE.md 4.4 "Pages", 7.6).

Pages are server-rendered from the templates in ``templates/`` next to this module, with
a small amount of plain JavaScript from ``static/``. Nothing is loaded from outside the
system, and nothing is written inline: the content security policy of 7.6, which
``create_app`` sends with every answer, allows scripts and styles from ``/static`` only.

Each account has a colour from ``COLOURS``, a fixed palette (5.3: "chosen from a
built-in set"); the style sheet has one class per colour. A colour that is not on the
palette, or none, is shown in grey. Pictures (5.3) are not offered yet: no built-in set
of pictures exists (BACKLOG.md OQ-39).
"""

from __future__ import annotations

from pathlib import Path

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from kidschat.accounts.service import Account

HERE = Path(__file__).parent
STATIC_FOLDER = HERE / "static"

COLOURS = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")
"""The palette an account's colour is chosen from (set-up, M1-18; adding an account, M1-16b)."""

_templates = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(default=True, default_for_string=True),
    undefined=StrictUndefined,
)


def page(template: str, status: int = 200, **values: object) -> HTMLResponse:
    """Render one page from its template and the values it shows."""
    body = _templates.get_template(template).render(**values)
    return HTMLResponse(body, status_code=status)


def colour_class(colour: str | None) -> str:
    """The style-sheet class of an account's colour: one of the palette, or "none"."""
    return colour if colour in COLOURS else "none"


def person_of(account: Account) -> dict[str, object]:
    """What the pages show of a chat account: its number, first name and colour."""
    return {
        "id": account.id,
        "name": account.display_name,
        "initial": account.display_name[:1].upper(),
        "colour": colour_class(account.colour),
    }
