"""OpenWrt platform adapter for AP WLAN configuration.

This module is deliberately below the Omada domain layer.  ECSP parsers produce
domain objects; this adapter turns supported domain objects into UCI changes.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from .guest_network import guest_ifname
from .... import config
from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.networking.domain import InvalidVlanId, expand_vlan_pool
from ....contexts.wireless.domain import MacFilterState, RadioBand, WirelessNetwork
from ....contexts.wireless.ppsk import PpskProfile
from ....contexts.wireless.schedule import ScheduleState
from .command_runner import CommandResult, CommandRunner, ReconciliationResult, SubprocessRunner
from .uci_batch import (
    committed_configs, maybe_committed_configs, run_uci_batch, run_uci_batch_if_changed, with_mark,
)
from .owed_reload import OwedReloadNote
from .ppsk_profiles import NO_KEY_ACTIVE, PpskProfileStore, active_label, disconnect_clients, section_ifnames
from .management_vlan import management_vlan_id, untagged_network
from .vlan_bridge import (
    LAN_BRIDGE,
    VLAN_BRIDGE_PREFIX,
    ssid_vlans_in_use,
    release_vlan_bridges,
    stale_vlan_bridge_lines,
    vlan_bridge_lines,
)
from .uci_syntax import WirelessState, _normal_mac, _set, _slug, parse_uci_show, uci_quote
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
    SECURITY_PPSK_WITHOUT_RADIUS,
    SECURITY_WPA_ENTERPRISE,
    PPSK_ACTIVE_OPTION,
    PPSK_IFACE_OPTION,
    PPSK_PROFILE_OPTION,
    _ppsk_lines,
    ANY_STATION_MAC,
    ppsk_key_errors,
    ppsk_station_lines,
    stale_ppsk_station_lines,
    _enterprise_lines,
    coa_lines,
    COA_CLIENT_OPTION,
    COA_LOCAL_CLIENT,
    COA_LOCAL_PORT,
    coa_wanted,
    mac_auth_errors,
    mac_auth_lines,
    mac_login_differs,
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
from .local_radius import (
    LOOPBACK_HOST,
    LOOPBACK_SECRET,
    POOL_OPTION,
    SERVER_VLAN_OPTION,
    local_radius_ports,
    pool_option,
)
from .uci_mac_filter import MAC_FILTER_BANDS, _mac_filter_errors, _mac_filter_lines
from .dhcp_option82 import option82_errors, option82_lines
from .uci_multicast import multicast_exception_lines, multicast_lines
from .wifi_sharing import NO_SHARE_OPTION
from .ssid_condition import COND_OFF_OPTION, condition_pause_lines, ssid_condition_errors, ssid_condition_lines
from .uci_schedule import SCHEDULE_OFF_OPTION, _schedule_errors, _schedule_lines


log = logging.getLogger("open_omada.openwrt.uci")

# Omada RSSI Threshold range (dBm) accepted for hostapd rssi_reject_assoc_rssi.
RSSI_THRESHOLD_RANGE = range(-100, 0)
# Wait after the reload before PPSK clients whose key expired are disconnected.
PPSK_DISCONNECT_DELAY_SECONDS = 5.0
PPSK_DISCONNECT_TRIES = 5


class OpenWrtUciAdapter:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        portal_network: str = "",
        state_file: Path | None = None,
        clock: Callable[[], datetime] = datetime.now,
        device_mac: str | None = None,
        device_name: str | None = None,
        ppsk_profiles: PpskProfileStore | None = None,
        sleep: Callable[[float], None] = time.sleep,
        controller_host: Callable[[], str | None] | None = None,
        skip_unchanged_reload: bool = False,
        reload_note: Path | None = None,
    ) -> None:
        self._sleep = sleep
        # Commit and reload only when a SET really changes the config.
        self._skip_unchanged_reload = skip_unchanged_reload
        # A reload that failed is run again on the next tick or SET, even one
        # that changes nothing: the committed config is not live yet.
        # The note keeps that over an agent restart.
        self._note = OwedReloadNote(reload_note)
        owed = self._note.load()
        self._reload_owed = bool(owed.get("wifi"))
        self._network_reload_owed = bool(owed.get("network"))
        # PPSK sections whose clients are disconnected after the next reload.
        # Section -> (number of the expiry, failed tries, SSID and profile).
        # One thread does it.
        kick = owed.get("kick")
        self._kick: dict[str, tuple[int, int, str]] = {
            str(section): (0, 0, str(identity)) for section, identity in (kick if isinstance(kick, dict) else {}).items()
        }
        self._kick_number = 0
        self._kick_running = False
        # Whether the current SET reached UCI, and whether that is unknown.
        self._written = False
        self._unknown = False
        # RADIUS Proxy: the controller's address, where the AP sends RADIUS.
        self._controller_host_source = controller_host
        self._runner = runner or SubprocessRunner()
        # PPSK v3 profiles: fill each SSID's keys and follow key expiry.
        self._ppsk = ppsk_profiles
        self._ppsk_before: dict[int, PpskProfile] = {}  # before the current SET
        # For the WPA-Enterprise NAS-Identifier ("MAC address" or "device name").
        self._device_mac = config.MAC if device_mac is None else device_mac
        self._device_name = config.DEVICE_NAME if device_name is None else device_name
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
        # SETs and the schedule tick run on the session thread, the
        # Conditional SSID Broadcast check on its own: one UCI writer at a time.
        self._lock = threading.RLock()

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        with self._lock:
            self._settle_interrupted_profiles()
            if self._ppsk is not None and not (
                self._ppsk.accepts(update.ppsk_profiles)
                and (
                    self._ppsk.interrupted is None
                    or all(wlan.security.ppsk_profile_id is None for wlan in update.wlans)
                )
            ):
                # Taking new profiles would lose the ones that may be in use.
                # An SSID with a profile would get keys that may be old.
                return ReconciliationResult(
                    applied=False,
                    changed=False,
                    error="an earlier PPSK change is not finished; send this one again later",
                )
            profiles = self._ppsk.profiles if self._ppsk is not None else {}
            self._ppsk_before = profiles
            accepted = False
            try:
                result = self._reconcile(update, capabilities)
                accepted = result.applied or self._written
            finally:
                if self._ppsk is not None:
                    if accepted:
                        self._ppsk.publish()
                    elif self._unknown:
                        self._ppsk.hold(profiles)
                    else:
                        # The expiry check must not write keys from a refused SET.
                        self._ppsk.restore(profiles)
            return result

    def _reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        self._written = self._unknown = False
        if self._ppsk is not None:
            update = self._ppsk.resolve(update, publish=False)
        # An incremental SET that does not fit is refused with nothing applied,
        # so "applied N" would be wrong there.
        capacity_warning = _capacity_warning(update, capabilities) if update.wlan_lists_complete else ""
        if capacity_warning:
            log.warning(capacity_warning)
        errors = validate_update(
            self._ppsk.with_all_keys(update) if self._ppsk is not None else update,
            capabilities,
            self._controller_host(),
        )
        profile_errors, installed = self._installed_profile_errors(update, capabilities)
        errors = (*errors, *profile_errors)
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
            current_htmodes=self._current_htmodes(update, radios),
            wireless_state=wireless_state,
            portal_network=self._portal_network,
            mac_filter=mac_filter,
            mac_filter_changed=update.mac_filter is not None,
            schedule=schedule,
            schedule_changed=update.schedule is not None,
            now=self._clock(),
            network_state=self._network_state(update),
            # Without the wireless config every VLAN would look unused.
            clean_vlans=read_state is not None,
            device_mac=self._device_mac,
            device_name=self._device_name,
            controller_host=self._controller_host(),
        )
        profile_lines, kick = self._installed_profile_lines(update, installed)
        if profile_lines:
            batch = [*(line for line in batch if line != "commit wireless"), *profile_lines, "commit wireless"]
        if not batch:
            self._commit_state(mac_filter, schedule)
            return ReconciliationResult(applied=True, changed=False, error=limit_error)

        # A full sync writes every section again. When that leaves the config
        # as it was, skip the commit and the reload (no flash write, no
        # hostapd restart).
        # Noted before the commit, in case the agent stops before the reload.
        mark = self._ppsk.stage() if self._ppsk is not None else []
        kicked_before = self._add_kick(kick)
        self._save_note(wifi=True, network="commit network" in batch or self._network_reload_owed)
        if self._skip_unchanged_reload:
            result, written = run_uci_batch_if_changed(self._runner, batch, mark=mark)
        else:
            result, written = run_uci_batch(self._runner, with_mark(batch, mark)), True
        if result.returncode != 0:
            # One config may be saved although the other failed.
            if "wireless" not in maybe_committed_configs(result):
                self._kick = kicked_before
            self._note_failed_batch(result)
            committed = committed_configs(result)
            self._unknown = "wireless" in maybe_committed_configs(result) and "wireless" not in committed
            if "network" in committed:
                release_vlan_bridges(self._runner, batch)
            if "wireless" in committed:
                self._written = True
                self._commit_state(mac_filter, schedule)
            return ReconciliationResult(
                applied=False,
                changed=bool(maybe_committed_configs(result)),
                error=_join_errors((result.stderr or result.stdout or "uci batch failed").strip(), limit_error),
                command_count=len(batch),
            )
        self._written = True
        # UCI now holds the new filter; a failed reload does not undo that.
        self._commit_state(mac_filter, schedule)
        if not written and not self._reload_owed and not self._network_reload_owed:
            self._save_note()
            return ReconciliationResult(applied=True, changed=False, error=limit_error, command_count=len(batch))

        if "commit network" in batch:
            # New SSID VLAN bridges exist only after netifd reads the config.
            if written or self._network_reload_owed:
                release_vlan_bridges(self._runner, batch)
                self._network_reload_owed = True
        if reload_error := self._reload():
            return ReconciliationResult(
                applied=False,
                changed=True,
                error=_join_errors(reload_error, limit_error),
                command_count=len(batch),
            )

        return ReconciliationResult(
            applied=True,
            changed=True,
            error=limit_error,
            command_count=len(batch),
        )

    def _note_failed_batch(self, result: CommandResult) -> None:
        """Keep the reload due for what a failed batch saved, or may have saved."""
        saved = maybe_committed_configs(result)
        self._reload_owed = self._reload_owed or "wireless" in saved
        self._network_reload_owed = self._network_reload_owed or "network" in saved
        self._save_note()

    def _save_note(self, *, wifi: bool | None = None, network: bool | None = None) -> None:
        self._note.save(
            {
                "wifi": self._reload_owed if wifi is None else wifi,
                "network": self._network_reload_owed if network is None else network,
                "kick": {section: identity for section, (_, _, identity) in sorted(self._kick.items())},
            }
        )

    def _installed_profile_errors(
        self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities
    ) -> tuple[tuple[str, ...], WirelessState]:
        """Check new PPSK profiles against SSIDs that are not in this SET.

        The expiry check would write the keys later without the SSID's checks.
        Returns the wireless config too, when a profile changed.
        """
        if self._ppsk is None or update.ppsk_profiles is None or update.wlan_lists_complete:
            return (), {}
        refused: dict[str, list[str]] = {}
        on_vlan = set()
        for profile in update.ppsk_profiles.profiles:
            if profile.deleted:
                continue
            if errors := ppsk_key_errors(profile.keys, capabilities):
                refused[str(profile.profile_id)] = errors
            if any(key.vlan for key in profile.keys):
                on_vlan.add(str(profile.profile_id))
        # Which SSIDs use a profile that changed is only in the wireless config.
        if not refused and self._ppsk.profiles == self._ppsk_before:
            return (), {}
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            return ("cannot read the wireless config; refusing PPSK profiles that cannot be checked against its SSIDs",), {}
        wireless_state = parse_uci_show(result.stdout)
        sent = {_wlan_section(wlan) for wlan in (*update.wlans, *update.wlans_off)}
        found = []
        for section, options in sorted(wireless_state.items()):
            profile_id = options.get(PPSK_PROFILE_OPTION, "")
            if section in sent or options.get("openomada_managed") != "1" or not profile_id:
                continue
            found.extend(f"SSID section {section}: {error}" for error in refused.get(profile_id, ()))
            if profile_id in on_vlan and self._portal_network and options.get("network") == self._portal_network:
                found.append(f"SSID section {section}: a VLAN on a PPSK key together with a portal is not supported")
            elif profile_id in on_vlan and not _has_dynamic_vlan(options):
                found.append(f"SSID section {section}: a VLAN on a PPSK key needs the SSID in the same change")
        return tuple(found), wireless_state

    def _installed_profile_lines(
        self, update: ApplyDeviceConfigurationCommand, wireless_state: WirelessState
    ) -> tuple[list[str], list[tuple[str, str]]]:
        """Write changed PPSK profiles to SSIDs that are not in this SET.

        Without this a key the controller replaced would work until it sends
        the SSID again. Returns the lines, and the sections that lost a key.
        A profile that is gone leaves its SSIDs with no key a client knows.
        """
        if self._ppsk is None or not wireless_state:
            return [], []
        before, after = self._ppsk_before, self._ppsk.profiles
        changed = {str(number) for number in {*before, *after} if before.get(number) != after.get(number)}
        sent = {_wlan_section(wlan) for wlan in (*update.wlans, *update.wlans_off)}
        now = self._clock()
        lines: list[str] = []
        kick = []
        for section, options in sorted(wireless_state.items()):
            profile_id = options.get(PPSK_PROFILE_OPTION, "")
            if section in sent or options.get("openomada_managed") != "1" or profile_id not in changed:
                continue
            profile = after.get(int(profile_id))
            keys = self._ppsk.keys(profile, now)
            wanted = {
                (uci_quote(key.key.reveal()), _normal_mac(key.mac) if key.mac else ANY_STATION_MAC, key.vlan or None)
                for key in keys
            }
            written = {
                (
                    station.get("key", ""), station.get("mac", ""),
                    int(station["vid"]) if station.get("vid", "").isdigit() else None,
                )
                for station in wireless_state.values()
                if station.get(".type") == "wifi-station" and station.get(PPSK_IFACE_OPTION) == section
            }
            label = active_label(profile, now) if profile is not None else NO_KEY_ACTIVE
            # With no active key the station holds a random one, new each time.
            same_keys = wanted == written or label == NO_KEY_ACTIVE
            if same_keys and label == options.get(PPSK_ACTIVE_OPTION, ""):
                continue
            log.info("PPSK v3: keys of SSID section %s changed with profile %s", section, profile_id)
            lines.extend(stale_ppsk_station_lines(wireless_state, {section}))
            lines.extend(ppsk_station_lines(section, keys))
            lines.append(_set("wireless", section, PPSK_ACTIVE_OPTION, label))
            if written - wanted:
                kick.append((section, _kick_identity(options)))
        return lines, kick

    def _add_kick(self, kick: Sequence[tuple[str, str]]) -> dict[str, tuple[int, int, str]]:
        """Disconnect these sections' clients after the reload; returns the work from before."""
        before = dict(self._kick)
        if kick:
            self._kick_number += 1
            self._kick.update({section: (self._kick_number, 0, identity) for section, identity in kick})
        return before

    def _reload(self) -> str:
        """Reload Wi-Fi, and the network first when that is due.

        Returns the error. What failed stays owed (see ``_retry_reload``).
        """
        self._reload_owed = True
        return self._run_owed_reloads()

    def _run_owed_reloads(self) -> str:
        errors = []
        if self._network_reload_owed:
            result = self._runner.run(["ubus", "call", "network", "reload"])
            self._network_reload_owed = result.returncode != 0
            if result.returncode == 0:
                self._reload_owed = True  # the SSIDs can join the new bridges now
            else:
                errors.append(f"network reload failed: {(result.stderr or result.stdout).strip()}")
        if self._reload_owed:
            result = self._runner.run(["wifi", "reload"])
            self._reload_owed = result.returncode != 0
            if result.returncode != 0:
                errors.append((result.stderr or result.stdout or "wifi reload failed").strip())
        self._save_note()
        if not self._reload_owed:
            self._start_disconnect()
        return "; ".join(errors)

    def _start_disconnect(self) -> None:
        if self._kick and not self._kick_running:
            # hostapd reads the new keys a moment after the reload returns.
            self._kick_running = True
            threading.Thread(
                target=self._disconnect, args=(dict(self._kick),), name="ppsk-expiry", daemon=True
            ).start()

    def _retry_reload(self) -> None:
        if not self._reload_owed and not self._network_reload_owed:
            self._start_disconnect()  # one that did not work before
            return
        error = self._run_owed_reloads()
        if error:
            log.warning("Reload after an earlier failure failed again: %s", error)
        else:
            log.info("Reload after an earlier failure done")

    def _refuse(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
        errors: Sequence[str],
    ) -> ReconciliationResult:
        """Refuse the SET, but first remove SSIDs it refuses for security.

        That is an open SSID, or a portal SSID whose clients skip the portal.

        Before securityMode was checked, an SSID the agent cannot secure
        (WPA-Enterprise, PPSK, OWE, WPA-Personal without a key) was written as
        an open network. A refused SET writes nothing, so such a section would
        stay open until the SSID is changed in the controller. The section is
        deleted, not just disabled: the WLAN schedule tick would otherwise
        turn a disabled section back on. The next accepted SET rebuilds it.
        """
        error = "; ".join(errors)
        # An open SSID whose MAC authentication is refused would otherwise
        # stay up open with no MAC check.
        controller_host = self._controller_host()
        wlans = _active_wlans(update, capabilities)
        insecure = {
            _wlan_section(wlan)
            for wlan in wlans
            if _security_mode_errors(wlan, capabilities, controller_host)
            or mac_auth_errors(wlan, capabilities, portal=wlan.portal.enabled, controller_host=controller_host)
        }
        portal_on_vlan = {_wlan_section(wlan) for wlan in wlans if _portal_vlan_errors(wlan)}
        if not insecure and not portal_on_vlan:
            return ReconciliationResult(applied=False, changed=False, error=error)
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            log.warning("uci show wireless failed; cannot check refused SSIDs for open sections")
            return ReconciliationResult(applied=False, changed=False, error=error)
        wireless_state = parse_uci_show(result.stdout)
        stale = sorted(
            {section for section in insecure if _open_agent_ssid(wireless_state.get(section, {}))}
            # With a password too: its clients are online with no login page.
            # One that still works on the portal network stays, also when open.
            | {section for section in portal_on_vlan if self._bypasses_portal(section, wireless_state)}
        )
        if not stale:
            return ReconciliationResult(applied=False, changed=False, error=error)
        lines = [f"delete wireless.{section}" for section in stale]
        lines.extend(stale_ppsk_station_lines(wireless_state, set(stale)))
        lines.append("commit wireless")
        self._save_note(wifi=True)
        batch = run_uci_batch(self._runner, lines)
        if batch.returncode != 0:
            self._note_failed_batch(batch)
            detail = (batch.stderr or batch.stdout or "uci batch failed").strip()
            log.warning("Could not remove SSID sections %s: %s", ", ".join(stale), detail)
            return ReconciliationResult(applied=False, changed=False, error=error, command_count=len(lines))
        log.warning("Removed SSID sections %s: their SSIDs are refused for security", ", ".join(stale))
        if detail := self._reload():
            log.warning("wifi reload after removing SSIDs failed: %s", detail)
        return ReconciliationResult(
            applied=False,
            changed=True,
            error=f"{error}; removed the SSID left by an earlier apply",
            command_count=len(lines),
        )

    def _bypasses_portal(self, section: str, wireless_state: WirelessState) -> bool:
        """Whether clients of this SSID land anywhere but on the portal network."""
        options = wireless_state.get(section, {})
        if options.get(".type") != "wifi-iface" or options.get("openomada_managed") != "1":
            return False
        return (
            options.get("network") != self._portal_network
            or _has_dynamic_vlan(options)
            or any(
                station.get(".type") == "wifi-station" and station.get(PPSK_IFACE_OPTION) == section and station.get("vid")
                for station in wireless_state.values()
            )
        )

    def condition_tick(self, decide: Callable[[str, Mapping[str, str]], bool | None]) -> bool:
        """Pause or resume SSIDs for Conditional SSID Broadcast.

        ``decide`` gets each agent SSID section and its options and returns
        True to pause it, False to resume it, or None to leave it. Returns
        True when it changed the AP.
        """
        with self._lock:
            result = self._runner.run(["uci", "-q", "show", "wireless"])
            if result.returncode != 0:
                return False
            wireless_state = parse_uci_show(result.stdout)
            lines: list[str] = []
            for section, _ssid_id, _band in _managed_ssid_sections(wireless_state):
                options = wireless_state[section]
                paused = decide(section, options)
                if paused is not None:
                    lines.extend(condition_pause_lines(section, options, paused, (SCHEDULE_OFF_OPTION,)))
            if not lines:
                return False
            lines.append("commit wireless")
            self._save_note(wifi=True)
            batch = run_uci_batch(self._runner, lines)
            if batch.returncode != 0:
                self._note_failed_batch(batch)
                log.warning("Conditional SSID Broadcast not applied: %s", (batch.stderr or batch.stdout).strip())
                return False
            if error := self._reload():
                log.warning("Conditional SSID Broadcast: %s", error)
            return True

    def _settle_interrupted_profiles(self) -> None:
        """Decide about PPSK profiles an agent run staged and then stopped."""
        if self._ppsk is None or self._ppsk.interrupted is None:
            return
        # ``uci show`` shows staged changes too, and the next commit would save
        # them. They are from the batch that was cut off, so they go first.
        changes = self._runner.run(["uci", "changes", "wireless"])
        if changes.returncode != 0:
            return  # on the next tick or SET
        if changes.stdout.strip() and self._runner.run(["uci", "revert", "wireless"]).returncode != 0:
            return
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode == 0:
            self._ppsk.settle_interrupted(parse_uci_show(result.stdout))

    def tick(self) -> ReconciliationResult | None:
        """Turn scheduled SSIDs off or back on, and write PPSK v3 keys whose
        expiry changed; None when nothing changed.

        Called about once a minute. Reads UCI only while a schedule is linked
        or a PPSK v3 key has an expiry (and once after start, to undo a stale
        schedule).
        """
        with self._lock:
            if self._ppsk is not None:
                self._settle_interrupted_profiles()
                self._ppsk.save_again()
            self._retry_reload()
            return self._tick()

    def _tick(self) -> ReconciliationResult | None:
        ppsk_timed = self._ppsk is not None and self._ppsk.timed and self._ppsk.interrupted is None
        if self._ticked and not (self._schedule.enabled and self._schedule.assoc) and not ppsk_timed:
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
        kick = self._ppsk_expiry_lines(wireless_state, now, lines) if ppsk_timed else []
        if not lines:
            return None
        lines.append("commit wireless")
        kicked_before = self._add_kick(kick)
        self._save_note(wifi=True)
        batch = run_uci_batch(self._runner, lines)
        if batch.returncode != 0:
            if "wireless" not in maybe_committed_configs(batch):
                self._kick = kicked_before
            self._note_failed_batch(batch)
            error = (batch.stderr or batch.stdout or "uci batch failed").strip()
            log.warning("WLAN schedule not applied: %s", error)
            return ReconciliationResult(applied=False, changed=False, error=error, command_count=len(lines))
        if error := self._reload():
            log.warning("WLAN schedule: %s", error)
            return ReconciliationResult(applied=False, changed=True, error=error, command_count=len(lines))
        return ReconciliationResult(applied=True, changed=True, command_count=len(lines))

    def _ppsk_expiry_lines(self, wireless_state: WirelessState, now: datetime, lines: list[str]) -> list[tuple[str, str]]:
        """Rewrite the PPSK v3 keys of sections whose active keys changed.

        Adds the UCI lines to ``lines`` and returns the sections that lost a
        key: their clients are disconnected after the reload.
        """
        assert self._ppsk is not None
        kick: list[tuple[str, str]] = []
        for section, options in sorted(wireless_state.items()):
            if options.get(".type") != "wifi-iface" or options.get("openomada_managed") != "1":
                continue
            try:
                profile = self._ppsk.get(int(options.get(PPSK_PROFILE_OPTION, "")))
            except ValueError:
                continue
            if profile is None:
                continue
            written = options.get(PPSK_ACTIVE_OPTION, "")
            label = active_label(profile, now)
            if label == written:
                continue
            log.info("PPSK v3: active keys of SSID section %s changed (%s -> %s)", section, written or "?", label)
            lines.extend(stale_ppsk_station_lines(wireless_state, {section}))
            lines.extend(ppsk_station_lines(section, self._ppsk.keys(profile, now)))
            lines.append(_set("wireless", section, PPSK_ACTIVE_OPTION, label))
            before = set(written.split(",")) - {"", NO_KEY_ACTIVE}
            after = set(label.split(",")) - {NO_KEY_ACTIVE}
            if before - after:
                kick.append((section, _kick_identity(options)))
        return kick

    def _disconnect(self, kick: dict[str, tuple[int, int, str]]) -> None:
        done: set[str] = set()
        try:
            self._sleep(PPSK_DISCONNECT_DELAY_SECONDS)
            # Without the lock: a slow hostapd must not hold up the session.
            shown = self._runner.run(["uci", "-q", "show", "wireless"])
            status = self._runner.run(["ubus", "call", "network.wireless", "status"])
            if shown.returncode != 0 or status.returncode != 0:
                log.warning("PPSK v3: could not list the Wi-Fi interfaces to disconnect expired clients")
                return
            wireless_state = parse_uci_show(shown.stdout)
            ifnames = section_ifnames(status.stdout)
            count = 0
            for section, (_, _, identity) in sorted(kick.items()):
                if _kick_identity(wireless_state.get(section, {})) != identity:
                    done.add(section)  # another SSID is there now
                    continue
                names = ifnames.get(section, ())
                disconnected = disconnect_clients(self._runner, names) if names else None
                if disconnected is not None:
                    done.add(section)
                    count += disconnected
            log.info("PPSK v3: disconnected %d client(s) after a key expired; clients with a valid key join again", count)
        finally:
            self._disconnect_done(kick, done)

    def _disconnect_done(self, kick: dict[str, tuple[int, int, str]], done: set[str]) -> None:
        """Keep the sections that did not work for the next tick, a few times.

        An SSID that is off has no interface and no clients, so it is given up.
        A key that expired meanwhile is new work, which stays.
        """
        with self._lock:
            self._kick_running = False
            for section, (number, tries, identity) in kick.items():
                if self._kick.get(section) != (number, tries, identity):
                    continue
                if section in done:
                    del self._kick[section]
                elif tries + 1 >= PPSK_DISCONNECT_TRIES:
                    log.warning("PPSK v3: gave up disconnecting the clients of %s", section)
                    del self._kick[section]
                else:
                    self._kick[section] = (number, tries + 1, identity)
            self._save_note()
            if any(number > max(old for old, *_ in kick.values()) for number, *_ in self._kick.values()):
                if not self._reload_owed:
                    self._start_disconnect()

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
        """``network`` sections, read when SSIDs change.

        They show which VLAN bridges are unused and whether a management VLAN
        moved untagged SSIDs to their own interface.
        """
        if not (update.wlans or update.wlans_off or update.wlan_lists_complete):
            return {}
        result = self._runner.run(["uci", "-q", "show", "network"])
        if result.returncode != 0:
            return {}
        return parse_uci_show(result.stdout, "network")

    def portal_ssid_network(self) -> str:
        """The network a portal SSID joins, as ``build_uci_batch`` picks it."""
        if self._portal_network:
            return self._portal_network
        network = self._runner.run(["uci", "-q", "show", "network"])
        wireless = self._runner.run(["uci", "-q", "show", "wireless"])
        return untagged_network(
            parse_uci_show(network.stdout, "network") if network.returncode == 0 else {},
            parse_uci_show(wireless.stdout) if wireless.returncode == 0 else {},
        )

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

    def _controller_host(self) -> str:
        source = self._controller_host_source
        return (source() or "") if source is not None else ""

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


def _enhanced_iot_errors(wlan: WirelessNetwork) -> list[str]:
    """Check an SSID with Enhanced IoT Connectivity (``iotEnhancedEn``).

    TP-Link documents it as a 2.4 GHz SSID with 802.11r, PMF, WPA3, Load
    Balance and ARP-to-Unicast off. The controller sends each of those in its
    own field, so there is nothing else to write. Refuse a SET that does not
    match, so the option never claims more than the SSID does.
    """
    if not wlan.iot_enhanced:
        return []
    multicast = wlan.multicast
    conflicts = [
        name
        for name, on in (
            ("a band other than 2.4 GHz", wlan.band is not RadioBand.TWO_G),
            ("802.11r", wlan.security.fast_roaming),
            ("PMF", wlan.security.pmf_mode in (1, 2)),
            ("Load Balance", wlan.load_balance),
            ("ARP-to-Unicast", multicast is not None and multicast.arp_to_unicast),
        )
        if on
    ]
    return [f"Enhanced IoT Connectivity cannot be used with {name}" for name in conflicts]


def validate_update(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    controller_host: str = "",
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
        errors.extend(_vlan_pool_errors(wlan, capabilities))
        errors.extend(_dynamic_vlan_errors(wlan, capabilities))
        errors.extend(_portal_vlan_errors(wlan))
        option82 = wlan.vlan.dhcp_option82
        if option82 is not None and option82.enabled:
            if not capabilities.supports_option82:
                errors.append("DHCP Option 82 is off on this AP (OMADA_CAP_OPTION82=false)")
            elif wlan.portal.enabled:
                # The portal's DHCP server runs on the AP; relayed requests
                # leave through the bridge and never reach it.
                errors.append("DHCP Option 82 on a portal SSID is not implemented")
            else:
                errors.extend(
                    option82_errors(True, option82.format, option82.circuit_id + option82.remote_id)
                )
        errors.extend(_enhanced_iot_errors(wlan))
        if wlan.prohibit_wifi_share and not capabilities.supports_prohibit_wifi_share:
            errors.append("Prohibit Wi-Fi Sharing is off on this AP (OMADA_CAP_PROHIBIT_WIFI_SHARE=false)")
        errors.extend(ssid_condition_errors(wlan.condition, capabilities))
        if wlan.portal.enabled and not capabilities.supports_portal:
            errors.append("portal WLAN requested but platform capability is disabled")
        errors.extend(_security_mode_errors(wlan, capabilities, controller_host))
        if _wlan_psk_key(wlan) is not None:
            errors.extend(_psk_errors(wlan, capabilities))
        if wlan.load_balance and not capabilities.supports_80211k:
            errors.append("Load Balance requested but the 802.11k capability is disabled")
        errors.extend(_rate_control_errors(wlan))
        # RADIUS servers are applied for WPA-Enterprise (checked with its
        # security mode) and for MAC authentication on open and WPA-Personal
        # SSIDs. PPSK with RADIUS is not implemented.
        if wlan.security.security_mode != SECURITY_WPA_ENTERPRISE and (
            wlan.security.radius_auth is not None or wlan.security.radius_accounting is not None
        ):
            errors.append("RADIUS for an SSID is only supported with WPA-Enterprise")
        errors.extend(mac_auth_errors(wlan, capabilities, portal=wlan.portal.enabled, controller_host=controller_host))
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
    return tuple(dict.fromkeys(errors))


def _vlan_pool(wlan: WirelessNetwork) -> tuple[int, ...]:
    """The sorted VLANs of an SSID's pool. Empty for one VLAN, which is no pool."""
    ids = sorted(expand_vlan_pool(wlan.vlan.vlan_pool_ids))
    return tuple(ids) if len(ids) > 1 else ()


def _vlan_pool_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
    """Why an SSID's VLAN pool cannot be applied (see local_radius.py)."""
    try:
        pool = _vlan_pool(wlan)
    except InvalidVlanId as exc:
        return [f"SSID {wlan.name!r}: {exc}"]
    if not pool:
        return []
    if not capabilities.supports_vlan_pool:
        return [
            f"SSID {wlan.name!r} uses a VLAN pool: it needs hostapd with RADIUS (full wpad), "
            "or OMADA_CAP_VLAN_POOL is off"
        ]
    if wlan.portal.enabled:
        return [f"SSID {wlan.name!r}: a VLAN pool together with a portal is not supported"]
    if _owe_transition(wlan, capabilities):
        return [f"SSID {wlan.name!r}: a VLAN pool together with OWE transition is not supported"]
    return []


def _portal_vlan_errors(wlan: WirelessNetwork) -> list[str]:
    """Refuse a portal SSID whose clients would land on a VLAN.

    openNDS only listens on the portal network. A client on a VLAN bridge
    never meets it, so it would be online with no login page.
    """
    if not wlan.portal.enabled:
        return []
    if wlan.vlan.vlan_id is not None:
        source = f"VLAN {wlan.vlan.vlan_id}"
    elif _dynamic_vlan(wlan) and wlan.security.security_mode != SECURITY_PPSK_WITHOUT_RADIUS:
        source = "a VLAN from RADIUS"
    elif any(key.vlan for key in wlan.security.ppsk_keys):
        source = "a VLAN on a PPSK key"
    else:
        return []
    return [f"SSID {wlan.name!r}: {source} together with a portal is not supported"]


def _asks_radius_about_mac(options: Mapping[str, str]) -> bool:
    """Whether OpenWrt writes ``macaddr_acl 2`` for this wifi-iface section."""
    return "auth_server" in options and not options.get("encryption", "").startswith("wpa")


def build_uci_batch(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
    *,
    current_htmodes: Mapping[str, str] | None = None,
    wireless_state: WirelessState | None = None,
    portal_network: str = "",
    mac_filter: MacFilterState | None = None,
    mac_filter_changed: bool = False,
    schedule: ScheduleState | None = None,
    schedule_changed: bool = False,
    now: datetime | None = None,
    network_state: WirelessState | None = None,
    clean_vlans: bool = True,
    device_mac: str = "",
    device_name: str = "",
    controller_host: str = "",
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
        network_lines.extend(vlan_bridge_lines(vlan_id))
    network_state = network_state or {}
    if network_state and clean_vlans:
        # VLAN bridges no SSID uses after this SET go, also after a delete.
        # The management VLAN's bridge stays (management_vlan.py).
        in_use = set(vlan_ids) | ssid_vlans_in_use(wireless_state, rebuilt | omitted | set(removed))
        management = management_vlan_id(network_state)
        if management is not None:
            in_use.add(management)
        network_lines.extend(stale_vlan_bridge_lines(network_state, in_use))
    # With a management VLAN on, SSIDs without a VLAN stay untagged on br-lan.
    untagged = untagged_network(network_state, wireless_state)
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
            options = wireless_state[section]
            lines.extend(
                _mac_filter_lines(
                    section,
                    policy,
                    reset=True,
                    asks_radius=_asks_radius_about_mac(options),
                    vlan_pool=pool_option(options),
                )
            )
            if capabilities.supports_mcast_mgmt:
                lines.extend(
                    multicast_exception_lines(section, mac_filter.multicast_exceptions(ssid_id, band), reset=True)
                )
    if schedule_changed:
        # SSIDs this SET does not rebuild still follow the new schedule.
        for section, ssid_id, band in _managed_ssid_sections(wireless_state):
            if section in rebuilt or section in omitted or section in removed:
                continue
            off = schedule.ssid_off(ssid_id, band, now)
            lines.extend(_schedule_lines(section, wireless_state[section], off))
    lines.extend(stale_ppsk_station_lines(wireless_state, rebuilt | omitted | set(removed)))
    coa_ports = _coa_ports(active_wlans, kept, wireless_state)
    local_ports = local_radius_ports(
        {_wlan_section(wlan) for wlan in active_wlans if _vlan_pool(wlan) or mac_login_differs(wlan)}, wireless_state
    )
    for section in sorted(kept):
        lines.extend(_kept_coa_lines(section, wireless_state.get(section, {}), coa_ports.get(section)))
    for wlan in active_wlans:
        lines.extend(
            _wlan_lines(
                wlan,
                capabilities,
                portal_network,
                radios,
                untagged,
                device_mac,
                device_name,
                controller_host,
                coa_port=coa_ports.get(_wlan_section(wlan)),
                local_port=local_ports.get(_wlan_section(wlan)),
            )
        )
        band_index = MAC_FILTER_BANDS.get(wlan.band)
        if band_index is not None:
            policy = mac_filter.policy(wlan.ssid_id, band_index)
            lines.extend(
                _mac_filter_lines(
                    _wlan_section(wlan),
                    policy,
                    reset=False,
                    asks_radius=wlan.security.security_mode != SECURITY_WPA_ENTERPRISE
                    and (wlan.security.radius_mac_auth is not None or bool(_vlan_pool(wlan))),
                    vlan_pool=_vlan_pool(wlan),
                )
            )
            if capabilities.supports_mcast_mgmt and wlan.multicast is not None and wlan.multicast.filter_mode:
                lines.extend(
                    multicast_exception_lines(
                        _wlan_section(wlan), mac_filter.multicast_exceptions(wlan.ssid_id, band_index), reset=False
                    )
                )
            if schedule.ssid_off(wlan.ssid_id, band_index, now):
                lines.extend(_schedule_lines(_wlan_section(wlan), {}, True))
        if (
            capabilities.supports_ssid_condition
            and wlan.condition is not None
            and wireless_state.get(_wlan_section(wlan), {}).get(COND_OFF_OPTION) == "1"
        ):
            # Rebuilding the section drops the pause. Keep it, or the SSID
            # broadcasts until the next check pauses it again.
            lines.extend(condition_pause_lines(_wlan_section(wlan), {}, True, ()))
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


def _has_dynamic_vlan(options: Mapping[str, str]) -> bool:
    return options.get("dynamic_vlan", "0") != "0" or "dynamic_vlan=1" in options.get("hostapd_bss_options", "")


def _kick_identity(options: Mapping[str, str]) -> str:
    """Which SSID and PPSK profile a section holds: another SSID can take its place."""
    return f"{options.get('openomada_ssid_id', '')}/{options.get(PPSK_PROFILE_OPTION, '')}"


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


CLIENT_INACTIVITY_SECONDS = 30


def _wlan_lines(
    wlan: WirelessNetwork,
    capabilities: PlatformCapabilities,
    portal_network: str = "",
    radios: Mapping[RadioBand, str] | None = None,
    untagged: str = "lan",
    device_mac: str = "",
    device_name: str = "",
    controller_host: str = "",
    coa_port: int | None = None,
    local_port: int | None = None,
) -> tuple[str, ...]:
    section = _wlan_section(wlan)
    device = _radio_section(wlan.band, wlan.radio_id, radios or {})
    network = untagged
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
        # A client that moves to another AP often does not tell this one.
        # After this many silent seconds hostapd sends it a null frame and
        # drops it when the frame is not acknowledged. hostapd's default is
        # 300 s, and until then the controller shows the client here. A real
        # EAP drops such a client within seconds (Observed: lab).
        _set("wireless", section, "max_inactivity", str(CLIENT_INACTIVITY_SECONDS)),
    ]
    if wlan.client_isolation is not None:
        lines.append(_set("wireless", section, "isolate", "1" if wlan.client_isolation else "0"))
    if capabilities.supports_mcast_mgmt:
        lines.extend(multicast_lines(section, wlan.multicast))
    if capabilities.supports_ssid_condition:
        lines.extend(ssid_condition_lines(section, wlan.condition))
    if capabilities.supports_option82:
        lines.extend(option82_lines(section, wlan.vlan.dhcp_option82, wlan.vlan.vlan_id))
    if capabilities.supports_prohibit_wifi_share and wlan.prohibit_wifi_share:
        # WifiSharingBlock sets TTL 1 on this SSID's IPv4 downlink.
        lines.append(_set("wireless", section, NO_SHARE_OPTION, "1"))
    if wlan.client_isolation and capabilities.supports_guest_network and not wlan.portal.enabled:
        # Guest Network: a fixed interface name lets GuestNetworkFilter keep
        # these clients off the LAN. A portal SSID is on its own routed
        # network already, and its clients must reach the AP for the portal.
        guest = guest_ifname(section)
        if guest is not None:
            lines.append(_set("wireless", section, "ifname", guest))

    psk_key = _wlan_psk_key(wlan)
    if psk_key is not None:
        lines.append(_set("wireless", section, "encryption", _psk_encryption(wlan.security)))
        lines.append(_set("wireless", section, "key", psk_key.reveal()))
        lines.extend(_pmf_lines(section, wlan.security))
        lines.extend(_fast_transition_lines(section, wlan.security))
    elif wlan.security.security_mode == SECURITY_PPSK_WITHOUT_RADIUS and capabilities.supports_ppsk:
        lines.extend(_ppsk_lines(section, wlan))
    elif wlan.security.security_mode == SECURITY_WPA_ENTERPRISE:
        lines.extend(
            _enterprise_lines(section, wlan, device_mac, device_name, controller_host, coa_port, local_port)
        )
    elif _owe_requested(wlan) and capabilities.supports_owe:
        # OpenWrt forces PMF (ieee80211w 2) for owe. With owe_transition it
        # also runs an open SSID with this name and a hidden OWE SSID named
        # "<name>OWE" that OWE clients move to (Observed: OpenWrt 25.12 ap.uc).
        lines.append(_set("wireless", section, "encryption", "owe"))
        if _owe_transition(wlan, capabilities):
            lines.append(_set("wireless", section, "owe_transition", "1"))
    else:
        lines.append(_set("wireless", section, "encryption", "none"))
    if wlan.security.security_mode != SECURITY_WPA_ENTERPRISE:
        lines.extend(mac_auth_lines(section, wlan, controller_host, local_port))
    pool = _vlan_pool(wlan)
    if pool and local_port is not None:
        lines.extend(_vlan_pool_lines(section, wlan, local_port))
    if pool or (_dynamic_vlan(wlan) and capabilities.supports_dynamic_vlan):
        lines.extend(_dynamic_vlan_lines(section, raw=_has_no_vlan_option(wlan)))
    if wlan.load_balance:
        # 802.11k neighbour and beacon reports, plus 802.11v BSS transition
        # management when hostapd has it (wpad-basic refuses bss_transition and
        # the radio stays down). They let a steering daemon (usteer) move
        # clients; hostapd alone only advertises them.
        lines.append(_set("wireless", section, "ieee80211k", "1"))
        if capabilities.supports_80211v:
            lines.append(_set("wireless", section, "bss_transition", "1"))
    return tuple(lines)


# ``dyVlanMode`` 1: the RADIUS profile's "VLAN Assignment for Wireless
# Network" is on (Observed: lab, 6.3.0.112). Other values are Unknown.
DYNAMIC_VLAN_RADIUS = 1


def _dynamic_vlan(wlan: WirelessNetwork) -> bool:
    return wlan.vlan.dynamic_vlan_mode == DYNAMIC_VLAN_RADIUS


def _dynamic_vlan_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
    mode = wlan.vlan.dynamic_vlan_mode
    if mode is None or mode == 0:
        return []
    if mode != DYNAMIC_VLAN_RADIUS:
        return [f"unsupported dyVlanMode {mode}"]
    if wlan.security.security_mode == SECURITY_PPSK_WITHOUT_RADIUS:
        # PPSK sends dyVlanMode 1 even when no key has a VLAN (Observed: lab,
        # 6.3.0.112). The PPSK checks refuse a key with a VLAN when dynamic
        # VLAN is off.
        return []
    if not capabilities.supports_dynamic_vlan:
        return ["dynamic VLAN requested but platform capability is disabled"]
    if wlan.security.security_mode != SECURITY_WPA_ENTERPRISE and wlan.security.radius_mac_auth is None:
        return ["dynamic VLAN is only supported with WPA-Enterprise, MAC authentication or PPSK"]
    return []


def _has_no_vlan_option(wlan: WirelessNetwork) -> bool:
    """Open and OWE SSIDs: OpenWrt leaves ``dynamic_vlan`` out for them.

    Observed: OpenWrt 25.12 ap.uc sets ``vlan_possible`` only for WPA.
    """
    return _wlan_psk_key(wlan) is None and wlan.security.security_mode not in (
        SECURITY_WPA_ENTERPRISE,
        SECURITY_PPSK_WITHOUT_RADIUS,
    )


def _vlan_pool_lines(section: str, wlan: WirelessNetwork, local_port: int) -> list[str]:
    """Settings of the agent's own RADIUS server for an SSID with a VLAN pool."""
    lines = [_set("wireless", section, POOL_OPTION, " ".join(wlan.vlan.vlan_pool_ids))]
    if _dynamic_vlan(wlan):
        lines.append(_set("wireless", section, SERVER_VLAN_OPTION, "1"))
    if wlan.security.security_mode != SECURITY_WPA_ENTERPRISE and wlan.security.radius_mac_auth is None:
        # No RADIUS on this SSID: hostapd asks only the agent.
        lines += [
            f"add_list wireless.{section}.auth_server='{LOOPBACK_HOST}'",
            _set("wireless", section, "auth_port", str(local_port)),
            _set("wireless", section, "auth_secret", LOOPBACK_SECRET),
        ]
    return lines


def _dynamic_vlan_lines(section: str, *, raw: bool = False) -> tuple[str, ...]:
    """Let hostapd put each client on the VLAN its RADIUS server names.

    ``dynamic_vlan`` 1: a client without a VLAN stays on the SSID's own
    network. For VLAN ``<id>`` hostapd adds the client's interface
    (``<ifname>.<id>``) to bridge ``br-ovlan<id>``, the name SSID VLAN uses.
    If the VLAN has no bridge yet, hostapd makes it with port ``vlan<id>``,
    and removes both when the last client on that VLAN leaves.

    ``vlan_naming`` 0 gives that name. With 1 the port is ``br-lan.<id>``, as
    for SSID VLAN, and hostapd took the port of an SSID VLAN's bridge away
    when its last client left, so the SSID lost its network (Observed:
    hostapd 2025.08.26, OpenWrt 25.12.6).

    ``raw`` writes the same settings as hostapd lines, for SSIDs where
    OpenWrt does not pass these options on.
    """
    if raw:
        return tuple(
            f"add_list wireless.{section}.hostapd_bss_options='{line}'"
            for line in (
                "dynamic_vlan=1",
                "vlan_naming=0",
                f"vlan_bridge={VLAN_BRIDGE_PREFIX}",
                f"vlan_tagged_interface={LAN_BRIDGE}",
            )
        )
    return (
        _set("wireless", section, "dynamic_vlan", "1"),
        _set("wireless", section, "vlan_tagged_interface", LAN_BRIDGE),
        _set("wireless", section, "vlan_bridge", VLAN_BRIDGE_PREFIX),
        _set("wireless", section, "vlan_naming", "0"),
    )


def _open_agent_ssid(options: Mapping[str, str]) -> bool:
    """An agent-created SSID section with no encryption, on or off.

    A disabled one counts too: the WLAN schedule may turn it back on.
    """
    return (
        options.get(".type") == "wifi-iface"
        and options.get("openomada_managed") == "1"
        and options.get("encryption", "none") == "none"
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


def _coa_ports(
    active_wlans: Sequence[WirelessNetwork],
    kept: Mapping[str, RadioBand],
    wireless_state: Mapping[str, Mapping[str, str]],
) -> dict[str, int]:
    """A local CoA port for each SSID section that listens for CoA.

    hostapd crashed after a Disconnect-Request when two SSID sections both
    listened on port 3799, and each listener finds only the clients of its
    own SSID section (Observed: lab, OpenWrt 25.12.6, wpad-mbedtls
    2025.08.26). So each section gets its own local port, and the agent's
    relay passes requests from port 3799 to all of them (coa_relay.py).
    """
    wanted = {_wlan_section(wlan) for wlan in active_wlans if coa_wanted(wlan.security)}
    listening = {section for section in kept if wireless_state.get(section, {}).get("dae_client")}
    return {section: COA_LOCAL_PORT + index for index, section in enumerate(sorted(wanted | listening))}


def _kept_coa_lines(section: str, options: Mapping[str, str], port: int | None) -> list[str]:
    """Move a section this SET does not rebuild to its local CoA port."""
    client = options.get(COA_CLIENT_OPTION) or options.get("dae_client", "")
    if port is None or not client or client == COA_LOCAL_CLIENT or not options.get("dae_secret"):
        return []
    lines = coa_lines(section, client, options.get("dae_secret", ""), port)
    current = [
        _set("wireless", section, name, options.get(name, ""))
        for name in ("dae_client", "dae_secret", "dae_port", COA_CLIENT_OPTION)
    ]
    return [] if lines == current else lines


def _wlan_section(wlan: WirelessNetwork) -> str:
    suffix = wlan.index if wlan.index is not None else wlan.ssid_id
    if suffix is None:
        suffix = _slug(wlan.name) or "ssid"
    return _slug(f"openomada_{wlan.band.value}_{suffix}")[:48]


