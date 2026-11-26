"""A short label for the browser a session was started from (ARCHITECTURE.md 5.3, 7.5).

The parent's list of an account's sessions shows, for each, a device label such as
"Android tablet · Chrome". It is worked out from what the browser says about itself (its
User-Agent header), which anyone can set to anything: the label is a hint for the
parent, not proof. (An iPad, and a large Android tablet set to "desktop site", call
themselves a Mac or a Linux PC, and are labelled so.) The header itself is never stored
or shown. The label is put together from the fixed words below only, so nothing a browser
sends can end up on a parent page.
"""

from __future__ import annotations

UNKNOWN = "Unknown"

# The first match wins, so the more particular names come first: an Edge browser also
# says "Chrome" and "Safari", and an Android device also says "Linux".
_DEVICES = (
    ("iPad", "iPad"),
    ("iPhone", "iPhone"),
    ("Android", "Android"),  # told apart as phone or tablet below
    ("Windows", "Windows PC"),
    ("CrOS", "Chromebook"),
    ("Macintosh", "Mac"),
    ("Linux", "Linux PC"),
)
_BROWSERS = (
    ("Edg", "Edge"),
    ("SamsungBrowser", "Samsung Internet"),
    ("OPR", "Opera"),
    ("Firefox", "Firefox"),
    ("FxiOS", "Firefox"),
    ("Chrome", "Chrome"),
    ("CriOS", "Chrome"),
    ("Safari", "Safari"),
)


def device_label(user_agent: str | None) -> str:
    """Return a label such as "Android tablet · Chrome" for a User-Agent header."""
    text = user_agent or ""
    device = _first(_DEVICES, text)
    if device == "Android":
        # Android browsers put "Mobile" in the header on phones and leave it out on tablets.
        device = "Android phone" if "Mobile" in text else "Android tablet"
    return f"{device} · {_first(_BROWSERS, text)}"


def _first(names: tuple[tuple[str, str], ...], text: str) -> str:
    return next((label for marker, label in names if marker in text), UNKNOWN)
