"""Platform-independent wireless configuration model."""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping
from ...shared.domain import DomainError, SecretValue

SSID_MAX_BYTES = 32

class InvalidSsid(DomainError):
    pass

@dataclass(frozen=True)
class Ssid:
    value: str
    def __post_init__(self) -> None:
        if len(self.value.encode("utf-8")) > SSID_MAX_BYTES:
            raise InvalidSsid("SSID must fit in 32 UTF-8 bytes")
        # A line break would split the name over two lines of the uci batch
        # and of the hostapd config (Inferred, not tested on a device).
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in self.value):
            raise InvalidSsid("SSID cannot contain control characters")
    def __str__(self) -> str:
        return self.value

class RadioBand(str, Enum):
    TWO_G = "2g"
    FIVE_G = "5g"
    FIVE_G2 = "5g2"
    SIX_G = "6g"

@dataclass(frozen=True)
class RadioChannel:
    """One channel the radio may use under the current regulatory domain."""
    channel: int
    freq: int
    max_power: int | None = None
    radar: bool = False

@dataclass(frozen=True)
class RadioHardware:
    """PHY capabilities observed for one band (e.g. from ``iw list``)."""
    band: RadioBand
    ht40: bool = False
    vht: bool = False
    vht160: bool = False
    he: bool = False
    he160: bool = False
    # Wi-Fi 7 (802.11be) in AP mode, and 320 MHz channels (6 GHz only).
    eht: bool = False
    eht320: bool = False
    streams: int = 1
    channels: tuple[RadioChannel, ...] = ()
    # Radar detection (CAC) works: the regulatory domain names a DFS region.
    # Without one ("DFS-UNSET", e.g. IN in wireless-regdb) hostapd cannot
    # start CAC and disables the radio on any radar channel.
    dfs: bool = False

@dataclass(frozen=True)
class RadioConfig:
    band: RadioBand
    radio_id: int | None = None
    enabled: bool | None = None
    # Omada chanWidth enum code (e.g. 2=20 MHz, 3=40 MHz, 5=80 MHz), not MHz.
    channel_width: int | None = None
    channel: int | None = None  # 0 means Auto
    # Frequencies (MHz) the controller allows Auto channel selection to use.
    channel_range: tuple[int, ...] = ()
    tx_power: int | None = None
    channel_limit: bool | None = None
    wireless_mode: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ClientLimit:
    """An Omada per-radio limit that can be switched off (``enable``)."""
    enabled: bool
    value: int | None = None

@dataclass(frozen=True)
class RadioAdvancedConfig:
    """Per-radio Advanced settings; ``None`` means "not in this SET"."""
    band: RadioBand
    radio_id: int | None = None
    # Maximum Associated Clients (SET ``loadBalance_*``).
    max_clients: ClientLimit | None = None
    # RSSI Threshold in dBm (SET ``rssi_*``).
    rssi_threshold: ClientLimit | None = None
    # Unscheduled Automatic Power Save Delivery (SET ``qosConfig_*``).
    uapsd: bool | None = None
    # OFDMA (SET ``wirelessAdv_*``); OpenWrt has no switch for it.
    ofdma: bool | None = None
    # DTIM Period, 1 to 255 beacons (SET ``wirelessAdv_*``, ``dtimPeriod``).
    dtim_period: int | None = None
    # Beacon interval in ms (``beaconInterval``): enabled when the mode is Custom.
    beacon_interval: ClientLimit | None = None
    # Airtime Fairness (``airtimeFairness``).
    airtime_fairness: bool | None = None
    # Probe Response Threshold in dBm (``probeRespThres``): enabled in Custom mode.
    probe_response_threshold: ClientLimit | None = None

# SSID item ``securityMode`` for WPA-Enterprise (Observed, Controller 6.3.0.112).
SECURITY_WPA_ENTERPRISE = 2


@dataclass(frozen=True)
class RadiusServer:
    """One RADIUS server of an SSID's RADIUS profile."""
    host: str
    port: int
    secret: SecretValue = field(repr=False)
    # RadSec (RADIUS over TLS, ``radSecEnable``). Not supported on OpenWrt.
    radsec: bool = False


@dataclass(frozen=True)
class RadiusProxy:
    """RADIUS Proxy of a RADIUS profile: the AP sends RADIUS to the controller.

    Observed (lab, Controller 6.3.0.112): with Proxy on, ``radiusAuth``,
    ``radiusAccounting`` and ``macAuth`` get ``proxyId`` (the profile's id)
    and ``proxyPort`` (the controller's RADIUS Proxy Server port). The
    controller forwards each request to the server it names.
    """

    proxy_id: str
    port: int


# RADIUS MAC authentication (``macAuth``) MAC address formats (Observed: lab,
# Controller 6.3.0.112, codes 0, 1 and 5; the others follow the UI list
# order, Inferred).
MAC_AUTH_FORMATS = {
    0: "aabbccddeeff",
    1: "aa-bb-cc-dd-ee-ff",
    2: "aa:bb:cc:dd:ee:ff",
    3: "AABBCCDDEEFF",
    4: "AA-BB-CC-DD-EE-FF",
    5: "AA:BB:CC:DD:EE:FF",
}
MAC_AUTH_RADIUS = 0


@dataclass(frozen=True)
class RadiusMacAuth:
    """RADIUS MAC authentication of an SSID (``macAuth``).

    Set in the controller under Network Config > Authentication >
    MAC-Based Authentication, for the SSIDs chosen there (Observed: lab,
    Controller 6.3.0.112). ``authType`` 0 is RADIUS, 1 LDAP. ``macFailOver``
    is "MAC-Based Authentication Fallback": with a portal, a client that fails
    MAC authentication may still try the portal (UI text).
    """

    auth_type: int | None
    servers: tuple[RadiusServer, ...] = field(default=(), repr=False)
    acct_servers: tuple[RadiusServer, ...] = field(default=(), repr=False)
    acct_interim_seconds: int | None = None
    mac_format: int | None = None
    empty_password: bool = False
    fallback: bool = False
    nas_id: str | None = None
    proxy: RadiusProxy | None = None


@dataclass(frozen=True)
class PpskKey:
    """One PPSK entry (``ppsk.psks[]``: ``pwd``, ``mac``, ``vlan``).

    Observed: lab, Controller 6.3.0.112, PPSK without RADIUS. ``mac`` binds
    the key to one client and ``vlan`` puts its clients on that VLAN; both
    are optional.
    """
    key: SecretValue = field(repr=False)
    mac: str | None = None
    vlan: int | None = None


@dataclass(frozen=True)
class WirelessSecurity:
    security_mode: int | None = None
    auth_type: int | None = None
    wpa_version: int | None = None
    wpa_cipher: int | None = None
    psk_version: int | None = None
    psk_cipher: int | None = None
    psk_configured: bool = False
    psk_key: SecretValue | None = field(default=None, repr=False)
    # PPSK without RADIUS (securityMode 4): one entry per key.
    ppsk_keys: tuple[PpskKey, ...] = field(default=(), repr=False)
    # PPSK v3: the ``ppskV3`` profile that holds the keys. The agent fills
    # ppsk_keys from it before the SSID is applied.
    ppsk_profile_id: int | None = None
    # Which keys of that profile were active when they were filled in
    # (``"0,2"``, or ``"none"``). The expiry check compares it with now.
    ppsk_active_keys: str | None = None
    radius_profile_id: str | None = None
    # Raw controller sections. They hold the RADIUS secrets: keep them out of repr.
    radius_auth: Mapping[str, Any] | None = field(default=None, repr=False)
    radius_accounting: Mapping[str, Any] | None = field(default=None, repr=False)
    radius_mac_auth: RadiusMacAuth | None = field(default=None, repr=False)
    # WPA-Enterprise: RADIUS servers, GTK rekey period in seconds (``wpaKeyUpdate``,
    # 0 = off) and the NAS-Identifier (``wpaEntNasid``: mode 0 = MAC address,
    # 1 = device name, 2 = custom text).
    radius_auth_servers: tuple[RadiusServer, ...] = ()
    radius_acct_servers: tuple[RadiusServer, ...] = ()
    group_rekey_seconds: int | None = None
    nas_id_mode: int | None = None
    nas_id: str | None = None
    # Accounting Interim Update period in seconds (``updateInterval`` when
    # ``updateEnable``), or None when off.
    acct_interim_requested: bool = False
    acct_interim_seconds: int | None = None
    # RADIUS CoA (``radiusCoa``): requested, and its secret.
    coa_requested: bool = False
    coa_secret: SecretValue | None = field(default=None, repr=False)
    # RADIUS Proxy through the controller (``proxyId``/``proxyPort``).
    radius_proxy: RadiusProxy | None = None
    pmf_mode: int | None = None
    fast_roaming: bool | None = None
    # 802.11r: mobility domain (4 hex digits) and the 128-bit key the
    # controller sends as keyRrb, used for the FT key holders.
    ft_mobility_domain: str | None = None
    ft_key: SecretValue | None = field(default=None, repr=False)
    # The SSID's raw controller data holds the Wi-Fi key: keep it out of repr.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

@dataclass(frozen=True)
class WirelessDhcpOption82Intent:
    enabled: bool = False
    format: int | None = None
    delimiter: str | None = None
    circuit_id: tuple[int, ...] = ()
    remote_id: tuple[int, ...] = ()
    site_name: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class WirelessVlanIntent:
    """Wireless-context view of an SSID's network attachment."""
    vlan_id: int | None = None
    vlan_pool_ids: tuple[str, ...] = ()
    dynamic_vlan_mode: int | None = None
    dhcp_option82: WirelessDhcpOption82Intent | None = None

@dataclass(frozen=True)
class CaptivePortalIntent:
    """Wireless-context view of captive access for one SSID."""
    enabled: bool = False
    https_redirect: bool | None = None
    hotspot_v2: Mapping[str, Any] | None = None
    # The SSID's raw controller data holds the Wi-Fi key: keep it out of repr.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

# 802.11 Rate Control (Observed: lab, Controller 6.3.0.111). Each SSID item
# carries ``rateCtl`` and ``manageRateCtl``; 0 means off. Bits 0-11 are the
# allowed legacy rates (kb/s, in this order, slowest first), bit 16 turns the
# control on. ``rateCtl`` bit 17 = "Require Clients to Use Rates at or Above
# the Minimum Rate", bit 18 = "Send Beacons at 1 Mbps" on 2.4 GHz and "Send
# Beacons at 6 Mbps" on 5 GHz. ``manageRateCtl`` carries one rate bit: the
# management (basic) rate.
# Bits 3-5 are 6, 9 and 11 Mbps (Validated: lab, 6.3.0.112): with "Disable CCK
# Rates" and a 6 Mbps minimum the controller sends bits 3, 4 and 6-11, and the
# 5 GHz management slider at 6 Mbps sends bit 3. The controller's slider tooltips list the rates in
# the same order (Observed).
RATE_CONTROL_RATES = (1000, 2000, 5500, 6000, 9000, 11000, 12000, 18000, 24000, 36000, 48000, 54000)
RATE_CONTROL_ENABLE = 1 << 16
RATE_CONTROL_REQUIRE = 1 << 17
RATE_CONTROL_BEACON_1M = 1 << 18
_RATE_BITS = (1 << len(RATE_CONTROL_RATES)) - 1
CCK_RATES = frozenset({1000, 2000, 5500, 11000})


@dataclass(frozen=True)
class RateControl:
    """One SSID's 802.11 Rate Control; ``enabled`` False means off."""
    enabled: bool = False
    rates: tuple[int, ...] = ()  # kb/s, ascending
    require_minimum: bool = False
    beacon_1mbps: bool = False
    management_rate: int | None = None  # kb/s
    # Bits the agent does not know (Unknown); a non-zero value is refused.
    unknown_bits: int = 0

    @classmethod
    def from_codes(cls, rate_ctl: int, manage_rate_ctl: int = 0) -> "RateControl":
        known = _RATE_BITS | RATE_CONTROL_ENABLE | RATE_CONTROL_REQUIRE | RATE_CONTROL_BEACON_1M
        unknown = (rate_ctl & ~known) | (manage_rate_ctl & ~(_RATE_BITS | RATE_CONTROL_ENABLE))
        management = _rates(manage_rate_ctl) if manage_rate_ctl & RATE_CONTROL_ENABLE else ()
        return cls(
            enabled=bool(rate_ctl & RATE_CONTROL_ENABLE),
            rates=_rates(rate_ctl),
            require_minimum=bool(rate_ctl & RATE_CONTROL_REQUIRE),
            beacon_1mbps=bool(rate_ctl & RATE_CONTROL_BEACON_1M),
            management_rate=management[0] if management else None,
            unknown_bits=unknown,
        )


    def to_codes(self) -> tuple[int, int]:
        """``(rateCtl, manageRateCtl)`` for this control, as ``from_codes`` reads them.

        Codes ``from_codes`` normalizes (more than one management rate bit)
        come back normalized.
        """
        rate_ctl = _rate_bits(self.rates)
        if self.enabled:
            rate_ctl |= RATE_CONTROL_ENABLE
        if self.require_minimum:
            rate_ctl |= RATE_CONTROL_REQUIRE
        if self.beacon_1mbps:
            rate_ctl |= RATE_CONTROL_BEACON_1M
        manage = 0
        if self.management_rate is not None:
            manage = _rate_bits((self.management_rate,)) | RATE_CONTROL_ENABLE
        return rate_ctl, manage


def _rate_bits(rates: tuple[int, ...]) -> int:
    return sum(1 << RATE_CONTROL_RATES.index(rate) for rate in set(rates) if rate in RATE_CONTROL_RATES)


def _rates(code: int) -> tuple[int, ...]:
    return tuple(sorted(rate for bit, rate in enumerate(RATE_CONTROL_RATES) if code >> bit & 1))


@dataclass(frozen=True)
class WirelessNetwork:
    band: RadioBand
    radio_id: int | None
    ssid_id: int | None
    index: int | None
    operation: int | None
    name: str
    broadcast: bool | None
    client_isolation: bool | None
    vlan: WirelessVlanIntent
    security: WirelessSecurity
    portal: CaptivePortalIntent
    # SSID "Load Balance" (SET ``loadBalance``): 802.11k/v client steering.
    load_balance: bool | None = None
    # 802.11 Rate Control (SET ``rateCtl`` / ``manageRateCtl``).
    rate_control: RateControl | None = None
    # Multicast/Broadcast Management (SSID item ``multiCast``).
    multicast: "MulticastSettings | None" = None
    # Conditional SSID Broadcast Control (SSID item ``ssidCondCtrl``); None
    # when off.
    condition: "SsidCondition | None" = None
    # Enhanced IoT Connectivity (SSID item ``iotEnhancedEn``).
    iot_enhanced: bool | None = None
    # Prohibit Wi-Fi Sharing (SSID item ``prohibitWifiShare``).
    prohibit_wifi_share: bool | None = None
    # The SSID's raw controller data holds the Wi-Fi key: keep it out of repr.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

# ``multiCast.mode``: which multicast the filter drops (Observed: lab,
# 6.3.0.112: ND alone sent 8, IGMP + mDNS + Others sent 7).
MCAST_FILTER_IGMP = 1
MCAST_FILTER_MDNS = 2
MCAST_FILTER_OTHERS = 4
MCAST_FILTER_ND = 8
MCAST_FILTER_ALL = MCAST_FILTER_IGMP | MCAST_FILTER_MDNS | MCAST_FILTER_OTHERS | MCAST_FILTER_ND


@dataclass(frozen=True)
class MulticastSettings:
    """SSID item ``multiCast``: Multicast/Broadcast Management.

    ``{"multiCastEn", "ipv6CastEn", "chUtil", "arpCastEn", "mode"}`` (Observed:
    lab, 6.3.0.112). The controller sends an AP's own values only when its
    devCap has ``supportMcastMgmt`` 1, and its defaults otherwise.
    """

    ipv4_to_unicast: bool = True
    ipv6_to_unicast: bool = True
    # Convert only while the channel use is below this percent (0 to 100).
    channel_limit: int = 100
    arp_to_unicast: bool = False
    filter_mode: int = 0


# ``ssidCondCtrl.uplinkTrackType`` (Observed: lab, 6.3.0.112, UI choices
# Uplink and Internet).
SSID_TRACK_UPLINK = 0
SSID_TRACK_INTERNET = 1


@dataclass(frozen=True)
class SsidCondition:
    """SSID item ``ssidCondCtrl`` when ``ssidCtrlEnable`` is true.

    The SSID stops broadcasting once the tracked link has been down for
    ``down_delay`` seconds, and comes back once it has been up for
    ``up_delay`` seconds (UI: 10 to 300, default 30).
    """

    track: int = SSID_TRACK_UPLINK
    up_delay: int = 30
    down_delay: int = 30


def validate_ssid_name(name: str) -> str:
    return Ssid(name).value


# MAC filtering (Observed, lab, Controller 6.3.0.111). The controller sends
# changes as rules: ``operation`` 1 = add, 2 = delete, 3 = update. A full sync
# (``configVersion``) resends every rule with operation 1.
MAC_FILTER_ADD = 1
MAC_FILTER_DELETE = 2
MAC_FILTER_UPDATE = 3
MAC_FILTER_OPERATIONS = (MAC_FILTER_ADD, MAC_FILTER_DELETE, MAC_FILTER_UPDATE)
# macFilterAssoc ``action``: 0 = Deny List, 1 = Allow List; ``type`` 0 = MAC
# group. Type 1 links an SSID's multicast filter exception MAC group, with
# no ``action`` (Observed: lab, 6.3.0.112). It is not a client filter, so
# MacFilterState keeps it in ``mcast``.
MAC_FILTER_DENY = 0
MAC_FILTER_ALLOW = 1
MAC_FILTER_TYPE_GROUP = 0
MAC_FILTER_TYPE_MULTICAST = 1
# ``listId`` -1 in a delete means every list on that SSID and band. An add or
# update without a ``listId`` (parsed as -1) means no list on that SSID and band.
MAC_FILTER_ANY_LIST = -1


@dataclass(frozen=True)
class MacFilterListRule:
    """One ``macFilterList`` rule: a MAC group (no ``mac``) or one member."""
    operation: int
    list_id: int
    rule_id: int | None = None
    mac: str | None = None


@dataclass(frozen=True)
class MacFilterAssocRule:
    """One ``macFilterAssoc`` rule: which group filters an SSID on a band."""
    operation: int
    ssid_id: int
    band: int
    list_id: int
    action: int
    type: int = MAC_FILTER_TYPE_GROUP


@dataclass(frozen=True)
class MacFilterChange:
    enabled: bool | None = None
    list_rules: tuple[MacFilterListRule, ...] = ()
    assoc_rules: tuple[MacFilterAssocRule, ...] = ()


@dataclass(frozen=True)
class MacFilterPolicy:
    """What one SSID on one band should enforce."""
    allow: bool
    macs: tuple[str, ...]


@dataclass(frozen=True)
class MacFilterState:
    """The controller's MAC filter setup as the agent last applied it."""
    enabled: bool = False
    # list_id -> {rule_id: mac}
    lists: Mapping[int, Mapping[int, str]] = field(default_factory=dict)
    # (ssid_id, band) -> {list_id: (action, type)}
    assoc: Mapping[tuple[int, int], Mapping[int, tuple[int, int]]] = field(default_factory=dict)
    # (ssid_id, band) -> the multicast filter's exception MAC group
    # (``macFilterAssoc`` rule ``type`` 1). Kept apart from ``assoc``: it is
    # not a client filter.
    mcast: Mapping[tuple[int, int], int] = field(default_factory=dict)

    def apply(self, change: MacFilterChange, *, full_sync: bool) -> "MacFilterState":
        enabled = self.enabled if not full_sync else False
        lists = {} if full_sync else {key: dict(value) for key, value in self.lists.items()}
        assoc = {} if full_sync else {key: dict(value) for key, value in self.assoc.items()}
        mcast = {} if full_sync else dict(self.mcast)
        if change.enabled is not None:
            enabled = change.enabled
        for rule in change.list_rules:
            if rule.rule_id is None:
                # The group itself.
                if rule.operation == MAC_FILTER_DELETE:
                    lists.pop(rule.list_id, None)
                else:
                    lists.setdefault(rule.list_id, {})
                continue
            members = lists.setdefault(rule.list_id, {})
            if rule.operation == MAC_FILTER_DELETE:
                members.pop(rule.rule_id, None)
            elif rule.mac is not None:
                members[rule.rule_id] = rule.mac
        for rule in change.assoc_rules:
            key = (rule.ssid_id, rule.band)
            if rule.type == MAC_FILTER_TYPE_MULTICAST:
                if rule.operation == MAC_FILTER_DELETE or rule.list_id == MAC_FILTER_ANY_LIST:
                    mcast.pop(key, None)
                else:
                    mcast[key] = rule.list_id
                continue
            links = assoc.setdefault(key, {})
            if rule.list_id == MAC_FILTER_ANY_LIST:
                links.clear()
            elif rule.operation == MAC_FILTER_DELETE:
                links.pop(rule.list_id, None)
            else:
                links[rule.list_id] = (rule.action, rule.type)
            if not links:
                assoc.pop(key, None)
        return MacFilterState(enabled=enabled, lists=lists, assoc=assoc, mcast=mcast)

    def policy(self, ssid_id: int | None, band: int) -> MacFilterPolicy | None:
        """The filter for one SSID and band, or None when it has none."""
        if not self.enabled or ssid_id is None:
            return None
        # A link to a group that no longer exists filters nothing; without
        # this a deleted group could leave an empty Allow List that blocks
        # every client.
        links = {
            list_id: action
            for list_id, (action, _) in self.assoc.get((ssid_id, band), {}).items()
            if list_id in self.lists
        }
        if not links:
            return None
        # With any Allow List linked, only allowed MACs may join, so Deny
        # Lists add nothing (Inferred: the controller UI offers one mode per
        # SSID). An Allow List with an empty group blocks every client
        # (Unknown whether a real EAP does the same).
        allow = MAC_FILTER_ALLOW in links.values()
        wanted = MAC_FILTER_ALLOW if allow else MAC_FILTER_DENY
        macs = sorted(
            {
                mac
                for list_id, action in links.items()
                if action == wanted
                for mac in self.lists[list_id].values()
            }
        )
        return MacFilterPolicy(allow=allow, macs=tuple(macs))

    def multicast_exceptions(self, ssid_id: int | None, band: int) -> tuple[str, ...]:
        """MACs whose multicast passes the SSID's multicast filter.

        Not tied to ``enabled``: that switch is for the client MAC filter.
        """
        if ssid_id is None:
            return ()
        list_id = self.mcast.get((ssid_id, band))
        if list_id is None:
            return ()
        return tuple(sorted(set(self.lists.get(list_id, {}).values())))

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe copy, for saving between agent restarts."""
        return {
            "enabled": self.enabled,
            "lists": {str(list_id): {str(rule): mac for rule, mac in members.items()}
                      for list_id, members in self.lists.items()},
            "assoc": [
                {"ssidId": ssid_id, "band": band, "listId": list_id, "action": action, "type": kind}
                for (ssid_id, band), links in self.assoc.items()
                for list_id, (action, kind) in links.items()
            ],
            "mcast": [
                {"ssidId": ssid_id, "band": band, "listId": list_id}
                for (ssid_id, band), list_id in self.mcast.items()
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MacFilterState":
        """Rebuild a state saved by ``to_dict``; raises on a malformed file."""
        lists = {
            int(list_id): {int(rule): str(mac) for rule, mac in members.items()}
            for list_id, members in data.get("lists", {}).items()
        }
        assoc: dict[tuple[int, int], dict[int, tuple[int, int]]] = {}
        for link in data.get("assoc", []):
            key = (int(link["ssidId"]), int(link["band"]))
            assoc.setdefault(key, {})[int(link["listId"])] = (int(link["action"]), int(link["type"]))
        mcast = {
            (int(link["ssidId"]), int(link["band"])): int(link["listId"]) for link in data.get("mcast", [])
        }
        return cls(enabled=bool(data.get("enabled", False)), lists=lists, assoc=assoc, mcast=mcast)


@dataclass(frozen=True)
class RfScanRequest:
    """SET ``rfScan`` from device Statistics -> Channel Scanning.

    ``radio_ids`` is None when the controller names no radio (scan all).
    """

    cmd_id: int | None
    start: bool
    radio_ids: tuple[int, ...] | None = None


@dataclass(frozen=True)
class ChannelDeployRequest:
    """One WLAN Optimization step (SET key ``channelDeploy``).

    ``setChannel`` asks the AP to move a radio to ``channel``; ``scanChannel``
    asks it to scan ``channel`` and report with a SET_NOTIFY that echoes
    ``cmd_id``. A scan of channel 0 follows the last channel of a radio
    (Observed: lab, Controller 6.3.0.112).
    """

    scan: bool
    radio_id: int
    channel: int
    cmd_id: int | None = None
    scan_type: int | None = None
