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
    """

    non_stick: bool = False
    ping_pong_suppression: bool = False
    ai_roaming: bool = False
    fast_roaming: bool = False
    dual_band: bool = False
    force_disassociation: bool = False
