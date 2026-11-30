"""OpenWrt platform adapter for AP WLAN configuration.

This module is deliberately below the Omada domain layer.  ECSP parsers produce
domain objects; this adapter turns supported domain objects into UCI changes.
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .... import config
from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import MacFilterState, RadioBand, WirelessNetwork
from ....contexts.wireless.schedule import ScheduleState
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .uci_syntax import WirelessState, _set, _slug, parse_uci_show
from .uci_radio import (
    _radio_advanced_lines,
    _radio_lines,
    _radio_dtim,
    _radio_section,
    _radio_uapsd,
    radio_sections_by_band,
    usable_channels,
    valid_dtim,
)
from .uci_security import (
    _fast_transition_lines,
    _owe_requested,
    _owe_transition,
    _pmf_lines,
    _psk_encryption,
    _psk_errors,
    _security_mode_errors,
    _wlan_psk_key,
)
from .uci_rates import (
    RATE_CONTROL_SSID_OPTION,
    _rate_codes,
    _rate_control_errors,
    _rate_control_lines,
)
from .uci_mac_filter import MAC_FILTER_BANDS, _mac_filter_errors, _mac_filter_lines
from .uci_schedule import _schedule_errors, _schedule_lines


log = logging.getLogger("open_omada.openwrt.uci")

# Omada RSSI Threshold range (dBm) accepted for hostapd rssi_reject_assoc_rssi.
RSSI_THRESHOLD_RANGE = range(-100, 0)
# SSID VLANs are tagged on top of the LAN bridge.
LAN_BRIDGE = "br-lan"


class OpenWrtUciAdapter:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        management_vlan_interface: str | None = None,
        management_vlan_device: str | None = None,
        portal_network: str = "",
        state_file: Path | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._management_vlan_interface = management_vlan_interface
        self._management_vlan_device = management_vlan_device
        self._portal_network = portal_network
        # MAC filter groups, WLAN schedules and their SSID links as last
        # applied. Changes arrive one rule at a time, so the state is saved to
        # survive an agent restart.
        self._state_file = state_file
        self._mac_filter, self._schedule = _load_wireless_state(state_file)
        # Local time in the site time zone the agent wrote to OpenWrt. A
        # running agent follows a zone change: OpenWrt's libc re-reads
        # /etc/TZ (Observed: Jio, offset changed without a restart).
        self._clock = clock
        self._ticked = False

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        # An incremental SET that does not fit is refused with nothing applied,
        # so "applied N" would be wrong there.
        capacity_warning = _capacity_warning(update, capabilities) if update.wlan_lists_complete else ""
        if capacity_warning:
            log.warning(capacity_warning)
        errors = validate_update(
            update,
            capabilities,
            management_vlan_interface=self._management_vlan_interface,
            management_vlan_device=self._management_vlan_device,
        )
        for wlan in update.wlans:
            log.info(
                "SSID %s %s security: pskVer=%s pskCipher=%s pmfMode=%s 802.11r=%s mobilityDomain=%s"
                " loadBalance=%s owe=%s oweSsidName=%r",
                wlan.band.value,
                wlan.index if wlan.index is not None else wlan.ssid_id,
                wlan.security.psk_version,
                wlan.security.psk_cipher,
                wlan.security.pmf_mode,
                wlan.security.fast_roaming,
                wlan.security.ft_mobility_domain,
                wlan.load_balance,
                wlan.security.raw.get("oweEnable"),
                wlan.security.raw.get("oweSsidName"),
            )
        mac_filter = self._mac_filter
        if update.mac_filter is not None:
            errors = (*errors, *_mac_filter_errors(update.mac_filter))
            mac_filter = mac_filter.apply(update.mac_filter, full_sync=update.config_version is not None)
        schedule = self._schedule
        if update.schedule is not None:
            errors = (*errors, *_schedule_errors(update.schedule))
            schedule = schedule.apply(update.schedule, full_sync=update.config_version is not None)
            if update.schedule.mode not in (None, 0):
                log.warning("schedulerGlobal mode %s is Unknown; applying it like mode 0", update.schedule.mode)
        if errors:
            return self._refuse(update, capabilities, errors)

        for radio in update.radios:
            log.info(
                "Radio %s settings: enabled=%s wirelessMode=%s chanWidth=%s channel=%s txPower=%s",
                radio.band.value,
                radio.enabled,
                radio.wireless_mode,
                radio.channel_width,
                radio.channel,
                radio.tx_power,
            )
        for advanced in update.radio_advanced:
            if advanced.ofdma is False:
                log.info(
                    "OFDMA off requested for %s; OpenWrt has no switch for it, "
                    "the driver keeps OFDMA on for Wi-Fi 6",
                    advanced.band.value,
                )
        if any(wlan.load_balance for wlan in update.wlans) and not capabilities.has_usteer:
            log.info(
                "Load Balance on: 802.11k%s advertised only; no steering daemon "
                "(usteer) moves clients",
                "/v" if capabilities.supports_80211v else "",
            )
        read_state = self._wireless_state(update)
        wireless_state = read_state or {}
        if update.wlans and not update.wlan_lists_complete and read_state is None:
            # Without the state the count sees 0 used slots, so an add on a
            # full radio would be written and answered as success.
            return ReconciliationResult(
                applied=False,
                changed=False,
                error="cannot read the wireless config (uci show wireless failed); "
                "refusing an SSID change that cannot be checked against the SSID limit",
            )
        limit_errors = _ssid_limit_errors(update, capabilities, wireless_state)
        if limit_errors and not update.wlan_lists_complete:
            return ReconciliationResult(applied=False, changed=False, error="; ".join(limit_errors))
        # A full sync carries every setting. Refusing all of it for one SSID
        # that does not fit would leave the radios and the other SSIDs out of
        # date (Observed, lab 6.3.0.112: the controller then marks every
        # feature failed). So apply what fits and still fail the SET.
        limit_error = "; ".join(limit_errors)
        radios = radio_sections_by_band(wireless_state)
        missing = _missing_radio_errors(update, capabilities, radios)
        if missing:
            return ReconciliationResult(applied=False, changed=False, error="; ".join(missing))
        batch = build_uci_batch(
            update,
            capabilities,
            management_vlan_interface=self._management_vlan_interface,
            management_vlan_device=self._management_vlan_device,
            current_htmodes=self._current_htmodes(update, radios),
            wireless_state=wireless_state,
            portal_network=self._portal_network,
            mac_filter=mac_filter,
            mac_filter_changed=update.mac_filter is not None,
            schedule=schedule,
            schedule_changed=update.schedule is not None,
            now=self._clock(),
            # Without the wireless config every VLAN would look unused.
            network_state=self._network_state(update) if read_state is not None else None,
        )
        if not batch:
            self._commit_state(mac_filter, schedule)
            return ReconciliationResult(applied=True, changed=False, error=limit_error)

        result = self._runner.run(["uci", "-q", "batch"], input_text="\n".join(batch) + "\n")
        if result.returncode != 0:
            return ReconciliationResult(
                applied=False,
                changed=False,
                error=_join_errors((result.stderr or result.stdout or "uci batch failed").strip(), limit_error),
                command_count=len(batch),
            )
        # UCI now holds the new filter; a failed reload does not undo that.
        self._commit_state(mac_filter, schedule)

        if "commit network" in batch:
            # New SSID VLAN bridges exist only after netifd reads the config.
            network_result = self._runner.run(["ubus", "call", "network", "reload"])
            if network_result.returncode != 0:
                log.warning(
                    "network reload failed: %s",
                    (network_result.stderr or network_result.stdout or "ubus call network reload failed").strip(),
                )
        reload_result = self._runner.run(["wifi", "reload"])
        if reload_result.returncode != 0:
            return ReconciliationResult(
                applied=False,
                changed=True,
                error=_join_errors(
                    (reload_result.stderr or reload_result.stdout or "wifi reload failed").strip(), limit_error
                ),
                command_count=len(batch),
            )

        return ReconciliationResult(
            applied=True,
            changed=True,
            error=limit_error,
            command_count=len(batch),
        )

    def _refuse(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
        errors: Sequence[str],
    ) -> ReconciliationResult:
        """Refuse the SET, but first remove open SSIDs it refuses for security.

        Before securityMode was checked, an SSID the agent cannot secure
        (WPA-Enterprise, PPSK, OWE, WPA-Personal without a key) was written as
        an open network. A refused SET writes nothing, so such a section would
        stay open until the SSID is changed in the controller. The section is
        deleted, not just disabled: the WLAN schedule tick would otherwise
        turn a disabled section back on. The next accepted SET rebuilds it.
        """
        error = "; ".join(errors)
        refused = {
            _wlan_section(wlan)
            for wlan in _active_wlans(update, capabilities)
            if _security_mode_errors(wlan, capabilities)
        }
        if not refused:
            return ReconciliationResult(applied=False, changed=False, error=error)
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            log.warning("uci show wireless failed; cannot check refused SSIDs for open sections")
            return ReconciliationResult(applied=False, changed=False, error=error)
        wireless_state = parse_uci_show(result.stdout)
        stale = sorted(section for section in refused if _open_agent_ssid(wireless_state.get(section, {})))
        if not stale:
            return ReconciliationResult(applied=False, changed=False, error=error)
        lines = [f"delete wireless.{section}" for section in stale]
        lines.append("commit wireless")
        batch = self._runner.run(["uci", "-q", "batch"], input_text="\n".join(lines) + "\n")
        if batch.returncode != 0:
            detail = (batch.stderr or batch.stdout or "uci batch failed").strip()
            log.warning("Could not remove open SSID sections %s: %s", ", ".join(stale), detail)
            return ReconciliationResult(applied=False, changed=False, error=error, command_count=len(lines))
        log.warning("Removed open SSID sections %s: their SSIDs are refused for security", ", ".join(stale))
        reload_result = self._runner.run(["wifi", "reload"])
        if reload_result.returncode != 0:
            detail = (reload_result.stderr or reload_result.stdout or "wifi reload failed").strip()
            log.warning("wifi reload after removing open SSIDs failed: %s", detail)
        return ReconciliationResult(
            applied=False,
            changed=True,
            error=f"{error}; removed the open SSID left by an earlier apply",
            command_count=len(lines),
        )

    def tick(self) -> ReconciliationResult | None:
        """Turn scheduled SSIDs off or back on; None when nothing changed.

        Called about once a minute. Reads UCI only while a schedule is linked
        (and once after start, to undo a stale schedule).
        """
        if self._ticked and not (self._schedule.enabled and self._schedule.assoc):
            return None
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            return None
        self._ticked = True
        wireless_state = parse_uci_show(result.stdout)
        now = self._clock()
        lines: list[str] = []
        for section, ssid_id, band in _managed_ssid_sections(wireless_state):
            off = self._schedule.ssid_off(ssid_id, band, now)
            section_lines = _schedule_lines(section, wireless_state[section], off)
            if section_lines:
                log.info("WLAN schedule: SSID section %s %s", section, "off" if off else "back on")
            lines.extend(section_lines)
        if not lines:
            return None
        lines.append("commit wireless")
        batch = self._runner.run(["uci", "-q", "batch"], input_text="\n".join(lines) + "\n")
        if batch.returncode != 0:
            error = (batch.stderr or batch.stdout or "uci batch failed").strip()
            log.warning("WLAN schedule not applied: %s", error)
            return ReconciliationResult(applied=False, changed=False, error=error, command_count=len(lines))
        reload_result = self._runner.run(["wifi", "reload"])
        if reload_result.returncode != 0:
            error = (reload_result.stderr or reload_result.stdout or "wifi reload failed").strip()
            log.warning("WLAN schedule: %s", error)
            return ReconciliationResult(applied=False, changed=True, error=error, command_count=len(lines))
        return ReconciliationResult(applied=True, changed=True, command_count=len(lines))

    def _commit_state(self, mac_filter: MacFilterState, schedule: ScheduleState) -> None:
        if mac_filter == self._mac_filter and schedule == self._schedule:
            return
        self._mac_filter = mac_filter
        self._schedule = schedule
        if self._state_file is None:
            return
        data = {"macFilter": mac_filter.to_dict(), "schedule": schedule.to_dict()}
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp_path.write_text(json.dumps(data, sort_keys=True) + "\n")
            os.replace(tmp_path, self._state_file)
        except OSError as exc:
            log.warning("Could not save wireless state to %s: %s", self._state_file, exc)

    def _network_state(self, update: ApplyDeviceConfigurationCommand) -> WirelessState:
        """``network`` sections, read when SSIDs change (to drop unused VLANs)."""
        if not (update.wlans or update.wlans_off or update.wlan_lists_complete):
            return {}
        result = self._runner.run(["uci", "-q", "show", "network"])
        if result.returncode != 0:
            return {}
        return parse_uci_show(result.stdout, "network")

    def _wireless_state(self, update: ApplyDeviceConfigurationCommand) -> WirelessState | None:
        """Read ``wireless`` sections when radios or SSIDs are involved."""
        if not (update.radios or update.radio_advanced or update.wlans or update.wlans_off or update.wlan_bands or update.mac_filter or update.schedule):
            return {}
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            if update.mac_filter is not None:
                log.warning("uci show wireless failed; SSIDs this SET does not rebuild keep their old MAC filter")
            if update.wlan_bands:
                log.warning("uci show wireless failed; 802.11 Rate Control the agent set before is not removed")
            return None
        return parse_uci_show(result.stdout)

    def _current_htmodes(
        self,
        update: ApplyDeviceConfigurationCommand,
        radios: Mapping[RadioBand, str],
    ) -> dict[str, str]:
        """Read the current UCI htmode of radios whose channel width will change."""
        htmodes: dict[str, str] = {}
        for radio in update.radios:
            if radio.channel_width is None and radio.wireless_mode is None:
                continue
            section = _radio_section(radio.band, radio.radio_id, radios)
            result = self._runner.run(["uci", "-q", "get", f"wireless.{section}.htmode"])
            if result.returncode == 0 and result.stdout.strip():
                htmodes[section] = result.stdout.strip()
        return htmodes


def validate_update(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    *,
    management_vlan_interface: str | None = None,
    management_vlan_device: str | None = None,
) -> tuple[str, ...]:
    errors: list[str] = []
    if (update.radios or update.wlans) and not capabilities.supports_wlan_config:
        errors.append("platform does not support WLAN configuration")
    for radio in update.radios:
        if radio.band not in capabilities.radio_bands:
            errors.append(f"radio band {radio.band.value} is not supported")
    for wlan in _active_wlans(update, capabilities):
        if wlan.band not in capabilities.radio_bands:
            errors.append(f"SSID band {wlan.band.value} is not supported")
        if wlan.vlan.vlan_id is not None and not capabilities.supports_ssid_vlan:
            errors.append("SSID VLAN requested but platform capability is disabled")
        # Dynamic VLAN, Option 82 and RADIUS are refused whatever their
        # OMADA_CAP_* switch says: nothing writes them yet, and accepting
        # them would tell the controller a setting works that is not applied.
        # The change that adds one of them removes its refusal here.
        if wlan.vlan.dynamic_vlan_mode is not None and wlan.vlan.dynamic_vlan_mode != 0:
            errors.append("dynamic VLAN is not implemented")
        if wlan.vlan.dhcp_option82 is not None and wlan.vlan.dhcp_option82.enabled:
            errors.append("DHCP Option 82 is not implemented")
        if wlan.portal.enabled and not capabilities.supports_portal:
            errors.append("portal WLAN requested but platform capability is disabled")
        errors.extend(_security_mode_errors(wlan, capabilities))
        if _wlan_psk_key(wlan) is not None:
            errors.extend(_psk_errors(wlan, capabilities))
        if wlan.load_balance and not capabilities.supports_80211k:
            errors.append("Load Balance requested but the 802.11k capability is disabled")
        errors.extend(_rate_control_errors(wlan))
        if (
            wlan.security.radius_auth is not None
            or wlan.security.radius_accounting is not None
            or wlan.security.radius_mac_auth is not None
        ):
            errors.append("RADIUS for an SSID is not implemented")
    if update.radio_advanced and not capabilities.supports_wlan_config:
        errors.append("platform does not support WLAN configuration")
    for advanced in update.radio_advanced:
        if advanced.band not in capabilities.radio_bands:
            errors.append(f"radio band {advanced.band.value} is not supported")
        limit = advanced.max_clients
        if limit is not None and limit.enabled and (limit.value is None or limit.value < 1):
            errors.append(f"Maximum Associated Clients for {advanced.band.value} needs a value of 1 or more")
        rssi = advanced.rssi_threshold
        if rssi is not None and rssi.enabled and rssi.value not in RSSI_THRESHOLD_RANGE:
            errors.append(f"RSSI Threshold for {advanced.band.value} must be -100 to -1 dBm")
    if (
        update.management_vlan is not None
        and update.management_vlan.enabled
        and not capabilities.supports_management_vlan
    ):
        errors.append("management VLAN requested but platform capability is disabled")
    if (
        update.management_vlan is not None
        and update.management_vlan.enabled
        and capabilities.supports_management_vlan
    ):
        if update.management_vlan.vlan_id is None:
            errors.append("enabled management VLAN is missing managementVlanId")
        interface = config.MANAGEMENT_VLAN_INTERFACE if management_vlan_interface is None else management_vlan_interface
        device = config.MANAGEMENT_VLAN_DEVICE if management_vlan_device is None else management_vlan_device
        if not interface or not device:
            errors.append(
                "OMADA_MANAGEMENT_VLAN_INTERFACE and OMADA_MANAGEMENT_VLAN_DEVICE are required"
            )
    return tuple(dict.fromkeys(errors))


def build_uci_batch(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    *,
    management_vlan_interface: str | None = None,
    management_vlan_device: str | None = None,
    current_htmodes: Mapping[str, str] | None = None,
    wireless_state: WirelessState | None = None,
    portal_network: str = "",
    mac_filter: MacFilterState | None = None,
    mac_filter_changed: bool = False,
    schedule: ScheduleState | None = None,
    schedule_changed: bool = False,
    now: datetime | None = None,
    network_state: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[str, ...]:
    lines: list[str] = []
    mac_filter = mac_filter or MacFilterState()
    schedule = schedule or ScheduleState()
    now = now or datetime.now()
    current_htmodes = current_htmodes or {}
    wireless_state = wireless_state or {}
    radios = radio_sections_by_band(wireless_state)
    network_lines: list[str] = []
    untouched = _untouched_ssid_sections(update, wireless_state)
    existing_slots = _existing_slots(untouched, wireless_state)
    active_wlans = _active_wlans(update, capabilities, existing_slots)
    omitted_wlans = tuple(wlan for wlan in update.wlans if not any(wlan is kept for kept in active_wlans))
    # An incremental SSID edit that no longer fits keeps the SSID as it was
    # rather than deleting a working SSID the controller still lists.
    # reconcile() refuses such a SET before it gets here, so this guard only
    # protects callers that build a batch directly.
    stale_wlans = tuple(
        wlan for wlan in omitted_wlans if not update.wlan_lists_complete and _wlan_section(wlan) in wireless_state
    )
    if untouched and len(active_wlans) < len(_active_wlans(update, capabilities)):
        for band in dict.fromkeys(wlan.band for wlan in omitted_wlans):
            log.warning(
                "SSID limit is %s per radio and other agent SSIDs already take %s slots on %s; "
                "left out %s%s",
                capabilities.max_ssids,
                existing_slots.get(band, 0),
                band.value,
                ", ".join(_wlan_section(wlan) for wlan in omitted_wlans if wlan.band == band),
                " (kept as they were)" if any(wlan.band == band for wlan in stale_wlans) else "",
            )
    vlan_ids = sorted(
        {
            wlan.vlan.vlan_id
            for wlan in active_wlans
            if wlan.vlan.vlan_id is not None and capabilities.supports_ssid_vlan
        }
    )
    rebuilt = {_wlan_section(wlan) for wlan in active_wlans}
    stale = {_wlan_section(wlan): wlan.band for wlan in stale_wlans}
    omitted = {_wlan_section(wlan) for wlan in omitted_wlans} - set(stale)
    removed = _removed_ssid_sections(update, rebuilt | omitted | set(stale), wireless_state)
    for vlan_id in vlan_ids:
        network_lines.extend(_ssid_vlan_lines(vlan_id))
    if network_state:
        # VLAN bridges no SSID uses after this SET go, also after a delete.
        in_use = set(vlan_ids) | _ssid_vlans_in_use(wireless_state, rebuilt | omitted | set(removed))
        network_lines.extend(_stale_ssid_vlan_lines(network_state, in_use))
    if update.management_vlan is not None:
        network_lines.extend(
            _management_vlan_lines(
                update,
                interface=(config.MANAGEMENT_VLAN_INTERFACE if management_vlan_interface is None else management_vlan_interface),
                device=(config.MANAGEMENT_VLAN_DEVICE if management_vlan_device is None else management_vlan_device),
            )
        )
    if network_lines:
        lines.extend(network_lines)
        lines.append("commit network")
    for radio in update.radios:
        section = _radio_section(radio.band, radio.radio_id, radios)
        lines.extend(
            _radio_lines(
                radio,
                section,
                current_htmodes.get(section),
                advertised_channels=usable_channels(capabilities, radio.band),
                hardware=capabilities.hardware_for(radio.band),
            )
        )
    radio_uapsd = _radio_uapsd(wireless_state)
    radio_dtim = _radio_dtim(wireless_state)
    for advanced in update.radio_advanced:
        section = _radio_section(advanced.band, advanced.radio_id, radios)
        if advanced.uapsd is not None:
            radio_uapsd[section] = advanced.uapsd
        if valid_dtim(advanced.dtim_period):
            radio_dtim[section] = str(advanced.dtim_period)
        lines.extend(_radio_advanced_lines(advanced, section, wireless_state, skip=rebuilt))
    for section in _default_sections(active_wlans, radios):
        mode = wireless_state.get(section, {}).get("mode", "ap")
        if mode != "ap":
            # A client or mesh interface in this section is the AP's own
            # uplink (a repeater or mesh node). Turning it off would cut the
            # AP off its network, so only the stock AP SSID is disabled.
            log.info("Keeping wireless.%s enabled: mode %s is not an access point SSID", section, mode)
            continue
        lines.append(_set("wireless", section, "disabled", "1"))
    for wlan in omitted_wlans:
        if _wlan_section(wlan) not in stale:
            lines.append(f"delete wireless.{_wlan_section(wlan)}")
    for section in removed:
        lines.append(f"delete wireless.{section}")
    kept = {name: band for name, band in {**untouched, **stale}.items() if name not in removed}
    for band in update.wlan_bands:
        lines.extend(_rate_control_lines(band, active_wlans, wireless_state, radios, kept))
    if mac_filter_changed:
        # SSIDs this SET does not rebuild still follow the new MAC filter.
        for section, ssid_id, band in _managed_ssid_sections(wireless_state):
            if section in rebuilt or section in omitted or section in removed:
                continue
            policy = mac_filter.policy(ssid_id, band)
            lines.extend(_mac_filter_lines(section, policy, reset=True))
    if schedule_changed:
        # SSIDs this SET does not rebuild still follow the new schedule.
        for section, ssid_id, band in _managed_ssid_sections(wireless_state):
            if section in rebuilt or section in omitted or section in removed:
                continue
            off = schedule.ssid_off(ssid_id, band, now)
            lines.extend(_schedule_lines(section, wireless_state[section], off))
    for wlan in active_wlans:
        lines.extend(_wlan_lines(wlan, capabilities, portal_network, radios))
        band_index = MAC_FILTER_BANDS.get(wlan.band)
        if band_index is not None:
            policy = mac_filter.policy(wlan.ssid_id, band_index)
            lines.extend(_mac_filter_lines(_wlan_section(wlan), policy, reset=False))
            if schedule.ssid_off(wlan.ssid_id, band_index, now):
                lines.extend(_schedule_lines(_wlan_section(wlan), {}, True))
        uapsd = radio_uapsd.get(_radio_section(wlan.band, wlan.radio_id, radios))
        if uapsd is not None:
            lines.append(_set("wireless", _wlan_section(wlan), "uapsd", "1" if uapsd else "0"))
        dtim = radio_dtim.get(_radio_section(wlan.band, wlan.radio_id, radios))
        if dtim is not None:
            lines.append(_set("wireless", _wlan_section(wlan), "dtim_period", dtim))
    if lines:
        lines.append("commit wireless")
    return tuple(lines)


def _removed_ssid_sections(
    update: ApplyDeviceConfigurationCommand,
    keep: set[str],
    wireless_state: WirelessState,
) -> tuple[str, ...]:
    """Agent-created SSIDs this SET removes.

    A full sync lists every SSID, so any agent SSID it leaves out on a listed
    band goes. An incremental SET carries only the SSIDs that changed
    (Observed: lab, Controller 6.3.0.112, adding one WLAN sent only that WLAN),
    so there only SSIDs sent with operation 2 go.
    """
    if update.wlan_lists_complete:
        prefixes = tuple(f"openomada_{band.value}_" for band in update.wlan_bands)
        candidates = [name for name in wireless_state if prefixes and name.startswith(prefixes)]
    else:
        candidates = list(dict.fromkeys(_wlan_section(wlan) for wlan in update.wlans_off))
    return tuple(
        name
        for name in candidates
        if name not in keep
        and wireless_state.get(name, {}).get(".type") == "wifi-iface"
        and wireless_state.get(name, {}).get("openomada_managed") == "1"
    )


def _load_wireless_state(state_file: Path | None) -> tuple[MacFilterState, ScheduleState]:
    if state_file is None or not state_file.exists():
        return MacFilterState(), ScheduleState()
    try:
        data = json.loads(state_file.read_text())
    except (OSError, ValueError) as exc:
        log.warning("Ignoring unreadable wireless state %s: %s", state_file, exc)
        return MacFilterState(), ScheduleState()
    mac_filter, schedule = MacFilterState(), ScheduleState()
    try:
        mac_filter = MacFilterState.from_dict(data["macFilter"])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        log.warning("Ignoring unreadable MAC filter state in %s: %s", state_file, exc)
    try:
        if "schedule" in data:
            schedule = ScheduleState.from_dict(data["schedule"])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        log.warning("Ignoring unreadable WLAN schedule state in %s: %s", state_file, exc)
    return mac_filter, schedule


def _managed_ssid_sections(wireless_state: WirelessState) -> tuple[tuple[str, int | None, int], ...]:
    """(section, controller SSID id, macFilterAssoc band) for agent SSIDs."""
    sections = []
    for name, options in wireless_state.items():
        if options.get(".type") != "wifi-iface" or options.get("openomada_managed") != "1":
            continue
        for band, index in MAC_FILTER_BANDS.items():
            if name.startswith(f"openomada_{band.value}_"):
                raw_id = options.get("openomada_ssid_id", "")
                ssid_id = int(raw_id) if raw_id.lstrip("-").isdigit() else None
                sections.append((name, ssid_id, index))
    return tuple(sections)


def _capacity_warning(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
) -> str:
    active = active_wlans(update, capabilities)
    if len(active) == len(update.wlans):
        return ""
    slots = _ssid_slots(update.wlans, capabilities)
    twins = f" ({slots} with OWE twins)" if slots != len(update.wlans) else ""
    return (
        f"controller requested {len(update.wlans)} SSIDs{twins} but platform max is "
        f"{capabilities.max_ssids} per radio; applied {len(active)}"
    )


def active_wlans(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    existing: Mapping[RadioBand, int] | None = None,
) -> tuple[WirelessNetwork, ...]:
    """The SSIDs that fit in ``max_ssids`` on their radio, in the controller's order.

    The limit is per radio: the agent reports it per radio (``supportSsidNum``)
    and ``iw`` limits AP interfaces per radio. An OWE transition SSID takes
    two slots: it runs an open SSID and a hidden OWE one (the controller's own
    help says it counts as two SSID entries). On each radio, the first SSID
    that does not fit and all after it are left out. ``existing`` counts the
    slots already taken by agent SSIDs this SET does not carry (an incremental
    SET lists only the SSIDs that changed).
    """
    limit = max(0, capabilities.max_ssids)
    active: list[WirelessNetwork] = []
    used: dict[RadioBand, int] = dict(existing or {})
    full: set[RadioBand] = set()
    for wlan in update.wlans:
        if wlan.band in full:
            continue
        slots = used.get(wlan.band, 0) + _ssid_slots((wlan,), capabilities)
        if slots > limit:
            full.add(wlan.band)
            continue
        used[wlan.band] = slots
        active.append(wlan)
    return tuple(active)


_active_wlans = active_wlans


def _agent_ssid_sections(wireless_state: WirelessState) -> dict[str, RadioBand]:
    """Every agent SSID section on the AP, with its band."""
    bands = {f"openomada_{band.value}_": band for band in RadioBand}
    result: dict[str, RadioBand] = {}
    for name, options in wireless_state.items():
        if options.get(".type") != "wifi-iface" or options.get("openomada_managed") != "1":
            continue
        # Longest prefix first, so 5g2 is not read as 5g.
        for prefix in sorted(bands, key=len, reverse=True):
            if name.startswith(prefix):
                result[name] = bands[prefix]
                break
    return result


def _untouched_ssid_sections(
    update: ApplyDeviceConfigurationCommand,
    wireless_state: WirelessState,
) -> dict[str, RadioBand]:
    """Agent SSID sections an incremental SET does not carry, with their band.

    Empty on a full sync: its lists are complete, so every agent SSID it does
    not carry is removed.
    """
    if update.wlan_lists_complete:
        return {}
    carried = {_wlan_section(wlan) for wlan in (*update.wlans, *update.wlans_off)}
    return {name: band for name, band in _agent_ssid_sections(wireless_state).items() if name not in carried}


def _ssid_limit_errors(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    wireless_state: WirelessState,
) -> tuple[str, ...]:
    """Why SSIDs in this SET do not fit the per-radio SSID limit, if any.

    Observed (lab, 6.3.0.112): the controller lets you add an SSID beyond the
    AP's ``supportSsidNum``. Leaving it out and answering success would show
    the controller an SSID that is not on the AP, so the caller fails the SET:
    an incremental SET writes nothing, and a full sync applies what fits. The
    count includes the agent SSIDs the SET does not carry and the second slot
    of an OWE transition SSID. Like ``active_wlans``, once an SSID does not
    fit on a radio, every later SSID on that radio is left out too.
    """
    limit = max(0, capabilities.max_ssids)
    used = _existing_slots(_untouched_ssid_sections(update, wireless_state), wireless_state)
    full: set[RadioBand] = set()
    errors: list[str] = []
    for wlan in update.wlans:
        needed = _ssid_slots((wlan,), capabilities)
        taken = used.get(wlan.band, 0)
        if wlan.band not in full and taken + needed <= limit:
            used[wlan.band] = taken + needed
            continue
        if wlan.band in full:
            errors.append(
                f"SSID {wlan.name!r} is left out: an earlier SSID on {wlan.band.value} did not fit"
            )
            continue
        full.add(wlan.band)
        errors.append(
            f"SSID {wlan.name!r} does not fit: {wlan.band.value} allows {limit} SSIDs per radio, "
            f"{taken} slots are used and it needs {needed}"
            + (" (an OWE SSID takes two slots)" if needed == 2 else "")
        )
    return tuple(errors)


def _join_errors(*errors: str) -> str:
    return "; ".join(error for error in errors if error)


def _existing_slots(sections: Mapping[str, RadioBand], wireless_state: WirelessState) -> dict[RadioBand, int]:
    """SSID slots the untouched sections take per band (an OWE transition SSID takes two)."""
    used: dict[RadioBand, int] = {}
    for name, band in sections.items():
        twin = wireless_state.get(name, {}).get("owe_transition") == "1"
        used[band] = used.get(band, 0) + (2 if twin else 1)
    return used


def _ssid_slots(wlans: Sequence[WirelessNetwork], capabilities: PlatformCapabilities) -> int:
    return sum(2 if _owe_transition(wlan, capabilities) else 1 for wlan in wlans)


def _default_sections(
    wlans: tuple[WirelessNetwork, ...],
    radios: Mapping[RadioBand, str],
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            f"default_{_radio_section(wlan.band, wlan.radio_id, radios)}"
            for wlan in wlans
        )
    )


def _wlan_lines(
    wlan: WirelessNetwork,
    capabilities: PlatformCapabilities,
    portal_network: str = "",
    radios: Mapping[RadioBand, str] | None = None,
) -> tuple[str, ...]:
    section = _wlan_section(wlan)
    device = _radio_section(wlan.band, wlan.radio_id, radios or {})
    network = "lan"
    if wlan.vlan.vlan_id is not None and capabilities.supports_ssid_vlan:
        network = f"openomada_vlan{wlan.vlan.vlan_id}"
    elif wlan.portal.enabled and portal_network:
        # A routed guest network keeps openNDS off the AP's uplink bridge.
        network = portal_network

    lines = [
        f"delete wireless.{section}",
        f"set wireless.{section}=wifi-iface",
        _set("wireless", section, "openomada_managed", "1"),
        *(
            # Echoed back as ssidStats_*.id in the inform (telemetry.SSID_ID_OPTION).
            (_set("wireless", section, "openomada_ssid_id", str(wlan.ssid_id)),)
            if wlan.ssid_id is not None
            else ()
        ),
        _set("wireless", section, "device", device),
        _set("wireless", section, "mode", "ap"),
        _set("wireless", section, "network", network),
        _set("wireless", section, "ssid", wlan.name),
        _set("wireless", section, "hidden", "0" if wlan.broadcast is not False else "1"),
        _set("wireless", section, RATE_CONTROL_SSID_OPTION, ",".join(str(code) for code in _rate_codes(wlan))),
    ]
    if wlan.client_isolation is not None:
        lines.append(_set("wireless", section, "isolate", "1" if wlan.client_isolation else "0"))

    psk_key = _wlan_psk_key(wlan)
    if psk_key is not None:
        lines.append(_set("wireless", section, "encryption", _psk_encryption(wlan.security)))
        lines.append(_set("wireless", section, "key", psk_key.reveal()))
        lines.extend(_pmf_lines(section, wlan.security))
        lines.extend(_fast_transition_lines(section, wlan.security))
    elif _owe_requested(wlan) and capabilities.supports_owe:
        # OpenWrt forces PMF (ieee80211w 2) for owe. With owe_transition it
        # also runs an open SSID with this name and a hidden OWE SSID named
        # "<name>OWE" that OWE clients move to (Observed: OpenWrt 25.12 ap.uc).
        lines.append(_set("wireless", section, "encryption", "owe"))
        if _owe_transition(wlan, capabilities):
            lines.append(_set("wireless", section, "owe_transition", "1"))
    else:
        lines.append(_set("wireless", section, "encryption", "none"))
    if wlan.load_balance:
        # 802.11k neighbour and beacon reports, plus 802.11v BSS transition
        # management when hostapd has it (wpad-basic refuses bss_transition and
        # the radio stays down). They let a steering daemon (usteer) move
        # clients; hostapd alone only advertises them.
        lines.append(_set("wireless", section, "ieee80211k", "1"))
        if capabilities.supports_80211v:
            lines.append(_set("wireless", section, "bss_transition", "1"))
    return tuple(lines)


def _open_agent_ssid(options: Mapping[str, str]) -> bool:
    """An agent-created SSID section with no encryption, on or off.

    A disabled one counts too: the WLAN schedule may turn it back on.
    """
    return (
        options.get(".type") == "wifi-iface"
        and options.get("openomada_managed") == "1"
        and options.get("encryption", "none") == "none"
    )


_SSID_VLAN_SECTION = re.compile(r"^openomada_vlan(\d+)(_dev)?$")


def _ssid_vlan_lines(vlan_id: int) -> tuple[str, ...]:
    """A bridge for SSID VLAN ``vlan_id`` with the tagged LAN as its port.

    Wi-Fi joins only a bridge, so the SSID cannot sit on ``br-lan.<id>``
    itself. The bridge holds ``br-lan.<id>``, which netifd creates as an
    802.1Q device on top of br-lan: frames from the SSID leave through the
    LAN ports tagged with ``vlan_id``. br-lan is not changed, so this cannot
    cut the AP off its network.
    """
    interface = f"openomada_vlan{vlan_id}"
    device = f"{interface}_dev"
    bridge = f"br-ovlan{vlan_id}"
    return (
        f"delete network.{device}",
        f"set network.{device}=device",
        _set("network", device, "name", bridge),
        _set("network", device, "type", "bridge"),
        _set("network", device, "bridge_empty", "1"),
        f"add_list network.{device}.ports='{LAN_BRIDGE}.{vlan_id}'",
        f"delete network.{interface}",
        f"set network.{interface}=interface",
        _set("network", interface, "proto", "none"),
        _set("network", interface, "device", bridge),
    )


def _ssid_vlans_in_use(wireless_state: WirelessState, replaced: set[str]) -> set[int]:
    """SSID VLANs used by SSIDs this SET leaves as they are."""
    in_use = set()
    for name, options in wireless_state.items():
        if name in replaced or options.get(".type") != "wifi-iface":
            continue
        match = _SSID_VLAN_SECTION.match(options.get("network", ""))
        if match and not match.group(2):
            in_use.add(int(match.group(1)))
    return in_use


def _stale_ssid_vlan_lines(network_state: Mapping[str, Mapping[str, Any]], keep: set[int]) -> list[str]:
    """Remove the agent's SSID VLAN bridges no SSID uses any more."""
    lines = []
    for section in sorted(network_state):
        match = _SSID_VLAN_SECTION.match(section)
        if match and int(match.group(1)) not in keep:
            lines.append(f"delete network.{section}")
    return lines


def _management_vlan_lines(
    update: ApplyDeviceConfigurationCommand,
    *,
    interface: str,
    device: str,
) -> tuple[str, ...]:
    management_vlan = update.management_vlan
    if management_vlan is None:
        return ()
    if not interface or not device:
        return ()
    if not management_vlan.enabled:
        return (
            _set(
                "network",
                interface,
                "device",
                device,
            ),
        )
    if management_vlan.vlan_id is None:
        return ()
    return (
        _set(
            "network",
            interface,
            "device",
            f"{device}.{management_vlan.vlan_id}",
        ),
    )


def _missing_radio_errors(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    radios: Mapping[RadioBand, str],
) -> list[str]:
    """Bands the SET configures that no radio has, when radios carry a band."""
    if not radios:
        return []
    bands = [radio.band for radio in update.radios]
    bands += [advanced.band for advanced in update.radio_advanced]
    bands += [wlan.band for wlan in _active_wlans(update, capabilities)]
    return [f"no wifi-device with the {band.value} band in UCI" for band in dict.fromkeys(bands) if band not in radios]


def _wlan_section(wlan: WirelessNetwork) -> str:
    suffix = wlan.index if wlan.index is not None else wlan.ssid_id
    if suffix is None:
        suffix = _slug(wlan.name) or "ssid"
    return _slug(f"openomada_{wlan.band.value}_{suffix}")[:48]


