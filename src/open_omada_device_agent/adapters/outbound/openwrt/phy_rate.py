"""Top PHY rate of a radio, for INFORM ``wSettings_*.txR``.

An EAP225 sends the rate of its top MCS at the radio's current width as text:
``"144.4Mbps"`` on 2.4 GHz at 20 MHz, ``"400.0Mbps"`` on 5 GHz at 40 MHz and
``"866.7Mbps"`` at 80 MHz, with two streams (Observed: lab controller log,
Controller 6.3.0.112). Those are the 802.11 rates with the short guard
interval: HT MCS 7, VHT MCS 9. HE and EHT use MCS 11 and 13 with the 0.8 us
guard interval here; no EAP's value for them has been seen (Inferred).
"""
from __future__ import annotations

import re

# Data subcarriers per width, and symbol time in microseconds with the
# shortest guard interval.
_HT_VHT_SUBCARRIERS = {20: 52, 40: 108, 80: 234, 160: 468}
_HE_SUBCARRIERS = {20: 234, 40: 468, 80: 980, 160: 1960, 320: 3920}
_HT_VHT_SYMBOL_US = 3.6
_HE_SYMBOL_US = 13.6

_FAMILY = re.compile(r"^(EHT|HE|VHT|HT)")
_WIDTH = re.compile(r"(\d+)")


def top_phy_rate(htmode: str, bandwidth: str, streams: int, *, two_g: bool = False) -> str | None:
    """``"866.7Mbps"`` for VHT at 80 MHz with two streams; None if unknown.

    ``htmode`` is the uci mode (``VHT80``, ``HE40``); ``bandwidth`` the width
    the radio runs on (``"80MHz"``), which may be narrower than the mode's.
    """
    family = _FAMILY.match(htmode.upper())
    width = _WIDTH.search(bandwidth) or _WIDTH.search(htmode)
    if family is None or width is None or streams < 1:
        return None
    name, mhz = family.group(1), int(width.group(1))
    if two_g and name == "VHT":
        # VHT is a 5 GHz mode; OpenWrt allows it on 2.4 GHz for 256-QAM, but
        # the agent reports such a radio as b/g/n (rdMode), so rate it as HT.
        name = "HT"
    if name == "HT":
        if mhz not in (20, 40):
            return None
        # 64-QAM, rate 5/6: 5 bits per subcarrier.
        rate = _HT_VHT_SUBCARRIERS[mhz] * 5 / _HT_VHT_SYMBOL_US
    elif name == "VHT":
        if mhz not in _HT_VHT_SUBCARRIERS:
            return None
        # MCS 9 (256-QAM 5/6) is not allowed at 20 MHz for most stream counts;
        # MCS 8 (256-QAM 3/4) is the top there.
        bits = 6 if mhz == 20 and streams not in (3, 6) else 8 * 5 / 6
        rate = _HT_VHT_SUBCARRIERS[mhz] * bits / _HT_VHT_SYMBOL_US
    else:
        if mhz not in _HE_SUBCARRIERS or (name == "HE" and mhz == 320):
            return None
        # HE MCS 11 (1024-QAM 5/6), EHT MCS 13 (4096-QAM 5/6).
        bits = 10 * 5 / 6 if name == "HE" else 12 * 5 / 6
        rate = _HE_SUBCARRIERS[mhz] * bits / _HE_SYMBOL_US
    return f"{rate * streams:.1f}Mbps"
