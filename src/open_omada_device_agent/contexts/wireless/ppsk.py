"""PPSK profiles (SET key ``ppskV3``).

When the AP reports the ``ppskV3`` component, the controller stops sending
the keys inside the SSID. The SSID's ``ppsk`` holds only
``psksProfileId``, and the keys come in ``ppskV3`` (Observed: lab,
Controller 6.3.0.112, 2026-12-10)::

    {"ppskV3": {"ppsks": [{"id": 1001, "operation": 1,
      "ssidId": 2002, "psks": [{"psk": "...", "pmk": "...",
      "vlan": 20, "downLimit": 2000, "upLimit": 3072,
      "expiration": {"type": 3, "dayStart": 18420, "dayEnd": 25440}}]}]}}

A full sync sends every profile with ``operation`` 1. An edit sends the
whole profile again with ``operation`` 3, together with the SSIDs that use
it. ``vlan`` is left out when the key has none.

Rate limits and expiry are set once per profile in the UI and copied into
every key (Observed). Limits are in Kbps: 3 Mbps arrives as 3072, and 0 is
no limit. Expiry types:

- 0: permanent.
- 1: Valid Dates, ``start`` and ``end`` in epoch seconds (Inferred:
  controller code; not captured).
- 2: Validity Length, ``start`` (when the key was made) and ``end``
  (start + the length) in epoch seconds (Observed).
- 3: Daily, ``dayStart`` and ``dayEnd`` in seconds since local midnight
  (Observed: 05:07-07:04 arrived as 18420-25440).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ...shared.domain import SecretValue

OPERATION_DELETE = 2

EXPIRY_PERMANENT = 0
EXPIRY_DATES = 1
EXPIRY_LENGTH = 2
EXPIRY_DAILY = 3
EXPIRY_TYPES = (EXPIRY_PERMANENT, EXPIRY_DATES, EXPIRY_LENGTH, EXPIRY_DAILY)
SECONDS_PER_DAY = 86400


@dataclass(frozen=True)
class PpskExpiry:
    kind: int = EXPIRY_PERMANENT
    start: int | None = None
    end: int | None = None
    day_start: int | None = None
    day_end: int | None = None

    @property
    def timed(self) -> bool:
        return self.kind in (EXPIRY_DATES, EXPIRY_LENGTH, EXPIRY_DAILY)

    def active(self, now: datetime) -> bool:
        """True while a client may join with the key.

        An expiry the agent cannot read counts as permanent, so a new or
        malformed type never locks every client out.
        """
        if self.kind in (EXPIRY_DATES, EXPIRY_LENGTH):
            stamp = now.timestamp()
            if self.start is not None and stamp < self.start:
                return False
            return self.end is None or stamp < self.end
        if self.kind == EXPIRY_DAILY and self.day_start is not None and self.day_end is not None:
            second = now.hour * 3600 + now.minute * 60 + now.second
            start, end = self.day_start % SECONDS_PER_DAY, self.day_end % SECONDS_PER_DAY
            if start == end:
                return True
            if start < end:
                return start <= second < end
            # A window that runs past midnight (the UI does not allow one).
            return second >= start or second < end
        return True

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind}
        for name, value in (
            ("start", self.start), ("end", self.end),
            ("dayStart", self.day_start), ("dayEnd", self.day_end),
        ):
            if value is not None:
                data[name] = value
        return data

    @classmethod
    def from_dict(cls, data: Any) -> PpskExpiry:
        if not isinstance(data, dict):
            return cls()

        def number(name: str) -> int | None:
            value = data.get(name)
            if isinstance(value, bool) or value is None:
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        return cls(
            kind=number("type") or EXPIRY_PERMANENT,
            start=number("start"),
            end=number("end"),
            day_start=number("dayStart"),
            day_end=number("dayEnd"),
        )


@dataclass(frozen=True)
class PpskProfileKey:
    """One key of a PPSK profile."""
    key: SecretValue = field(repr=False)
    mac: str | None = None
    vlan: int | None = None
    down_kbps: int = 0
    up_kbps: int = 0
    expiry: PpskExpiry = PpskExpiry()


@dataclass(frozen=True)
class PpskProfile:
    profile_id: int
    ssid_id: int | None
    keys: tuple[PpskProfileKey, ...] = ()
    operation: int | None = None

    @property
    def deleted(self) -> bool:
        return self.operation == OPERATION_DELETE

    @property
    def timed(self) -> bool:
        return any(key.expiry.timed for key in self.keys)

    def active_keys(self, now: datetime) -> tuple[PpskProfileKey, ...]:
        return tuple(key for key in self.keys if key.expiry.active(now))

    def limits(self) -> tuple[int, int]:
        """(down, up) Kbps for every client of the profile; 0 is no limit.

        The UI sets one limit per profile. If keys ever differ, the lowest
        limit is used, so no client gets more than its own key allows.
        """
        def lowest(values: list[int]) -> int:
            limited = [value for value in values if value > 0]
            return min(limited) if limited else 0

        return (
            lowest([key.down_kbps for key in self.keys]),
            lowest([key.up_kbps for key in self.keys]),
        )


@dataclass(frozen=True)
class PpskProfileChange:
    """``ppskV3`` of one SET. On a full sync it is the complete list."""
    profiles: tuple[PpskProfile, ...] = ()
    complete: bool = False
