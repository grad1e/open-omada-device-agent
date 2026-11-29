"""Radio (wifi-device) UCI: band mapping, channels, htmode and advanced settings."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping

from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import RadioAdvancedConfig, RadioBand, RadioConfig, RadioHardware
from .uci_syntax import WirelessState, _set

log = logging.getLogger("open_omada.openwrt.uci")


# wifi-device option that keeps the controller's U-APSD choice for a radio.
# SSID sections are rebuilt on every SSID change, so ``uapsd`` is re-applied
# to them from here.
UAPSD_RADIO_OPTION = "openomada_uapsd"
# Same for the DTIM period (``dtim_period`` is a wifi-iface option in OpenWrt).
DTIM_RADIO_OPTION = "openomada_dtim"
DTIM_RANGE = range(1, 256)
# A marker option records that the agent wrote a radio option, so switching the
# setting off removes only what the agent set.
BEACON_RANGE = range(40, 501)
AIRTIME_MODE = range(1, 2)
PROBE_THRESHOLD_RANGE = range(-95, 1)


def valid_dtim(value: int | None) -> bool:
    """True for a DTIM period the controller allows (1 to 255 beacons)."""
    return value in DTIM_RANGE


def _radio_advanced_lines(
    advanced: RadioAdvancedConfig,
    section: str,
    wireless_state: WirelessState,
    *,
    skip: set[str],
) -> tuple[str, ...]:
    """UCI lines for Maximum Associated Clients, RSSI Threshold and U-APSD."""
    lines: list[str] = []
    current = wireless_state.get(section, {})
    limits = (
        # Radio-wide client limit (hostapd iface_max_num_sta).
        ("maxassoc", advanced.max_clients),
        # Refuse association below this signal (hostapd rssi_reject_assoc_rssi).
        ("rssi_reject_assoc_rssi", advanced.rssi_threshold),
    )
    for option, limit in limits:
        if limit is None:
            continue
        if limit.enabled and limit.value is not None:
            lines.append(_set("wireless", section, option, str(limit.value)))
        elif option in current:
            lines.append(f"delete wireless.{section}.{option}")
    if advanced.uapsd is not None:
        value = "1" if advanced.uapsd else "0"
        lines.append(_set("wireless", section, UAPSD_RADIO_OPTION, value))
        for iface in _managed_ifaces(wireless_state, section):
            if iface not in skip:
                lines.append(_set("wireless", iface, "uapsd", value))
    beacon = advanced.beacon_interval
    if beacon is not None:
        lines.extend(
            _owned_option_lines(section, current, "beacon_int", beacon.enabled, beacon.value, BEACON_RANGE)
        )
    probe = advanced.probe_response_threshold
    if probe is not None:
        # hostapd ignores probe requests weaker than this signal (dBm).
        lines.extend(
            _owned_option_lines(
                section,
                current,
                "rssi_ignore_probe_request",
                probe.enabled,
                probe.value,
                PROBE_THRESHOLD_RANGE,
            )
        )
    if advanced.airtime_fairness is not None:
        # hostapd airtime_mode 1 shares airtime between stations by weight, equal by default.
        lines.extend(
            _owned_option_lines(section, current, "airtime_mode", advanced.airtime_fairness, 1, AIRTIME_MODE)
        )
    if advanced.dtim_period is not None:
        if valid_dtim(advanced.dtim_period):
            value = str(advanced.dtim_period)
            lines.append(_set("wireless", section, DTIM_RADIO_OPTION, value))
            for iface in _managed_ifaces(wireless_state, section):
                if iface not in skip:
                    lines.append(_set("wireless", iface, "dtim_period", value))
        else:
            log.warning(
                "Ignoring DTIM period %s for %s: outside 1-255, keeping the current value",
                advanced.dtim_period,
                section,
            )
    return tuple(lines)


def _owned_option_lines(
    section: str,
    current: Mapping[str, str],
    option: str,
    enabled: bool,
    value: int | None,
    valid: range,
) -> list[str]:
    """Set a radio option while the controller enables it, remove it afterwards."""
    marker = f"openomada_{option}"
    if enabled:
        if value not in valid:
            log.warning("Ignoring %s %s for %s: outside %s-%s", option, value, section, valid[0], valid[-1])
            return []
        return [_set("wireless", section, option, str(value)), _set("wireless", section, marker, "1")]
    if marker not in current:
        return []
    return [f"delete wireless.{section}.{marker}", f"delete wireless.{section}.{option}"]


def _radio_dtim(wireless_state: WirelessState) -> dict[str, str]:
    return {
        name: options[DTIM_RADIO_OPTION]
        for name, options in wireless_state.items()
        if options.get(".type") == "wifi-device" and DTIM_RADIO_OPTION in options
    }


def _radio_uapsd(wireless_state: WirelessState) -> dict[str, bool]:
    return {
        name: options[UAPSD_RADIO_OPTION] == "1"
        for name, options in wireless_state.items()
        if options.get(".type") == "wifi-device" and UAPSD_RADIO_OPTION in options
    }


def _managed_ifaces(wireless_state: WirelessState, device: str) -> tuple[str, ...]:
    return tuple(
        name
        for name, options in wireless_state.items()
        if options.get(".type") == "wifi-iface"
        and options.get("device") == device
        and options.get("openomada_managed") == "1"
    )


def _radio_lines(
    radio: RadioConfig,
    section: str,
    current_htmode: str | None = None,
    *,
    advertised_channels: tuple[int, ...] = (),
    hardware: RadioHardware | None = None,
) -> tuple[str, ...]:
    lines = []
    if radio.enabled is not None:
        lines.append(_set("wireless", section, "disabled", "0" if radio.enabled else "1"))
    if radio.channel == 0:
        # Omada Auto: let OpenWrt ACS choose, but only from the controller's
        # channel range. Without the list ACS may pick a DFS channel the
        # regulatory domain cannot run, and the radio goes down.
        lines.append(_set("wireless", section, "channel", "auto"))
        # channelRange only arrives when the radio is edited in the UI; reconnect
        # and Force Provision SETs omit it. Fall back to the channels the agent
        # advertised (no DFS), which is all the controller believes exists.
        channels = _acs_channels(radio)
        if advertised_channels:
            # The controller may still hold a range from another country or
            # DFS state (e.g. DFS channels saved while radar detection worked).
            channels = tuple(ch for ch in channels if ch in advertised_channels)
        channels = channels or advertised_channels
        if channels:
            lines.append(_set("wireless", section, "channels", " ".join(map(str, channels))))
    elif radio.channel is not None:
        lines.append(_set("wireless", section, "channel", str(radio.channel)))
    if radio.channel_width is not None or radio.wireless_mode is not None:
        htmode = _radio_htmode(radio, current_htmode, hardware)
        if htmode is None:
            log.warning(
                "Unknown Omada chanWidth code %s for %s; leaving htmode unchanged",
                radio.channel_width,
                section,
            )
        else:
            lines.append(_set("wireless", section, "htmode", htmode))
    if radio.tx_power is not None:
        lines.append(_set("wireless", section, "txpower", str(radio.tx_power)))
    return tuple(lines)


def usable_channels(
    capabilities: PlatformCapabilities,
    band: RadioBand,
) -> tuple[int, ...]:
    """Channels the radio may use now: radar channels only if CAC works."""
    hardware = capabilities.hardware_for(band)
    if hardware is None:
        return ()
    return tuple(ch.channel for ch in hardware.channels if hardware.dfs or not ch.radar)


def _acs_channels(radio: RadioConfig) -> tuple[int, ...]:
    channels = (_frequency_to_channel(radio.band, freq) for freq in radio.channel_range)
    return tuple(dict.fromkeys(ch for ch in channels if ch is not None))


def _frequency_to_channel(band: RadioBand, freq: int) -> int | None:
    if band is RadioBand.TWO_G:
        if freq == 2484:
            return 14
        if 2412 <= freq <= 2472:
            return (freq - 2407) // 5
        return None
    if band is RadioBand.SIX_G:
        return (freq - 5950) // 5 if 5955 <= freq <= 7115 else None
    return (freq - 5000) // 5 if 5160 <= freq <= 5885 else None


# UCI wifi-device ``band`` -> the Omada bands its radios fill, in order. A
# second 5 GHz radio is the controller's 5 GHz-2.
_UCI_BAND_SLOTS = {
    "2g": (RadioBand.TWO_G,),
    "5g": (RadioBand.FIVE_G, RadioBand.FIVE_G2),
    "6g": (RadioBand.SIX_G,),
}


def assign_radio_bands(uci_bands: Mapping[str, str]) -> dict[RadioBand, str]:
    """Omada band -> radio name, from each radio's UCI band (``2g``, ``5g``, ``6g``).

    Board radio order varies (radio0 is 5 GHz on many boards), so the band
    option decides. Two radios on one band are sorted by name: the first is
    5 GHz, the second 5 GHz-2. Radios without a known band are left out.
    """
    by_band: dict[str, list[str]] = {}
    for name, uci_band in uci_bands.items():
        if uci_band in _UCI_BAND_SLOTS:
            by_band.setdefault(uci_band, []).append(name)
    radios: dict[RadioBand, str] = {}
    for uci_band, names in by_band.items():
        for slot, name in zip(_UCI_BAND_SLOTS[uci_band], sorted(names, key=_natural_key)):
            radios[slot] = name
    return radios


def radio_sections_by_band(wireless_state: WirelessState) -> dict[RadioBand, str]:
    """Omada band -> ``wifi-device`` section, from ``uci show wireless``."""
    return assign_radio_bands(
        {
            name: options.get("band", "")
            for name, options in wireless_state.items()
            if options.get(".type") == "wifi-device"
        }
    )


def _natural_key(name: str) -> tuple[object, ...]:
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name))


def _radio_section(band: RadioBand, radio_id: int | None, radios: Mapping[RadioBand, str]) -> str:
    """The ``wifi-device`` for ``band``; radio number only when UCI has no bands."""
    if band in radios:
        return radios[band]
    if radio_id is not None:
        return f"radio{radio_id}"
    return {
        RadioBand.TWO_G: "radio0",
        RadioBand.FIVE_G: "radio1",
        RadioBand.FIVE_G2: "radio2",
        RadioBand.SIX_G: "radio3",
    }[band]


# Omada sends ``wirelessBasic_*.chanWidth`` as an enum code, not MHz.
# Observed: 2 -> 20 MHz (EAP650 radioSetting2g with bandWidth "20MHz"),
# 3 -> 40 MHz (lab, Controller 6.3.0.111), 5 -> 80 MHz (EAP650 radioSetting5g
# with bandWidth "80MHz", and lab), 7 -> 160 MHz (lab, channel 36).
# "Auto" widths (lab, Controller 6.3.0.111): 4 = 20/40 Auto (2.4 GHz),
# 6 = 20/40/80 Auto (5 GHz). They map to the widest width of the set; hostapd
# still narrows on 2.4 GHz when overlapping BSSes forbid 40 MHz.
OMADA_CHANNEL_WIDTH_MHZ: dict[int, int] = {2: 20, 3: 40, 4: 40, 5: 80, 6: 80, 7: 160}


_HTMODE_FAMILY = re.compile(r"^(NOHT|EHT|HE|VHT|HT)", re.IGNORECASE)


_HTMODE_MHZ = re.compile(r"(\d+)$")


# Omada ``wirelessBasic_*.wirelessMode`` codes (Controller 6.3.0.111 UI enum;
# 3, 4, 7 and 13 confirmed in the lab). "Auto" is sent as no key at all.
# Each mode maps to the newest OpenWrt htmode family it allows.
OMADA_WIRELESS_MODE_FAMILY: dict[int, str] = {
    3: "NOHT",  # 802.11b/g mixed
    4: "HT",  # 802.11b/g/n mixed
    13: "HE",  # 802.11b/g/n/ax mixed
    17: "EHT",  # 802.11b/g/n/ax/be mixed
    7: "HT",  # 802.11a/n mixed
    10: "VHT",  # 802.11a/n/ac mixed
    16: "HE",  # 802.11a/n/ac/ax mixed
    18: "EHT",  # 802.11a/n/ac/ax/be mixed
}


_FAMILY_RANK = {"NOHT": 0, "HT": 1, "VHT": 2, "HE": 3, "EHT": 4}


def _hardware_family(band: RadioBand, hardware: RadioHardware | None) -> str | None:
    if hardware is None:
        return None
    if hardware.he:
        return "HE"
    if hardware.vht and band is not RadioBand.TWO_G:
        return "VHT"
    return "HT"


def _radio_htmode(
    radio: RadioConfig,
    current_htmode: str | None = None,
    hardware: RadioHardware | None = None,
) -> str | None:
    """OpenWrt htmode for the radio's Omada wireless mode and channel width.

    Auto mode (no ``wirelessMode``) uses the newest family the hardware
    supports; an explicit mode is capped at it. Without hardware details the
    radio's current family is kept, so an 802.11ax radio is not downgraded.
    """
    if radio.channel_width is not None:
        mhz = OMADA_CHANNEL_WIDTH_MHZ.get(radio.channel_width)
    else:
        match = _HTMODE_MHZ.search(current_htmode or "")
        mhz = int(match.group(1)) if match else 20
    if mhz is None:
        return None
    best = _hardware_family(radio.band, hardware)
    requested = OMADA_WIRELESS_MODE_FAMILY.get(radio.wireless_mode or 0)
    current = _HTMODE_FAMILY.match(current_htmode or "")
    if requested is not None:
        family = requested
        if best is not None and _FAMILY_RANK[family] > _FAMILY_RANK[best]:
            family = best
    elif best is not None:
        family = best
    elif current and current.group(1).upper() != "NOHT":
        family = current.group(1).upper()
    else:
        family = "HT" if radio.band is RadioBand.TWO_G else "VHT"
    if family == "NOHT":
        return "NOHT"
    if family == "VHT" and radio.band is RadioBand.TWO_G:
        family = "HT"
    if family == "HT" and mhz > 40:
        if requested is not None or best is not None:
            mhz = 40  # 802.11n stops at 40 MHz
        else:
            family = "VHT"
    return f"{family}{mhz}"
