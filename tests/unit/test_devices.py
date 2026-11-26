"""Level A: the device label made from a browser's User-Agent header (5.3, 7.5)."""

import pytest

from kidschat.accounts.devices import device_label
from kidschat.accounts.sessions import MAX_DEVICE_LABEL

pytestmark = pytest.mark.unit

CHROME = "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0"

# The headers the family's devices send (3.3), and a few others.
KNOWN = [
    (f"Mozilla/5.0 (Linux; Android 13; SM-X200) {CHROME} Safari/537.36", "Android tablet · Chrome"),
    (f"Mozilla/5.0 (Linux; Android 10; K) {CHROME} Safari/537.36", "Android tablet · Chrome"),
    (
        f"Mozilla/5.0 (Linux; Android 10; K) {CHROME} Mobile Safari/537.36",
        "Android phone · Chrome",
    ),
    (
        "Mozilla/5.0 (Linux; Android 13; SAMSUNG SM-X200) AppleWebKit/537.36 (KHTML, like Gecko) "
        "SamsungBrowser/26.0 Chrome/122.0.0.0 Safari/537.36",
        "Android tablet · Samsung Internet",
    ),
    (
        f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {CHROME} Safari/537.36 Edg/131.0.0.0",
        "Windows PC · Edge",
    ),
    (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {CHROME} Safari/537.36", "Windows PC · Chrome"),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
        "Windows PC · Firefox",
    ),
    (
        "Mozilla/5.0 (iPad; CPU OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.6 Mobile/15E148 Safari/604.1",
        "iPad · Safari",
    ),
    (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) CriOS/131.0.0.0 Mobile/15E148 Safari/604.1",
        "iPhone · Chrome",
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.6 Safari/605.1.15",
        "Mac · Safari",
    ),
    (f"Mozilla/5.0 (X11; Linux x86_64) {CHROME} Safari/537.36", "Linux PC · Chrome"),
    (f"Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) {CHROME} Safari/537.36", "Chromebook · Chrome"),
]


@pytest.mark.parametrize(("header", "label"), KNOWN)
def test_a_known_browser_gets_a_plain_label(header: str, label: str) -> None:
    assert device_label(header) == label


@pytest.mark.parametrize("header", [None, "", "curl/8.5.0", "python-httpx/0.28"])
def test_an_unknown_browser_is_called_unknown(header: str | None) -> None:
    assert device_label(header) == "Unknown · Unknown"


def test_nothing_the_browser_sent_ends_up_in_the_label() -> None:
    """The header is anyone's to set; the label is shown on a parent page."""
    hostile = "<script>alert(1)</script> Windows Chrome' OR 1=1 -- " + "x" * 5000
    assert device_label(hostile) == "Windows PC · Chrome"


def test_every_label_fits_a_session_row() -> None:
    for header, _ in KNOWN:
        assert 1 <= len(device_label(header)) <= MAX_DEVICE_LABEL
