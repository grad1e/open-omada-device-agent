"""Helpers for loading agent-owned nftables tables."""
from __future__ import annotations

from collections.abc import Callable
import time

RETRY_FIRST_SECONDS = 30.0
RETRY_MAX_SECONDS = 600.0


class FailedLoad:
    """The table ``nft`` last refused, and when to try it again.

    The checks run every second, so a table the kernel refuses must not be
    loaded and logged each time. But the cause may also pass, such as an
    interface that went away during a Wi-Fi reload, so the same table is tried
    again after 30 s, then after twice as long each time, up to 10 minutes.
    Another table or a new interface list is tried at once.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._key: object = None
        self._wait = 0.0
        self._next_at = 0.0
        self.error = ""

    def holds_back(self, *key: object) -> bool:
        return key == self._key and self._clock() < self._next_at

    def record(self, error: str, *key: object) -> None:
        self._wait = min(self._wait * 2, RETRY_MAX_SECONDS) if key == self._key else RETRY_FIRST_SECONDS
        self._key = key
        self.error = error
        self._next_at = self._clock() + self._wait

    def retry_now(self) -> None:
        self._next_at = 0.0

    def clear(self) -> None:
        self._key = None


def replace_table_script(family: str, name: str, table: str) -> str:
    """One ``nft -f -`` script that swaps ``table`` in for the old table.

    nft applies a file as a single transaction, so the old rules stay until
    the new table loads, and a failed load leaves them in place. The empty
    ``table`` line creates the table when it does not exist yet, so the
    ``delete`` cannot fail.
    """
    return f"table {family} {name} {{}}\ndelete table {family} {name}\n{table}"
