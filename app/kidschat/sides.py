"""The two sides of the app: family and parent (ARCHITECTURE.md 4.3, C2).

Which listener a request arrived on is the sole basis for treating it as a family or a
parent request. The same two words are stored in the database (5.3: ``session.side``,
``signin_failure.side``), so they are defined here, in a module that imports nothing
else from the app: the data layer can use them without loading the web framework.
"""

from __future__ import annotations

from enum import StrEnum


class Side(StrEnum):
    FAMILY = "family"
    PARENT = "parent"
