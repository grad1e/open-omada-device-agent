"""Site roaming and band steering settings (SET keys ``roaming`` and ``bandSteering``).

Field names and values are the ones the controller sends (Observed: lab,
Controller 6.3.0.112, components ``roaming`` 1.3 and ``bandSteer`` 1.1).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class BandSteeringMode(Enum):
    """Site Settings > Band Steering. ``bandSteering.mode`` on the wire."""

    DISABLE = 0
    PREFER_HIGH_BAND = 1  # "Prefer 5 GHz / 6 GHz"
    BALANCE = 2


@dataclass(frozen=True)
class BandSteeringSettings:
    mode: BandSteeringMode


@dataclass(frozen=True)
class RoamingSettings:
    """Site Settings > Wireless Features roaming switches.

    Only ``non_stick`` changes what the agent does. Fast Roaming is applied
    per SSID (802.11r), and Ping-Pong Suppression and AI Roaming have no
    OpenWrt counterpart; they are kept so the agent can log them.

    ``None`` means the controller left the switch out. It leaves out empty
    fields, so a ``roaming`` item may carry only some of them (Inferred:
    controller 6.4.0.53 message class, and Non-Stick going off after WLAN
    Optimization). A missing switch keeps its value.
    """

    non_stick: bool | None = None
    ping_pong_suppression: bool | None = None
    ai_roaming: bool | None = None
    fast_roaming: bool | None = None
    dual_band: bool | None = None
    force_disassociation: bool | None = None
