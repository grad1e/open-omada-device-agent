"""Rate control UCI: legacy rates and the minimum rate per SSID."""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from ....contexts.wireless.domain import CCK_RATES, RadioBand, RateControl, WirelessNetwork
from .uci_radio import _radio_section
from .uci_syntax import WirelessState, _set

log = logging.getLogger("open_omada.openwrt.uci")


# wifi-device option marking rate options the agent wrote, so it only removes
# its own.
RATE_CONTROL_OPTION = "openomada_rates"


# Each agent SSID's own Rate Control as "rateCtl,manageRateCtl", so an
# incremental SET that carries only other SSIDs can still work out the radio's rates.
RATE_CONTROL_SSID_OPTION = "openomada_rate_ctl"


def _stored_rate_control(value: str | None) -> RateControl | None:
    """The Rate Control stored on an SSID section; None when missing or unreadable."""
    if not value:
        return None
    try:
        rate_ctl, manage = (int(part) for part in value.split(","))
    except ValueError:
        return None
    control = RateControl.from_codes(rate_ctl, manage)
    return None if control.unknown_bits else control


_RATE_OPTIONS = ("supported_rates", "basic_rate", "beacon_rate")


def _band_rates(rate_control: RateControl, band: RadioBand) -> tuple[int, ...]:
    """Allowed rates on ``band``: 802.11b (CCK) rates exist on 2.4 GHz only."""
    if band == RadioBand.TWO_G:
        return rate_control.rates
    return tuple(rate for rate in rate_control.rates if rate not in CCK_RATES)


def _rate_codes(wlan: WirelessNetwork) -> tuple[int, int]:
    control = wlan.rate_control
    if control is None or not control.enabled:
        return (0, 0)
    return control.to_codes()


def _rate_control_errors(wlan: WirelessNetwork) -> list[str]:
    control = wlan.rate_control
    if control is None:
        return []
    errors = []
    if control.unknown_bits:
        errors.append(f"unsupported 802.11 Rate Control bits {control.unknown_bits:#x}")
    if control.enabled and not _band_rates(control, wlan.band):
        errors.append(f"802.11 Rate Control on {wlan.band.value} allows no rate")
    if (
        control.enabled
        and control.management_rate is not None
        and wlan.band != RadioBand.TWO_G
        and control.management_rate in CCK_RATES
    ):
        # hostapd would find no basic rate the radio can use and not start it.
        errors.append(f"802.11 management rate {control.management_rate} kb/s does not exist on {wlan.band.value}")
    return errors


def _rate_control_lines(
    band: RadioBand,
    active_wlans: Sequence[WirelessNetwork],
    wireless_state: WirelessState,
    radios: Mapping[RadioBand, str],
    untouched: Mapping[str, RadioBand] | None = None,
) -> tuple[str, ...]:
    """Radio rate options for ``band``: hostapd sets rates per radio, not per SSID.

    ``untouched`` are agent SSIDs an incremental SET does not carry. Their
    Rate Control comes from the ``openomada_rate_ctl`` option the agent wrote
    when it built them. A radio with such an SSID that has no stored value
    (built by an older agent version) keeps its rates until a full sync.
    """
    wanted_by_radio: dict[str, set[RateControl | None]] = {}
    for wlan in active_wlans:
        if wlan.band == band:
            control = wlan.rate_control if wlan.rate_control is not None and wlan.rate_control.enabled else None
            wanted_by_radio.setdefault(_radio_section(wlan.band, wlan.radio_id, radios), set()).add(control)
    unknown: set[str] = set()
    for name, ssid_band in (untouched or {}).items():
        if ssid_band != band:
            continue
        options = wireless_state.get(name, {})
        radio = options.get("device") or _radio_section(band, None, radios)
        stored = _stored_rate_control(options.get(RATE_CONTROL_SSID_OPTION))
        if stored is None:
            unknown.add(radio)
            continue
        wanted_by_radio.setdefault(radio, set()).add(stored if stored.enabled else None)
    sections = set(wanted_by_radio)
    if not sections and not unknown and (band in radios or not radios):
        # No SSIDs left on the band: still clear the rates the agent set.
        sections = {_radio_section(band, None, radios)}
    lines: list[str] = []
    for section in sorted(sections):
        wanted = wanted_by_radio.get(section, set())
        if section in unknown:
            owned = wireless_state.get(section, {}).get(RATE_CONTROL_OPTION) == "1"
            if owned or any(control is not None for control in wanted):
                # Only warn when the result could differ: the radio has agent
                # rates, or an SSID in this SET asks for some.
                log.warning(
                    "An SSID on %s has no stored 802.11 Rate Control (built by an older agent version); "
                    "the radio keeps its rates until the next full sync (Force Provision)",
                    section,
                )
            continue
        control = next(iter(wanted)) if len(wanted) == 1 else None
        if len(wanted) > 1:
            log.warning(
                "SSIDs on %s ask for different 802.11 Rate Control; OpenWrt sets rates per radio, "
                "so the radio keeps its default rates",
                section,
            )
        owned = wireless_state.get(section, {}).get(RATE_CONTROL_OPTION) == "1"
        if control is None:
            if owned:
                lines.extend(f"delete wireless.{section}.{option}" for option in (*_RATE_OPTIONS, RATE_CONTROL_OPTION))
            continue
        rates = _band_rates(control, band)
        supported = sorted(set(rates) | ({control.management_rate} if control.management_rate else set()))
        if control.management_rate:
            basic = sorted({control.management_rate} | (set(rates) if control.require_minimum else set()))
        else:
            basic = list(rates) if control.require_minimum else [rates[0]]
        lines.extend(f"delete wireless.{section}.{option}" for option in _RATE_OPTIONS)
        lines.extend(f"add_list wireless.{section}.supported_rates='{rate}'" for rate in supported)
        lines.extend(f"add_list wireless.{section}.basic_rate='{rate}'" for rate in basic)
        if control.beacon_1mbps and band == RadioBand.TWO_G:
            # hostapd beacon_rate is in 100 kb/s units (Validated: Jio, mt76).
            lines.append(_set("wireless", section, "beacon_rate", "10"))
        elif control.beacon_1mbps and band in (RadioBand.FIVE_G, RadioBand.FIVE_G2):
            # The same bit reads "Send Beacons at 6 Mbps" on 5 GHz (Observed:
            # lab). Without beacon_rate, hostapd sends beacons at the lowest
            # basic rate, which is higher when a minimum rate is set.
            lines.append(_set("wireless", section, "beacon_rate", "60"))
        lines.append(_set("wireless", section, RATE_CONTROL_OPTION, "1"))
    return tuple(lines)
