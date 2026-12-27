"""Level B tests run the whole app against the stand-in model server (ARCHITECTURE.md 9.2).

The stand-in arrives with backlog story M0-04; until then this file only keeps
the level B test folder wired into the harness.
"""

import pytest

pytestmark = pytest.mark.integration


def test_level_b_harness_is_wired() -> None:
    assert True
