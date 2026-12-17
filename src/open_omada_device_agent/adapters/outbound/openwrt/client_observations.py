"""Client tracking helpers fed by real platform observations."""
from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from pathlib import Path

from ....contexts.clients.domain import ClientPortalState, ClientRadioBand, WirelessClientState
from ....shared.domain import MacAddress
from ....util.mac_format import to_omada

log = logging.getLogger("open_omada.clients")


@dataclass(frozen=True)
class DhcpLease:
    expires_at: int
    mac: str
    ipv4: str
    hostname: str | None = None
    client_id: str | None = None


def parse_dnsmasq_leases(text: str) -> tuple[DhcpLease, ...]:
    """IPv4 leases from a dnsmasq lease file.

    Lines that are not an IPv4 lease are skipped: dnsmasq also writes a
    ``duid`` line and DHCPv6 leases (the second field is then an IAID, not
    a MAC), and a read can land while the file is being rewritten.
    """
    leases: list[DhcpLease] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 4:
            continue
        expires, mac, ipv4, hostname = parts[:4]
        client_id = parts[4] if len(parts) > 4 and parts[4] != "*" else None
        try:
            lease = DhcpLease(
                expires_at=int(expires),
                mac=MacAddress(mac).value,
                ipv4=str(ipaddress.IPv4Address(ipv4)),
                hostname=None if hostname == "*" else hostname,
                client_id=client_id,
            )
        except ValueError:
            continue
        leases.append(lease)
    return tuple(leases)


def load_dnsmasq_leases(path: str | Path) -> tuple[DhcpLease, ...]:
    """Leases from the file, or none when it is missing or cannot be read."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if not isinstance(exc, FileNotFoundError):
            log.debug("Could not read DHCP leases from %s: %s", path, exc)
        return ()
    return parse_dnsmasq_leases(text)


def clients_from_dhcp_leases(leases: tuple[DhcpLease, ...]) -> tuple[WirelessClientState, ...]:
    by_mac: dict[str, DhcpLease] = {}
    for lease in leases:
        existing = by_mac.get(lease.mac)
        if existing is None or lease.expires_at >= existing.expires_at:
            by_mac[lease.mac] = lease
    return tuple(
        WirelessClientState(
            mac=lease.mac,
            ipv4=lease.ipv4,
            hostname=lease.hostname,
            portal_state=ClientPortalState.UNKNOWN,
        )
        for lease in sorted(by_mac.values(), key=lambda item: item.mac)
    )


def client_stats_payload(clients: tuple[WirelessClientState, ...]) -> list[dict]:
    payload = []
    for client in clients:
        item: dict[str, object] = {"mac": to_omada(client.mac)}
        if client.ipv4:
            item["ip"] = client.ipv4
        if client.ipv6:
            item["ipv6List"] = list(client.ipv6)
        if client.hostname:
            item["name"] = client.hostname
        if client.ssid:
            item["ssid"] = client.ssid
        if client.radio:
            item["rid"] = _radio_id(client.radio)
        if client.rssi is not None:
            item["rssi"] = client.rssi
        if client.snr is not None:
            item["snr"] = client.snr
        if client.vlan_id is not None:
            # The controller reads the client VLAN from ``vlan``, not ``vid``.
            item["vlan"] = client.vlan_id
        if client.portal_state is not ClientPortalState.UNKNOWN:
            item["portalStatus"] = client.portal_state.value
        item["down"] = client.rx_bytes
        item["up"] = client.tx_bytes
        if client.rx_packets is not None:
            item["rxP"] = client.rx_packets
        if client.tx_packets is not None:
            item["txP"] = client.tx_packets
        if client.rx_rate is not None:
            item["rxR"] = client.rx_rate
        if client.tx_rate is not None:
            item["txR"] = client.tx_rate
        if client.association_time is not None:
            item["aTime"] = client.association_time
        if client.connected_seconds is not None:
            item["time"] = omada_connected_time(client.connected_seconds)
        if client.wifi_mode is not None:
            item["pm"] = client.wifi_mode
        if client.activity is not None:
            item["txT"] = client.activity
        if client.guest is not None:
            # The controller marks the client as a guest when this is 1.
            item["guest"] = 1 if client.guest else 0
        if client.radius_username:
            item["radiusUsername"] = client.radius_username
        payload.append(item)
    return payload


def merge_wireless_client_states(
    *client_groups: tuple[WirelessClientState, ...],
) -> tuple[WirelessClientState, ...]:
    by_mac: dict[str, WirelessClientState] = {}
    for clients in client_groups:
        for client in clients:
            existing = by_mac.get(client.mac)
            by_mac[client.mac] = client if existing is None else _merge_client(existing, client)
    return tuple(by_mac[mac] for mac in sorted(by_mac))


def merge_associated_wireless_client_states(
    associated_clients: tuple[WirelessClientState, ...],
    *metadata_groups: tuple[WirelessClientState, ...],
) -> tuple[WirelessClientState, ...]:
    """Enrich only clients that are currently associated to hostapd.

    DHCP leases and openNDS session tables outlive Wi-Fi association state on
    OpenWrt. Reporting those records directly makes Omada keep disconnected
    clients as active stations, so production inform uses hostapd as the
    source of truth and treats other sources as metadata overlays.
    """
    by_mac: dict[str, WirelessClientState] = {
        client.mac: client for client in associated_clients
    }
    for clients in metadata_groups:
        for client in clients:
            existing = by_mac.get(client.mac)
            if existing is not None:
                by_mac[client.mac] = _merge_client(existing, client)
    return tuple(by_mac[mac] for mac in sorted(by_mac))


def _merge_client(
    base: WirelessClientState,
    overlay: WirelessClientState,
) -> WirelessClientState:
    return WirelessClientState(
        mac=base.mac,
        ipv4=overlay.ipv4 or base.ipv4,
        ipv6=overlay.ipv6 or base.ipv6,
        hostname=overlay.hostname or base.hostname,
        ssid=overlay.ssid or base.ssid,
        radio=overlay.radio or base.radio,
        rssi=overlay.rssi if overlay.rssi is not None else base.rssi,
        snr=overlay.snr if overlay.snr is not None else base.snr,
        vlan_id=overlay.vlan_id if overlay.vlan_id is not None else base.vlan_id,
        portal_state=(
            overlay.portal_state
            if overlay.portal_state is not ClientPortalState.UNKNOWN
            else base.portal_state
        ),
        rx_bytes=overlay.rx_bytes or base.rx_bytes,
        tx_bytes=overlay.tx_bytes or base.tx_bytes,
        rx_packets=(
            overlay.rx_packets if overlay.rx_packets is not None else base.rx_packets
        ),
        tx_packets=(
            overlay.tx_packets if overlay.tx_packets is not None else base.tx_packets
        ),
        rx_rate=overlay.rx_rate if overlay.rx_rate is not None else base.rx_rate,
        tx_rate=overlay.tx_rate if overlay.tx_rate is not None else base.tx_rate,
        association_time=(
            overlay.association_time
            if overlay.association_time is not None
            else base.association_time
        ),
        connected_seconds=(
            overlay.connected_seconds
            if overlay.connected_seconds is not None
            else base.connected_seconds
        ),
        wifi_mode=overlay.wifi_mode if overlay.wifi_mode is not None else base.wifi_mode,
        activity=overlay.activity if overlay.activity is not None else base.activity,
        guest=overlay.guest if overlay.guest is not None else base.guest,
        radius_username=overlay.radius_username or base.radius_username,
    )


def omada_connected_time(seconds: int) -> str:
    """How long a client has been connected, as the controller reads ``time``.

    The controller parses "<days> days <h>:<m>:<s>" and takes the connection
    start as the INFORM time minus this value. Without it the start is the
    INFORM time itself (Observed: controller 6.3.0.112 client code).
    """
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{days} days {hours:02d}:{minutes:02d}:{secs:02d}"


def _radio_id(radio: ClientRadioBand) -> int | str:
    value = radio.value
    return {
        "2g": 0,
        "5g": 1,
        "5g2": 2,
        "6g": 3,
    }.get(value, str(value))
