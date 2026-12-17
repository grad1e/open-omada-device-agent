"""Platform telemetry mapped to Omada AP inform keys."""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ....contexts.clients.domain import ClientRadioBand, ClientReadIncomplete, WirelessClientState
from ....contexts.wireless.domain import RadioBand
from ....shared.domain import MacAddress
from ....util.mac_format import to_omada
from .association_timing import AssociationTimes, InterfaceLabel
from .station_details import ClientActivity, wifi_mode
from .guest_network import is_guest_ifname
from .device_profile import RADIO_ID_BY_BAND
from .uci_radio import assign_radio_bands
from .phy_rate import top_phy_rate
from .vlan_bridge import client_vlan_of, network_vlan_id
from .station_counters import RadioCounterTotals, merge_station_dumps
from .command_runner import CommandRunner, SubprocessRunner
from .hostapd_ctrl import radius_user_names
from ....application.contracts import PlatformCapabilities
from .capabilities import detect_platform_capabilities

INFORM_SUFFIX_BY_BAND = {
    RadioBand.TWO_G: "2G",
    RadioBand.FIVE_G: "5G",
    RadioBand.FIVE_G2: "5G2",
    RadioBand.SIX_G: "6G",
}


@dataclass(frozen=True)
class OpenWrtWirelessInterface:
    ifname: str
    ssid: str | None
    band: RadioBand | None
    # The SSID's own VLAN, 0 without one.
    vlan_id: int = 0


# Controller 6.3.0.111 reads ``SsidStats.id`` as a primitive long; a missing id
# throws NullPointerException in its SSID traffic statistics. ``-1`` is the value
# it treats as "not a controller-managed SSID".
UNMANAGED_SSID_ID = -1
# ubus waits 30 s by default for a hostapd interface that is going down
# (Observed: lab, during wifi reload), which would stall each INFORM.
HOSTAPD_UBUS_TIMEOUT = "5"
# uci option that stores the controller's SSID ``id`` on each managed wifi-iface.
SSID_ID_OPTION = "openomada_ssid_id"
# Controller 6.3.0.111 unboxes these ``wSettings_*`` utilisation fields (percent)
# in its AP health checks; missing values throw NullPointerException.
UTILIZATION_KEYS = ("busyUti", "txUti", "rxUti", "interUti")

# deviceInfo.nf: noise floor in dBm per radio, 0 for a radio the AP lacks.
# An EAP225 sends [-109, -101, 0, 0]; Controller 6.3 stores the entries as
# the 2.4 GHz, 5 GHz, second 5 GHz and 6 GHz noise floor, in that order.
NOISE_FLOOR_KEY = "nf"
NOISE_FLOOR_BANDS = (RadioBand.TWO_G, RadioBand.FIVE_G, RadioBand.FIVE_G2, RadioBand.SIX_G)

# deviceInfo.temp: whole degrees C, 0 where there is no sensor. An EAP225
# sends [0, 0, 72]: its CPU and 2.4 GHz radio share a chip with no sensor and
# its 5 GHz radio chip has one, so the order is taken to be CPU, 2.4 GHz,
# 5 GHz (Inferred). The controller only passes it to its usage analytics.
TEMPERATURE_KEY = "temp"
TEMPERATURE_BANDS = (RadioBand.TWO_G, RadioBand.FIVE_G)

# deviceInfo.txRate/rxRate: Wi-Fi bytes per second sent and received since
# the last INFORM, all radios together. On an idle EAP225 they track its
# radioTraffic byte counters (about 700 and 3300 B/s), so the unit is taken
# to be bytes per second (Inferred). The assembler moves these keys and
# ``nf`` and ``temp`` into deviceInfo.


@dataclass(frozen=True)
class ChannelSurvey:
    """Cumulative ``iw survey dump`` counters for the in-use channel, in ms."""

    frequency: int
    active: int
    busy: int
    receive: int
    transmit: int


class OpenWrtWirelessTelemetry:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        sys_net: Path = Path("/sys/class/net"),
        debugfs: Path = Path("/sys/kernel/debug/ieee80211"),
        thermal: Path = Path("/sys/class/thermal"),
        clock: Any = time.monotonic,
        streams: Mapping[RadioBand, int] | None = None,
        region: int | None = None,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        # ``wSettings_*.region``: an EAP225 sends the same code there as
        # ``customizeRegion`` at adoption (Observed: 841 in both).
        self._region = region
        # Spatial streams per band (from ``iw list``), for ``txR``.
        self._streams = dict(streams or {})
        self._station_counter_totals = RadioCounterTotals()
        self._surveys: dict[str, ChannelSurvey] = {}
        self._sys_net = sys_net
        self._debugfs = debugfs
        self._thermal = thermal
        self._clock = clock
        self._fcs_errors: dict[str, int] = {}
        self._last_bytes: tuple[float, int, int] | None = None
        # Last width and mode seen per ``wSettings_*`` key (see _keep_radio_mode).
        self._last_radio_mode: dict[str, dict[str, object]] = {}

    def collect(self) -> dict[str, object]:
        try:
            result = self._runner.run(["ubus", "call", "network.wireless", "status"])
        except OSError:
            return {}
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        try:
            status = json.loads(result.stdout)
        except json.JSONDecodeError:
            return {}
        if not isinstance(status, Mapping):
            return {}
        payload = _augment_with_hostapd_ssid_stats(
            openwrt_wireless_inform_from_status(status, ssid_ids=self._ssid_ids()),
            status,
            self._runner,
            self._sys_net,
        )
        self._merge_live_radio_state(payload, status)
        self._keep_radio_mode(payload, status)
        payload.update(self._wifi_rates(payload))
        if self._region is not None:
            for key, value in payload.items():
                if key.startswith("wSettings_") and isinstance(value, dict):
                    value["region"] = self._region
        return payload

    def _keep_radio_mode(self, payload: Mapping[str, object], status: Mapping[str, Any]) -> None:
        """Fill ``bw`` and ``rdMode`` with the last values seen while ``htmode`` is missing.

        During ``wifi reload`` the radio status briefly has no ``htmode``.
        Without these keys the controller showed Mode "802.11undefined" and
        Channel Width "-" until a later inform (Observed: home Jio, Force
        Provision, Controller 6.3.0.112, 2026-12-12). ``bw`` may come back
        from ``iw`` before ``htmode`` does, so the gap is told by ``htmode``.
        A legacy radio (``NOHT``) has ``htmode`` and no ``rdMode``, so it
        gets no old mode.
        """
        bands = _radio_bands(status)
        for radio_name, raw_radio in status.items():
            band = bands.get(str(radio_name))
            if band is None or not isinstance(raw_radio, Mapping):
                continue
            key = f"wSettings_{INFORM_SUFFIX_BY_BAND[band]}"
            value = payload.get(key)
            if not isinstance(value, dict):
                continue
            config = _mapping(raw_radio.get("config"))
            # The same sources _wireless_info reads the mode from.
            htmode = config.get("htmode") or config.get("bandwidth") or raw_radio.get("htmode")
            if htmode not in (None, ""):
                self._last_radio_mode[key] = {
                    field: value[field] for field in ("bw", "rdMode") if field in value
                }
            else:
                for field, last in self._last_radio_mode.get(key, {}).items():
                    value.setdefault(field, last)

    def _wifi_rates(self, payload: Mapping[str, object]) -> dict[str, int]:
        """``txRate``/``rxRate``: Wi-Fi bytes per second since the last call."""
        rx = tx = 0
        for key, value in payload.items():
            if key.startswith("radioTraffic_") and isinstance(value, Mapping):
                rx += _optional_int(value.get("rx")) or 0
                tx += _optional_int(value.get("tx")) or 0
        now = float(self._clock())
        last, self._last_bytes = self._last_bytes, (now, rx, tx)
        if last is None or now <= last[0] or rx < last[1] or tx < last[2]:
            return {}
        elapsed = now - last[0]
        return {"txRate": round((tx - last[2]) / elapsed), "rxRate": round((rx - last[1]) / elapsed)}

    def _radio_temperature(self, ifname: str) -> int | None:
        for sensor in sorted((self._sys_net / ifname / "phy80211").glob("hwmon*/temp1_input")):
            value = _millidegrees(sensor)
            if value is not None:
                return value
        return None

    def _cpu_temperature(self) -> int | None:
        zones = sorted(self._thermal.glob("thermal_zone*"))
        for zone in sorted(zones, key=lambda z: "cpu" not in _read_text(z / "type")):
            value = _millidegrees(zone / "temp")
            if value is not None:
                return value
        return None

    def _operating_channel(self, ifname: str) -> dict[str, str]:
        try:
            result = self._runner.run(["iw", "dev", ifname, "info"])
        except OSError:
            return {}
        if result.returncode != 0:
            return {}
        return parse_operating_channel(result.stdout)

    def _station_totals(self, radio_name: str, raw_radio: Mapping[str, Any]) -> dict[str, int]:
        """Running ``txRP``/``rxDP`` totals over the radio's clients."""
        dumps = []
        for interface in _interfaces(raw_radio.get("interfaces")):
            ifname = _interface_ifname(interface)
            if not ifname:
                continue
            try:
                result = self._runner.run(["iw", "dev", ifname, "station", "dump"])
            except OSError:
                return self._station_counter_totals.last(radio_name)
            if result.returncode != 0:
                return self._station_counter_totals.last(radio_name)
            dumps.append(result.stdout)
            dumps.extend(_client_vlan_dumps(self._runner, self._sys_net, ifname).values())
        if not dumps:
            return self._station_counter_totals.last(radio_name)
        return self._station_counter_totals.update(radio_name, merge_station_dumps(dumps))

    def _bad_fcs_since_last(self, ifname: str) -> int | None:
        """Frames with a bad checksum the radio received since the last INFORM.

        An EAP225 sends a count that rises and falls between INFORMs, so it
        is a count per INFORM, not a total (Observed: lab, 2026-12-09).
        mac80211 keeps a total per radio in debugfs. The first reading, and
        one lower than the last (a driver reset), only set the start.
        """
        try:
            phy = (self._sys_net / ifname / "phy80211" / "name").read_text().strip()
            total = int((self._debugfs / phy / "statistics" / "dot11FCSErrorCount").read_text().strip())
        except (OSError, ValueError):
            return None
        last = self._fcs_errors.get(phy)
        self._fcs_errors[phy] = total
        if last is None or total < last:
            return None
        return total - last

    def _ssid_ids(self) -> dict[str, int]:
        try:
            result = self._runner.run(["uci", "-q", "show", "wireless"])
        except OSError:
            return {}
        if result.returncode != 0:
            return {}
        return parse_uci_ssid_ids(result.stdout)

    def _merge_live_radio_state(
        self,
        payload: dict[str, object],
        status: Mapping[str, Any],
    ) -> None:
        """Add the operating channel/width and channel utilisation per radio.

        uci holds the configured values (``auto``, the widest allowed width);
        a real EAP reports what the radio runs on, e.g. 20 MHz after a 2.4 GHz
        Auto 20/40 radio fell back because of overlapping networks.
        """
        bands = _radio_bands(status)
        noise: dict[RadioBand, int] = {}
        temperature: dict[RadioBand, int] = {}
        for radio_name, raw_radio in status.items():
            band = bands.get(str(radio_name))
            info = payload.get(f"wSettings_{INFORM_SUFFIX_BY_BAND[band]}") if band else None
            if not isinstance(raw_radio, Mapping) or not isinstance(info, dict):
                continue
            ifname = next(
                (
                    name
                    for interface in _interfaces(raw_radio.get("interfaces"))
                    if (name := _interface_ifname(interface))
                ),
                None,
            )
            if ifname is None:
                continue
            info.update(self._operating_channel(ifname))
            htmode = str(_mapping(raw_radio.get("config")).get("htmode") or "")
            streams = self._streams.get(band) if band is not None else None
            tx_rate = (
                top_phy_rate(htmode, str(info.get("bw") or ""), streams, two_g=band is RadioBand.TWO_G)
                if streams
                else None
            )
            if tx_rate is not None:
                info["txR"] = tx_rate
            radio_temp = self._radio_temperature(ifname)
            if band is not None and radio_temp is not None:
                temperature[band] = radio_temp
            traffic = payload.get(f"radioTraffic_{INFORM_SUFFIX_BY_BAND[band]}") if band else None
            bad_fcs = self._bad_fcs_since_last(ifname)
            if isinstance(traffic, dict) and bad_fcs is not None:
                traffic["badfcs"] = bad_fcs
            if isinstance(traffic, dict) and band is not None:
                for key, total in self._station_totals(str(radio_name), raw_radio).items():
                    # Add to the interface counter (rxDP), which stays 0 on mt76.
                    traffic[key] = int(traffic.get(key) or 0) + total
            try:
                result = self._runner.run(["iw", "dev", ifname, "survey", "dump"])
            except OSError:
                continue
            if result.returncode != 0:
                continue
            floor = parse_in_use_noise(result.stdout)
            if band is not None and floor is not None:
                noise[band] = floor
            survey = parse_in_use_survey(result.stdout)
            if survey is None:
                continue
            info.update(channel_utilization(self._surveys.get(ifname), survey))
            self._surveys[ifname] = survey
        if noise:
            payload[NOISE_FLOOR_KEY] = [noise.get(band, 0) for band in NOISE_FLOOR_BANDS]
        cpu_temp = self._cpu_temperature()
        if cpu_temp is not None or temperature:
            payload[TEMPERATURE_KEY] = [cpu_temp or 0] + [temperature.get(band, 0) for band in TEMPERATURE_BANDS]


class OpenWrtHostapdClientTelemetry:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        association_times: AssociationTimes | None = None,
        activity: ClientActivity | None = None,
        sys_net: Path = Path("/sys/class/net"),
        user_names: Callable[[str, Iterable[str]], Mapping[str, str]] | None = None,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._user_names = user_names or radius_user_names
        self._association_times = association_times
        self._activity = activity

    def collect(self) -> tuple[WirelessClientState, ...]:
        try:
            result = self._runner.run(["ubus", "call", "network.wireless", "status"])
        except OSError:
            raise ClientReadIncomplete("ubus network.wireless status failed")
        if result.returncode != 0 or not result.stdout.strip():
            raise ClientReadIncomplete("ubus network.wireless status failed")
        try:
            status = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise ClientReadIncomplete("ubus network.wireless status failed")
        if not isinstance(status, Mapping):
            raise ClientReadIncomplete("ubus network.wireless status failed")

        clients: list[WirelessClientState] = []
        interfaces = hostapd_interfaces(status, self._runner)
        if self._association_times is not None:
            self._association_times.watch(
                (interface.ifname for interface in interfaces),
                join_labels(interfaces),
            )
        # Forget a client's join time only when every interface answered;
        # one failed read must not drop the times of clients still connected.
        complete = True
        for interface in interfaces:
            hostapd = self._runner.run(
                ["ubus", "-t", HOSTAPD_UBUS_TIMEOUT, "call", f"hostapd.{interface.ifname}", "get_clients"]
            )
            if hostapd.returncode != 0 or not hostapd.stdout.strip():
                complete = False
                continue
            try:
                hostapd_status = json.loads(hostapd.stdout)
            except json.JSONDecodeError:
                complete = False
                continue
            if not isinstance(hostapd_status, Mapping):
                complete = False
            else:
                states = hostapd_client_states(interface, hostapd_status)
                if states:
                    connected = self._station_connected_seconds(interface.ifname)
                    vlans: dict[str, int] = {}
                    for vlan_id, dump in _client_vlan_dumps(
                        self._runner, self._sys_net, interface.ifname
                    ).items():
                        connected.update(parse_station_connected_seconds(dump))
                        vlans.update((mac, vlan_id) for mac in parse_stations(dump))
                    states = with_connected_seconds(states, connected)
                    states = with_client_vlans(states, vlans)
                    states = with_snr(states, self._channel_noise(interface.ifname))
                    states = with_radius_usernames(
                        states, self._user_names(interface.ifname, [c.mac for c in states])
                    )
                clients.extend(states)
        if self._association_times is not None:
            if complete:
                self._association_times.retain(client.mac for client in clients)
            clients = list(with_association_times(clients, self._association_times.times()))
        if self._activity is not None:
            clients = list(self._activity.apply(clients, complete=complete))
        if not clients and (not complete or not interfaces):
            # A failed read, or one during a Wi-Fi reload with no hostapd
            # interface yet, must not tell the controller every client left.
            raise ClientReadIncomplete("no hostapd interface answered")
        return tuple(sorted(clients, key=lambda client: client.mac))

    def _station_connected_seconds(self, ifname: str) -> dict[str, int]:
        # hostapd's get_clients in OpenWrt's wpad has no connected time; iw has.
        try:
            result = self._runner.run(["iw", "dev", ifname, "station", "dump"])
        except OSError:
            return {}
        if result.returncode != 0:
            return {}
        return parse_station_connected_seconds(result.stdout)

    def _channel_noise(self, ifname: str) -> int | None:
        # hostapd gives no SNR, so it is signal minus the noise floor of the
        # channel in use, as iw reports it.
        try:
            result = self._runner.run(["iw", "dev", ifname, "survey", "dump"])
        except OSError:
            return None
        if result.returncode != 0:
            return None
        return parse_in_use_noise(result.stdout)


_STATION_LINE = re.compile(r"^Station\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\b")
_CONNECTED_LINE = re.compile(r"^\s*connected time:\s*(\d+)\s*seconds?\b")


def parse_station_connected_seconds(text: str) -> dict[str, int]:
    """Connected seconds per station MAC from ``iw dev <if> station dump``."""
    seconds: dict[str, int] = {}
    station: str | None = None
    for line in text.splitlines():
        match = _STATION_LINE.match(line)
        if match:
            station = match.group(1).lower()
            continue
        match = _CONNECTED_LINE.match(line)
        if match and station is not None:
            seconds[station] = int(match.group(1))
    return seconds


def parse_stations(text: str) -> tuple[str, ...]:
    """Station MACs in ``iw dev <if> station dump`` output."""
    return tuple(
        match.group(1).lower() for line in text.splitlines() if (match := _STATION_LINE.match(line))
    )


def _client_vlan_dumps(runner: CommandRunner, sys_net: Path, ifname: str) -> dict[int, str]:
    """``iw station dump`` of each client VLAN interface of an SSID, by VLAN.

    The kernel lists a client on its own VLAN only there, not on the SSID's
    own interface.
    """
    dumps: dict[int, str] = {}
    for path in sorted(sys_net.glob(f"{ifname}.*")):
        vlan_id = client_vlan_of(ifname, path.name)
        if vlan_id is None:
            continue
        try:
            result = runner.run(["iw", "dev", path.name, "station", "dump"])
        except OSError:
            continue
        # hostapd removes the interface when its last client leaves.
        if result.returncode == 0:
            dumps[vlan_id] = result.stdout
    return dumps


_SURVEY_FREQUENCY_LINE = re.compile(r"^\s*frequency:\s*\d+")
_SURVEY_NOISE_LINE = re.compile(r"^\s*noise:\s*(-?\d+)\s*dBm")


def _read_text(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _millidegrees(path: Path) -> int | None:
    """Whole degrees C from a sysfs file in millidegrees; None if unreadable."""
    try:
        value = int(path.read_text().strip())
    except (OSError, ValueError):
        return None
    return round(value / 1000) if value > 0 else None


def parse_in_use_noise(text: str) -> int | None:
    """Noise floor in dBm of the channel marked ``[in use]`` in ``iw survey dump``."""
    in_use = False
    for line in text.splitlines():
        if _SURVEY_FREQUENCY_LINE.match(line):
            in_use = "[in use]" in line
            continue
        match = _SURVEY_NOISE_LINE.match(line)
        if match and in_use:
            return int(match.group(1))
    return None


def with_snr(
    clients: tuple[WirelessClientState, ...], noise: int | None
) -> tuple[WirelessClientState, ...]:
    """Fill in SNR as signal minus noise where hostapd gave none.

    The controller's client health ignores an SNR of 0 or less (Observed,
    controller 6.3.0.112), so only a positive value is set.
    """
    if noise is None:
        return clients
    result = []
    for client in clients:
        if client.snr is None and client.rssi is not None and client.rssi - noise > 0:
            client = replace(client, snr=client.rssi - noise)
        result.append(client)
    return tuple(result)


def with_connected_seconds(
    clients: tuple[WirelessClientState, ...], connected: Mapping[str, int]
) -> tuple[WirelessClientState, ...]:
    return tuple(
        replace(client, connected_seconds=connected[client.mac])
        if client.mac in connected
        else client
        for client in clients
    )


def with_client_vlans(
    clients: tuple[WirelessClientState, ...], vlans: Mapping[str, int]
) -> tuple[WirelessClientState, ...]:
    """Put clients that have their own VLAN on it, over the SSID's VLAN."""
    return tuple(
        replace(client, vlan_id=vlans[client.mac]) if client.mac in vlans else client
        for client in clients
    )


def with_radius_usernames(
    clients: tuple[WirelessClientState, ...], names: Mapping[str, str]
) -> tuple[WirelessClientState, ...]:
    return tuple(
        replace(client, radius_username=names[client.mac]) if client.mac in names else client
        for client in clients
    )


def join_labels(interfaces: Iterable[OpenWrtWirelessInterface]) -> dict[str, InterfaceLabel]:
    """SSID and radio id per interface, for the INFORM ``connRec`` join records."""
    return {
        interface.ifname: InterfaceLabel(interface.ssid, RADIO_ID_BY_BAND[interface.band])
        for interface in interfaces
        if interface.ssid and interface.band in RADIO_ID_BY_BAND
    }


def with_association_times(
    clients: Iterable[WirelessClientState], times: Mapping[str, int]
) -> tuple[WirelessClientState, ...]:
    return tuple(
        replace(client, association_time=times[client.mac]) if client.mac in times else client
        for client in clients
    )


def collect_openwrt_wireless_inform(
    *,
    capabilities: PlatformCapabilities | None = None,
    runner: CommandRunner | None = None,
    telemetry: OpenWrtWirelessTelemetry | None = None,
) -> dict[str, object]:
    """Collect wireless inform keys.

    Pass a long-lived ``telemetry`` so channel utilisation is measured between
    informs instead of since the channel was last switched.
    """
    detected = capabilities or detect_platform_capabilities()
    if detected.platform != "openwrt" or not detected.has_ubus:
        return {}
    return (telemetry or OpenWrtWirelessTelemetry(runner)).collect()


def collect_openwrt_wireless_clients(
    *,
    capabilities: PlatformCapabilities | None = None,
    runner: CommandRunner | None = None,
    association_times: AssociationTimes | None = None,
    activity: ClientActivity | None = None,
) -> tuple[WirelessClientState, ...]:
    detected = capabilities or detect_platform_capabilities()
    if detected.platform != "openwrt" or not detected.has_ubus:
        return ()
    return OpenWrtHostapdClientTelemetry(runner, association_times, activity).collect()


def openwrt_wireless_inform_from_status(
    status: Mapping[str, Any],
    *,
    ssid_ids: Mapping[str, int] | None = None,
) -> dict[str, object]:
    """Map ``ubus call network.wireless status`` to inform keys.

    ``ssid_ids`` maps a wifi-iface uci section to the controller's SSID id.
    """
    ids = ssid_ids or {}
    payload: dict[str, object] = {}
    bands = _radio_bands(status)
    for radio_name, raw_radio in status.items():
        if not isinstance(raw_radio, Mapping):
            continue
        band = bands.get(str(radio_name))
        if band is None:
            continue
        suffix = INFORM_SUFFIX_BY_BAND[band]
        interfaces = _interfaces(raw_radio.get("interfaces"))
        wireless_info = _wireless_info(raw_radio, interfaces, band)
        if wireless_info:
            for key in UTILIZATION_KEYS:
                wireless_info.setdefault(key, 0)
            payload[f"wSettings_{suffix}"] = wireless_info
        ssid_stats = tuple(
            stats
            for interface in interfaces
            if (stats := _ssid_stats(interface, ids)) is not None
        )
        if ssid_stats:
            payload[f"ssidStats_{suffix}"] = list(ssid_stats)
    return payload


def openwrt_wireless_interfaces_from_status(
    status: Mapping[str, Any],
) -> tuple[OpenWrtWirelessInterface, ...]:
    interfaces: list[OpenWrtWirelessInterface] = []
    bands = _radio_bands(status)
    for radio_name, raw_radio in status.items():
        if not isinstance(raw_radio, Mapping):
            continue
        band = bands.get(str(radio_name))
        for interface in _interfaces(raw_radio.get("interfaces")):
            ifname = _interface_ifname(interface)
            if not ifname:
                continue
            config = _mapping(interface.get("config"))
            ssid = interface.get("ssid") or config.get("ssid")
            interfaces.append(
                OpenWrtWirelessInterface(
                    ifname=str(ifname),
                    ssid=str(ssid) if ssid else None,
                    band=band,
                    vlan_id=network_vlan_id(config.get("network")),
                )
            )
    return tuple(interfaces)


def hostapd_interfaces(
    status: Mapping[str, Any],
    runner: CommandRunner,
) -> tuple[OpenWrtWirelessInterface, ...]:
    """netifd's wireless interfaces plus the open twin of each OWE SSID.

    With ``owe_transition`` OpenWrt runs a second, open interface for the
    SSID that netifd does not list (Observed: OpenWrt 25.12.6, ``phy0-ap2``
    next to ``phy0-ap1``). hostapd has a ubus object for it, so it is found by
    listing those and matching the SSID name.
    """
    interfaces = openwrt_wireless_interfaces_from_status(status)
    owe = _owe_transition_interfaces(status)
    if not owe:
        return interfaces
    listed = runner.run(["ubus", "list", "hostapd.*"])
    if listed.returncode != 0:
        return interfaces
    known = {interface.ifname for interface in interfaces}
    extra = [
        name.strip().removeprefix("hostapd.")
        for name in listed.stdout.splitlines()
        if name.strip().startswith("hostapd.") and name.strip().removeprefix("hostapd.") not in known
    ]
    twins: list[OpenWrtWirelessInterface] = []
    for ifname in extra:
        if not _UBUS_OBJECT_SUFFIX.match(ifname):
            continue
        result = runner.run(["ubus", "-t", HOSTAPD_UBUS_TIMEOUT, "call", f"hostapd.{ifname}", "get_status"])
        if result.returncode != 0:
            continue
        try:
            twin_status = json.loads(result.stdout)
        except json.JSONDecodeError:
            continue
        ssid = twin_status.get("ssid") if isinstance(twin_status, Mapping) else None
        matches = [interface for interface in owe if interface.ssid == ssid]
        if len(matches) > 1:
            # The same SSID on several radios: the twin is on the OWE one's phy.
            matches = [interface for interface in matches if _phy_prefix(interface.ifname) == _phy_prefix(ifname)]
        if len(matches) == 1:
            twins.append(replace(matches[0], ifname=ifname))
    return (*interfaces, *twins)


_UBUS_OBJECT_SUFFIX = re.compile(r"^[A-Za-z0-9_.-]+$")


def _phy_prefix(ifname: str) -> str:
    return ifname.rsplit("-", 1)[0]


def _owe_transition_interfaces(status: Mapping[str, Any]) -> tuple[OpenWrtWirelessInterface, ...]:
    owe_ifnames = set()
    for raw_radio in status.values():
        if not isinstance(raw_radio, Mapping):
            continue
        for interface in _interfaces(raw_radio.get("interfaces")):
            config = _mapping(interface.get("config"))
            if config.get("encryption") == "owe" and config.get("owe_transition") in (True, 1, "1", "true"):
                ifname = _interface_ifname(interface)
                if ifname:
                    owe_ifnames.add(str(ifname))
    return tuple(
        interface
        for interface in openwrt_wireless_interfaces_from_status(status)
        if interface.ifname in owe_ifnames and interface.ssid
    )


def hostapd_client_states(
    interface: OpenWrtWirelessInterface,
    hostapd_status: Mapping[str, Any],
) -> tuple[WirelessClientState, ...]:
    raw_clients = hostapd_status.get("clients")
    if not isinstance(raw_clients, Mapping):
        return ()
    clients: list[WirelessClientState] = []
    for raw_mac, raw_client in raw_clients.items():
        if not isinstance(raw_client, Mapping):
            continue
        if raw_client.get("assoc") is False:
            # Disassociated, waiting for hostapd to remove it (for example
            # after Non-Stick removed a client that roamed away).
            continue
        try:
            mac = MacAddress(str(raw_mac)).value
        except ValueError:
            continue
        bytes_info = _mapping(raw_client.get("bytes"))
        packet_info = _mapping(raw_client.get("packets"))
        rate_info = _mapping(raw_client.get("rate"))
        radio = ClientRadioBand(interface.band.value) if interface.band is not None else None
        clients.append(
            WirelessClientState(
                mac=mac,
                ssid=interface.ssid,
                radio=radio,
                # An EAP225 sends 0 for a client without a VLAN.
                vlan_id=interface.vlan_id,
                guest=is_guest_ifname(interface.ifname),
                wifi_mode=wifi_mode(raw_client, radio),
                rssi=_optional_int(raw_client.get("signal"), raw_client.get("rssi")),
                snr=_optional_int(raw_client.get("snr")),
                # Domain names are historical: rx_bytes is serialized as Omada
                # "down"; hostapd tx is AP -> station downlink traffic.
                rx_bytes=_counter(bytes_info, "tx", "tx_bytes"),
                tx_bytes=_counter(bytes_info, "rx", "rx_bytes"),
                rx_packets=_optional_int(packet_info.get("rx"), packet_info.get("rx_packets")),
                tx_packets=_optional_int(packet_info.get("tx"), packet_info.get("tx_packets")),
                # hostapd rates are in units of 10 bit/s; Omada rxR and txR
                # are in kbit/s (Validated: hostapd 120090000 is iw's
                # 1200.9 Mbit/s).
                rx_rate=_kbps(_optional_int(rate_info.get("rx"), raw_client.get("rx_rate"))),
                tx_rate=_kbps(_optional_int(rate_info.get("tx"), raw_client.get("tx_rate"))),
                # aTime (how long the association took, in ms) comes from
                # AssociationTimes; get_clients does not report it.
            )
        )
    return tuple(clients)


def _kbps(hostapd_rate: int | None) -> int | None:
    return None if hostapd_rate is None else hostapd_rate // 100


NET_ROOT = Path("/sys/class/net")

# radioTraffic_* key -> the kernel's interface counter for it.
_RADIO_TRAFFIC_COUNTERS = (
    ("tx", "tx_bytes"),
    ("rx", "rx_bytes"),
    ("txP", "tx_packets"),
    ("rxP", "rx_packets"),
    ("txDP", "tx_dropped"),
    ("rxDP", "rx_dropped"),
    ("txEP", "tx_errors"),
    ("rxEP", "rx_errors"),
)


def _interface_counters(net_root: Path, ifnames: Iterable[str]) -> dict[str, int] | None:
    """The radio's traffic since its AP interfaces came up, summed over them.

    These only grow while an interface is up. The sum over current clients
    drops each time a client leaves, which reads as negative traffic.
    """
    totals = dict.fromkeys((key for key, _name in _RADIO_TRAFFIC_COUNTERS), 0)
    found = False
    for ifname in ifnames:
        if not ifname or "/" in ifname or ifname.startswith("."):
            continue
        statistics = net_root / ifname / "statistics"
        for key, name in _RADIO_TRAFFIC_COUNTERS:
            try:
                totals[key] += max(0, int((statistics / name).read_text().strip()))
            except (OSError, ValueError):
                continue
            found = True
    return totals if found else None


def _augment_with_hostapd_ssid_stats(
    payload: dict[str, object],
    status: Mapping[str, Any],
    runner: CommandRunner,
    net_root: Path = NET_ROOT,
) -> dict[str, object]:
    # An OWE SSID runs on two interfaces (OWE and its open twin): add them up.
    totals: dict[tuple[RadioBand, str], dict[str, object]] = {}
    ifnames_by_suffix: dict[str, list[str]] = {}
    for interface in hostapd_interfaces(status, runner):
        if interface.band is None:
            continue
        ifnames_by_suffix.setdefault(INFORM_SUFFIX_BY_BAND[interface.band], []).append(interface.ifname)
        if not interface.ssid:
            continue
        hostapd = runner.run(
            ["ubus", "-t", HOSTAPD_UBUS_TIMEOUT, "call", f"hostapd.{interface.ifname}", "get_clients"]
        )
        if hostapd.returncode != 0 or not hostapd.stdout.strip():
            continue
        try:
            hostapd_status = json.loads(hostapd.stdout)
        except json.JSONDecodeError:
            continue
        if not isinstance(hostapd_status, Mapping):
            continue
        stats = _hostapd_ssid_stats(interface.ssid, hostapd_status)
        if stats is None:
            continue
        total = totals.setdefault((interface.band, interface.ssid), {"ssid": interface.ssid, "clntNum": 0})
        for key, value in stats.items():
            if key != "ssid":
                total[key] = int(total.get(key, 0)) + int(value)
    stations: dict[str, int] = {}
    counters = {
        suffix: _interface_counters(net_root, ifnames) for suffix, ifnames in ifnames_by_suffix.items()
    }
    for (band, _ssid), stats in totals.items():
        suffix = INFORM_SUFFIX_BY_BAND[band]
        _upsert_ssid_stats(payload, suffix, stats)
        if counters.get(suffix) is None:
            # No interface counters (not Linux, or no sysfs): fall back to
            # the sum over current clients.
            _merge_radio_traffic(payload, suffix, stats)
        stations[suffix] = stations.get(suffix, 0) + int(stats["clntNum"])
    for suffix, values in counters.items():
        if values is None:
            continue
        key = f"radioTraffic_{suffix}"
        raw = payload.get(key)
        traffic = raw if isinstance(raw, dict) else {}
        payload[key] = traffic
        traffic.update(values)
        for required_key in ("txRP", "rxRP"):
            traffic.setdefault(required_key, 0)
    # A radio's client count is the sum over its SSIDs, not the busiest SSID.
    for suffix, count in stations.items():
        _merge_radio_station_count(payload, suffix, count)
    return payload


def _hostapd_ssid_stats(
    ssid: str,
    hostapd_status: Mapping[str, Any],
) -> dict[str, object] | None:
    raw_clients = hostapd_status.get("clients")
    if not isinstance(raw_clients, Mapping):
        return None
    # Skip stations hostapd still lists after they left (assoc false), as the
    # client list does, so clntNum matches the clients sent.
    clients = tuple(
        raw_client
        for raw_client in raw_clients.values()
        if isinstance(raw_client, Mapping) and raw_client.get("assoc") is not False
    )
    stats: dict[str, object] = {"ssid": ssid, "clntNum": len(clients)}
    down = sum(_counter(_mapping(client.get("bytes")), "tx", "tx_bytes") for client in clients)
    up = sum(_counter(_mapping(client.get("bytes")), "rx", "rx_bytes") for client in clients)
    down_packets = sum(
        _counter(_mapping(client.get("packets")), "tx", "tx_packets")
        for client in clients
    )
    up_packets = sum(
        _counter(_mapping(client.get("packets")), "rx", "rx_packets")
        for client in clients
    )
    if down:
        stats["down"] = down
    if up:
        stats["up"] = up
    if down_packets:
        stats["downPkts"] = down_packets
    if up_packets:
        stats["upPkts"] = up_packets
    return stats


def _upsert_ssid_stats(
    payload: dict[str, object],
    suffix: str,
    stats: dict[str, object],
) -> None:
    key = f"ssidStats_{suffix}"
    existing = payload.get(key)
    if isinstance(existing, list):
        for index, item in enumerate(existing):
            if isinstance(item, dict) and item.get("ssid") == stats.get("ssid"):
                merged = dict(item)
                merged.update(stats)
                existing[index] = merged
                return
        existing.append({"id": UNMANAGED_SSID_ID, **stats})
        return
    payload[key] = [{"id": UNMANAGED_SSID_ID, **stats}]


def _merge_radio_station_count(
    payload: dict[str, object],
    suffix: str,
    station_count: int,
) -> None:
    if station_count <= 0:
        return
    key = f"wSettings_{suffix}"
    raw = payload.get(key)
    info = raw if isinstance(raw, dict) else {}
    current = _optional_int(info.get("staNum")) or 0
    if raw is not info:
        payload[key] = info
    info["staNum"] = max(current, station_count)


def _merge_radio_traffic(
    payload: dict[str, object],
    suffix: str,
    ssid_stats: Mapping[str, object],
) -> None:
    key = f"radioTraffic_{suffix}"
    raw = payload.get(key)
    traffic = raw if isinstance(raw, dict) else {}
    if raw is not traffic:
        payload[key] = traffic
    _add_counter(traffic, "tx", ssid_stats.get("down"))
    _add_counter(traffic, "rx", ssid_stats.get("up"))
    _add_counter(traffic, "txP", ssid_stats.get("downPkts"))
    _add_counter(traffic, "rxP", ssid_stats.get("upPkts"))
    for required_key in ("tx", "rx", "txP", "rxP", "txDP", "rxDP", "txEP", "rxEP", "txRP", "rxRP"):
        traffic.setdefault(required_key, 0)


def _wireless_info(
    radio: Mapping[str, Any],
    interfaces: tuple[Mapping[str, Any], ...],
    band: RadioBand,
) -> dict[str, object]:
    config = _mapping(radio.get("config"))
    info: dict[str, object] = {}
    channel = config.get("channel") or radio.get("channel")
    if channel not in (None, ""):
        info["ch"] = _omada_channel(channel)
    band_width = config.get("htmode") or config.get("bandwidth") or radio.get("htmode")
    if band_width not in (None, ""):
        info["bw"] = str(band_width)
    radio_mode = _omada_radio_mode(band, str(band_width or ""))
    if radio_mode is not None:
        info["rdMode"] = radio_mode
    tx_power = _omada_tx_power(config.get("txpower") or radio.get("txpower"))
    if tx_power is not None:
        info["txPower"] = tx_power
    station_total = sum(_station_count(interface) for interface in interfaces)
    if station_total:
        info["staNum"] = station_total
    return info


def _omada_channel(value: object) -> str:
    """Omada parses ``wSettings_*.ch`` as an integer; Auto is reported as 0.

    OpenWrt uses ``channel='auto'`` for ACS, and sending "auto" makes the
    controller's inform handler throw NumberFormatException on every inform.
    """
    text = str(value).strip()
    return text if text.isdigit() else "0"


def _omada_tx_power(value: object) -> str | None:
    """Format OpenWrt ``txpower`` (dBm) the way Omada's WLAN inform decoder expects.

    Controller 6.2.14.11 and 6.3.0.111 parse ``wSettings_*.txPower`` by cutting the
    string at its unit suffix; a bare number such as ``"20"`` raises
    StringIndexOutOfBoundsException in ApWlanInformDecoder, the inform is dropped and
    the device flips to "Heartbeat Missed". ``"20dBm"`` is accepted (validated in lab).
    """
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.lower().endswith("dbm"):
        text = text[:-3].strip()
    try:
        dbm = int(float(text))
    except ValueError:
        return None
    return f"{dbm}dBm"


def _interface_address(ifname: object, sys_net: Path = Path("/sys/class/net")) -> str | None:
    """The MAC address of a network interface, from sysfs."""
    if not isinstance(ifname, str) or not ifname or "/" in ifname:
        return None
    try:
        return (sys_net / ifname / "address").read_text().strip() or None
    except OSError:
        return None


def _ssid_stats(
    interface: Mapping[str, Any],
    ssid_ids: Mapping[str, int],
    sys_net: Path = Path("/sys/class/net"),
) -> dict[str, object] | None:
    config = _mapping(interface.get("config"))
    ssid = config.get("ssid") or interface.get("ssid")
    if not ssid:
        return None
    stats: dict[str, object] = {
        "id": ssid_ids.get(str(interface.get("section") or ""), UNMANAGED_SSID_ID),
        "ssid": str(ssid),
        "clntNum": _station_count(interface),
    }
    # netifd reports a BSSID only when macaddr is set in UCI; an EAP always
    # sends one, so fall back to the interface's own address.
    bssid = (
        interface.get("bssid")
        or config.get("bssid")
        or config.get("macaddr")
        or _interface_address(interface.get("ifname"), sys_net)
    )
    if bssid:
        try:
            stats["bssid"] = to_omada(str(bssid))
        except ValueError:
            stats["bssid"] = str(bssid)
    counters = _mapping(interface.get("statistics") or interface.get("stats"))
    if counters:
        # Omada names traffic from AP perspective: tx is downlink to the client,
        # rx is uplink from the client.
        _copy_counter(stats, "down", counters, "tx_bytes", "txByte", "tx")
        _copy_counter(stats, "up", counters, "rx_bytes", "rxByte", "rx")
        _copy_counter(stats, "downPkts", counters, "tx_packets", "txPackets", "txP")
        _copy_counter(stats, "upPkts", counters, "rx_packets", "rxPackets", "rxP")
    return stats


def _interfaces(raw: Any) -> tuple[Mapping[str, Any], ...]:
    if isinstance(raw, Mapping):
        values = raw.values()
    elif isinstance(raw, list | tuple):
        values = raw
    else:
        return ()
    return tuple(item for item in values if isinstance(item, Mapping))


def _station_count(interface: Mapping[str, Any]) -> int:
    for key in ("stations", "assoclist", "clients"):
        raw = interface.get(key)
        if isinstance(raw, Mapping | list | tuple):
            return len(raw)
    for key in ("num_sta", "staNum"):
        raw = interface.get(key)
        if raw is not None:
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                return 0
    return 0


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _interface_ifname(interface: Mapping[str, Any]) -> str | None:
    config = _mapping(interface.get("config"))
    for value in (
        interface.get("ifname"),
        interface.get("ifname_current"),
        interface.get("section"),
        config.get("ifname"),
    ):
        if value:
            return str(value)
    return None


def _copy_counter(
    target: dict[str, object],
    target_key: str,
    source: Mapping[str, Any],
    *source_keys: str,
) -> None:
    for key in source_keys:
        value = source.get(key)
        if value is None:
            continue
        try:
            target[target_key] = max(0, int(value))
        except (TypeError, ValueError):
            continue
        return


def _add_counter(target: dict[str, object], target_key: str, value: object) -> None:
    try:
        parsed = max(0, int(value)) if value is not None else 0
    except (TypeError, ValueError):
        parsed = 0
    if parsed or target_key in target:
        target[target_key] = int(target.get(target_key, 0)) + parsed


def _counter(source: Mapping[str, Any], *source_keys: str) -> int:
    return _optional_int(*(source.get(key) for key in source_keys)) or 0


def _optional_int(*values: Any) -> int | None:
    for value in values:
        if value is None or value == "":
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _radio_bands(status: Mapping[str, Any]) -> dict[str, RadioBand]:
    """Radio name -> Omada band, from each radio's ``config.band``.

    Uses the same rule as the UCI adapter, so telemetry reports a radio under
    the band its settings are written for. The radio name is only a fallback
    when no radio has a band (old OpenWrt), and never takes a band another
    radio already has. Once any radio has a band, a radio without one is left
    out, as the UCI adapter refuses settings for it.
    """
    uci_bands = {
        str(name): str(_mapping(radio.get("config")).get("band") or "")
        for name, radio in status.items()
        if isinstance(radio, Mapping)
    }
    bands = {name: band for band, name in assign_radio_bands(uci_bands).items()}
    if bands:
        return bands
    taken: set[RadioBand] = set()
    for name, uci_band in uci_bands.items():
        if uci_band:
            continue
        guess = _band_from_radio_name(name)
        if guess is not None and guess not in taken:
            bands[name] = guess
            taken.add(guess)
    return bands


def _band_from_radio_name(name: str) -> RadioBand | None:
    normalized = name.strip().lower()
    if normalized in {"radio0", "2g", "2g4"}:
        return RadioBand.TWO_G
    if normalized in {"radio1", "5g"}:
        return RadioBand.FIVE_G
    if normalized in {"radio2", "5g2"}:
        return RadioBand.FIVE_G2
    if normalized in {"radio3", "6g"}:
        return RadioBand.SIX_G
    return None


_UCI_SSID_ID = re.compile(
    rf"^wireless\.([A-Za-z0-9_]+)\.{SSID_ID_OPTION}='?(-?\d+)'?$"
)


def parse_uci_ssid_ids(text: str) -> dict[str, int]:
    """Read ``wireless.<section>.openomada_ssid_id`` lines from ``uci show``."""
    ids: dict[str, int] = {}
    for line in text.splitlines():
        match = _UCI_SSID_ID.match(line.strip())
        if match:
            ids[match.group(1)] = int(match.group(2))
    return ids


_SURVEY_FIELDS = {
    "channel active time": "active",
    "channel busy time": "busy",
    "channel receive time": "receive",
    "channel transmit time": "transmit",
}


def parse_in_use_survey(text: str) -> ChannelSurvey | None:
    """Return the ``[in use]`` channel block of ``iw dev <if> survey dump``."""
    values: dict[str, int] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("frequency:"):
            if values is not None:
                break
            if "[in use]" in line:
                match = re.search(r"(\d+)", line)
                values = {"frequency": int(match.group(1)) if match else 0}
            continue
        if values is None or ":" not in line:
            continue
        name, _, rest = line.partition(":")
        field = _SURVEY_FIELDS.get(name.strip())
        match = re.match(r"\s*(\d+)", rest)
        if field and match:
            values[field] = int(match.group(1))
    if values is None or "active" not in values or "busy" not in values:
        return None
    return ChannelSurvey(
        frequency=values["frequency"],
        active=values["active"],
        busy=values["busy"],
        receive=values.get("receive", 0),
        transmit=values.get("transmit", 0),
    )


def channel_utilization(
    previous: ChannelSurvey | None,
    current: ChannelSurvey,
) -> dict[str, int]:
    """Percent of channel time busy/tx/rx/other since ``previous``.

    Counters reset when the radio changes channel; fall back to the cumulative
    values then, and on the first sample.
    """
    base = previous
    if (
        base is None
        or base.frequency != current.frequency
        or current.active <= base.active
        or current.busy < base.busy
    ):
        base = ChannelSurvey(current.frequency, 0, 0, 0, 0)
    active = current.active - base.active
    if active <= 0:
        return dict.fromkeys(UTILIZATION_KEYS, 0)

    def percent(value: int) -> int:
        return max(0, min(100, round(value * 100 / active)))

    busy = current.busy - base.busy
    transmit = max(0, current.transmit - base.transmit)
    receive = max(0, current.receive - base.receive)
    return {
        "busyUti": percent(busy),
        "txUti": percent(transmit),
        "rxUti": percent(receive),
        "interUti": percent(max(0, busy - transmit - receive)),
    }


_IW_CHANNEL = re.compile(r"^\s*channel\s+(\d+)\s+\(\d+ MHz\),\s*width:\s*(\d+)\s*MHz", re.M)


def parse_operating_channel(text: str) -> dict[str, str]:
    """``ch``/``bw`` from ``iw dev <if> info``, e.g. ``channel 149 (5745 MHz), width: 80 MHz``.

    A real EAP reports ``bw`` as ``"80MHz"`` (seen on an EAP650 via the controller).
    """
    match = _IW_CHANNEL.search(text)
    if match is None:
        return {}
    return {"ch": match.group(1), "bw": f"{match.group(2)}MHz"}


_MODE_BY_FAMILY = {
    # The controller UI shows "802.11" + rdMode; a real EAP650 reports
    # "a/n/ac/ax mixed" on 5 GHz.
    (True, "EHT"): "b/g/n/ax/be mixed",
    (True, "HE"): "b/g/n/ax mixed",
    (True, "VHT"): "b/g/n mixed",
    (True, "HT"): "b/g/n mixed",
    (False, "EHT"): "a/n/ac/ax/be mixed",
    (False, "HE"): "a/n/ac/ax mixed",
    (False, "VHT"): "a/n/ac mixed",
    (False, "HT"): "a/n mixed",
}


def _omada_radio_mode(band: RadioBand | None, htmode: str) -> str | None:
    match = re.match(r"^(EHT|HE|VHT|HT)", htmode.upper())
    if band is None or match is None:
        return None
    return _MODE_BY_FAMILY.get((band is RadioBand.TWO_G, match.group(1)))
