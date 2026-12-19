"""Parse Omada AP SET_REQUEST bodies into platform-independent domain updates."""
from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .....application.commands import ApplyDeviceConfigurationCommand
from .....contexts.clients.domain import (
    ClientAuthConfig, ClientControlOperation, ClientRateConfig, ClientRateLimit,
)
from .....contexts.device.domain import (
    MAX_UTC_OFFSET_MINUTES, MIN_UTC_OFFSET_MINUTES, TIME_ZONE_BASE, DaylightSaving,
    DeviceCommonConfig, HardwareResetConfig, LedConfig, LldpConfig, NetworkCheckRequest, PacketCaptureRequest, SnmpConfig,
    SystemCommand,
    TimeZoneSetting, TransferChannelRequest, WifiControlLedConfig,
)
from .....contexts.networking.url_filter import UrlFilterChange, UrlFilterRule, UrlFilterRuleChange
from .....contexts.networking.acl import (
    GROUP_KEYS as ACL_GROUP_KEYS_INFO,
    GROUP_TYPES as ACL_GROUP_TYPES,
    OPERATION_ADD as ACL_OPERATION_ADD,
    OPERATION_DELETE as ACL_OPERATION_DELETE,
    TYPE_IPV6_GROUP as ACL_TYPE_IPV6_GROUP,
    TYPE_IPV6_PORT_GROUP as ACL_TYPE_IPV6_PORT_GROUP,
    TYPE_NETWORK as ACL_TYPE_NETWORK,
    TYPE_SSID as ACL_TYPE_SSID,
    AclChange, AclRule, AclRuleChange, AddressGroup, GroupChange, SsidRef,
)
from .....contexts.networking.domain import LanIpSetting, LanIpv6Setting, ManagementVlan, validate_vlan_id
from .....contexts.portal.domain import PortalConfiguration, PortalFreePolicy
from .....contexts.wireless.domain import (
    MAC_FILTER_ANY_LIST, MCAST_FILTER_ALL, MacFilterAssocRule, MacFilterChange, MacFilterListRule, MulticastSettings,
    SsidCondition,
    CaptivePortalIntent, ChannelDeployRequest, ClientLimit, RfScanRequest, RadioAdvancedConfig, RadioBand, RadioConfig, RateControl,
    PpskKey, WirelessDhcpOption82Intent,
    SECURITY_WPA_ENTERPRISE, RadiusMacAuth, RadiusProxy, RadiusServer, WirelessNetwork, WirelessSecurity, WirelessVlanIntent, validate_ssid_name,
)
from .....contexts.wireless.ppsk import PpskExpiry, PpskProfile, PpskProfileChange, PpskProfileKey
from .....contexts.wireless.ssid_rate_limit import PER_CLIENT, WHOLE_SSID, SsidRateLimit, SsidRateLimitChange
from .....contexts.wireless.schedule import (
    ScheduleAssocRule, ScheduleChange, ScheduleListRule, SchedulePeriod,
)
from .....contexts.wireless.steering import (
    BandSteeringMode, BandSteeringSettings, RoamingSettings,
)
from .....shared.domain import SecretValue

AccessPointConfigUpdate = ApplyDeviceConfigurationCommand

log = logging.getLogger("open_omada.ecsp.config")

RADIO_KEYS: dict[str, RadioBand] = {
    "wirelessBasic_2G": RadioBand.TWO_G,
    "wirelessBasic_5G": RadioBand.FIVE_G,
    "wirelessBasic_5G2": RadioBand.FIVE_G2,
    "wirelessBasic_6G": RadioBand.SIX_G,
}

BAND_SUFFIXES: dict[str, RadioBand] = {
    "2G": RadioBand.TWO_G,
    "5G": RadioBand.FIVE_G,
    "5G2": RadioBand.FIVE_G2,
    "6G": RadioBand.SIX_G,
}
# SSID rate limits: one list per band.
SSID_RATE_LIMIT_KEYS = {f"limits_{suffix}": band for suffix, band in BAND_SUFFIXES.items()}
# Per-radio Advanced settings (Controller 6.3.0.111 components lb, rssiFilter,
# qos and wlanAdv): Maximum Associated Clients, RSSI Threshold, U-APSD, OFDMA.
RADIO_ADVANCED_PREFIXES = ("loadBalance_", "rssi_", "qosConfig_", "wirelessAdv_")
RADIO_ADVANCED_KEYS = {
    f"{prefix}{suffix}" for prefix in RADIO_ADVANCED_PREFIXES for suffix in BAND_SUFFIXES
}

SSID_KEYS: dict[str, RadioBand] = {
    "ssid_2G": RadioBand.TWO_G,
    "ssid_5G": RadioBand.FIVE_G,
    "ssid_5G2": RadioBand.FIVE_G2,
    "ssid_6G": RadioBand.SIX_G,
}
# SSID item ``operation`` (Observed: lab, Controller 6.3.0.111 and 6.3.0.112):
# 1 when the SSID is on for this AP or was just added, 3 when it was edited,
# 2 when it was deleted or switched off for this AP only
# (Devices > AP > Config > Wireless > WLANs > Enable). Such an SSID goes to
# ``wlans_off`` instead of ``wlans``, so its section is removed.
SSID_OPERATION_OFF = 2

KNOWN_COMMON_KEYS = {"sequenceId", "configVersion", "configVersionInc"}
# Controller-level defaults that are part of ordinary Omada AP config pushes but
# do not currently require a direct OpenWrt side effect for the supported AP
# runtime to stay correct.
CONTROL_PLANE_PASSIVE_CONFIG_KEYS = {
    # Site Settings save sends {"logoutDomain": "portal.tplink.net"}. The
    # logout domain is read into portal_logout_domain; the rest is passive.
    "controllerSetting",
    "logSetting",
    "ssh",
}

# These AP config domains are accepted as known but currently have no local
# OpenWrt side effect. They should not block the actionable SSID/radio domains
# carried by the same SET_REQUEST.
PASSIVE_CONFIG_KEYS = {
    *CONTROL_PLANE_PASSIVE_CONFIG_KEYS,
    # Rogue AP detection switch and the trusted-AP list: the controller does
    # the classification itself from ``rogueApList``.
    "rogueApGlobal",
    "rogueApSetting",
    # A new site Device Account. adoption_handlers saves it; nothing to apply.
    "userAccount",
}

ACK_ONLY_CONFIG_KEYS: set[str] = set()

# Tools -> Network Check: one SET key per tool.
NETWORK_CHECK_KEYS = ("ping", "traceroute", "dnslookup", "arptable")

# MAC filtering: the global switch, the MAC groups and their SSID links.
MAC_FILTER_KEYS = ("macFilterGlobal", "macFilterList", "macFilterAssoc")

ACL_GROUP_KEYS = tuple(ACL_GROUP_KEYS_INFO)
# EAP ACL: the rules and the address groups they use. The groups arrive in
# every full sync whether the AP reports ``acl`` or not.
ACL_KEYS = ("acl", *ACL_GROUP_KEYS)

# WLAN schedules: the global switch, the time ranges and their SSID links.
SCHEDULE_KEYS = ("schedulerGlobal", "schedulerList", "schedulerAssoc")

KNOWN_CONFIG_KEYS = set(RADIO_KEYS) | set(SSID_KEYS) | RADIO_ADVANCED_KEYS | PASSIVE_CONFIG_KEYS | {
    "clientConfig",
    "clientOperation",
    "clientOperation_cmd",
    "clientRateConfig",
    "lanSetting",
    "lanv6Setting",
    *MAC_FILTER_KEYS,
    *SCHEDULE_KEYS,
    *ACL_KEYS,
    "urlFiltering",
    *SSID_RATE_LIMIT_KEYS,
    "led",
    "managementVlan",
    "portalConfigList",
    "portalFreePolicyConfig",
    "rogueApScan",
    "system",
    "packageCapture",
    "transferChannel",
    "channelDeploy",
    "rfScan",
    "ppskV3",
    "dst",
    "lldp",
    "common",
    "snmp",
    "gpiod",
    "timeSetting",
    "roaming",
    "bandSteering",
    "wifiControlLed",
} | set(NETWORK_CHECK_KEYS)


def parse_set_request(message: Mapping[str, Any]) -> AccessPointConfigUpdate:
    body = message.get("body")
    if not isinstance(body, Mapping):
        raise ValueError("SET_REQUEST body must be a JSON object")
    return parse_config_body(body)


def parse_config_body(body: Mapping[str, Any]) -> AccessPointConfigUpdate:
    radios = []
    wlans = []
    wlan_bands = []

    for key, band in RADIO_KEYS.items():
        raw = body.get(key)
        if raw is not None:
            radios.append(_parse_radio_config(band, raw))

    wlans_off = []
    full_sync = body.get("configVersion") is not None
    for key, band in SSID_KEYS.items():
        raw = body.get(key)
        if raw is not None:
            _log_ssid_items(key, raw, full_sync=full_sync)
            for wlan in _parse_ssid_config(band, raw):
                (wlans_off if wlan.operation == SSID_OPERATION_OFF else wlans).append(wlan)
            wlan_bands.append(band)
        elif full_sync:
            # A full sync leaves out a band's key when no SSID is on there for
            # this AP (Observed: lab, the only SSID switched off for the AP).
            wlan_bands.append(band)

    radio_advanced = _parse_radio_advanced(body)

    management_vlan = None
    raw_management_vlan = body.get("managementVlan")
    if raw_management_vlan is not None:
        management_vlan = _parse_management_vlan(raw_management_vlan)

    portal_free_policy = None
    raw_portal_free_policy = body.get("portalFreePolicyConfig")
    if raw_portal_free_policy is not None:
        portal_free_policy = _parse_portal_free_policy(raw_portal_free_policy)

    portal_configs: tuple[PortalConfiguration, ...] = ()
    raw_portal_configs = body.get("portalConfigList")
    if raw_portal_configs is not None:
        portal_configs = _parse_portal_configs(raw_portal_configs)

    led = None
    raw_led = body.get("led")
    if raw_led is not None:
        led = _parse_led(raw_led)

    wifi_control_led = None
    raw_wifi_control_led = body.get("wifiControlLed")
    if raw_wifi_control_led is not None:
        wifi_control_led = _parse_wifi_control_led(raw_wifi_control_led)

    client_configs: tuple[ClientAuthConfig, ...] = ()
    raw_client_config = body.get("clientConfig")
    if raw_client_config is not None:
        client_configs = _parse_client_config(raw_client_config)

    client_operations: list[ClientControlOperation] = []
    for source_key in ("clientOperation", "clientOperation_cmd"):
        raw_client_operation = body.get(source_key)
        if raw_client_operation is not None:
            client_operations.extend(
                _parse_client_operations(raw_client_operation, source_key=source_key)
            )

    client_rate_config = None
    raw_client_rate_config = body.get("clientRateConfig")
    if raw_client_rate_config is not None:
        client_rate_config = _parse_client_rate_config(raw_client_rate_config)

    unhandled = tuple(
        sorted(
            key
            for key in body
            if key not in KNOWN_COMMON_KEYS and key not in KNOWN_CONFIG_KEYS
        )
    )
    return AccessPointConfigUpdate(
        sequence_id=_optional_int(body.get("sequenceId")),
        config_version=_optional_int(body.get("configVersion")),
        config_version_inc=_optional_int(body.get("configVersionInc")),
        radios=tuple(radios),
        wlans=tuple(wlans),
        wlan_bands=tuple(wlan_bands),
        wlan_lists_complete=full_sync,
        wlans_off=tuple(wlans_off),
        management_vlan=management_vlan,
        portal_free_policy=portal_free_policy,
        portal_configs=portal_configs,
        led=led,
        wifi_control_led=wifi_control_led,
        client_configs=client_configs,
        client_operations=tuple(client_operations),
        client_operations_complete=full_sync,
        client_rate_config=client_rate_config,
        rogue_ap_scan=body.get("rogueApScan") is not None,
        system=_parse_system(body.get("system")),
        network_checks=_parse_network_checks(body),
        packet_capture=_parse_packet_capture(body.get("packageCapture")),
        transfer_channel=_parse_transfer_channel(body.get("transferChannel")),
        channel_deploy=_parse_channel_deploy(body.get("channelDeploy")),
        rf_scan=_parse_rf_scan(body.get("rfScan")),
        snmp=_parse_snmp(body.get("snmp")),
        hardware_reset=_parse_gpiod(body.get("gpiod")),
        roaming=_parse_roaming(body.get("roaming")),
        band_steering=_parse_band_steering(body.get("bandSteering")),
        lldp=_parse_lldp(body.get("lldp")),
        common=_parse_common(body.get("common")),
        portal_logout_domain=_parse_logout_domain(body.get("controllerSetting")),
        time_zone=parse_time_zone(body),
        lan_ip=_parse_lan_setting(body.get("lanSetting")),
        lan_ipv6=_parse_lanv6_setting(body.get("lanv6Setting")),
        mac_filter=_parse_mac_filter(body),
        schedule=_parse_schedule(body),
        acl=parse_acl(body, full_sync=full_sync),
        url_filter=parse_url_filter(body, full_sync=full_sync),
        ssid_rate_limits=parse_ssid_rate_limits(body, full_sync=full_sync),
        ppsk_profiles=_parse_ppsk_v3(body.get("ppskV3"), full_sync=full_sync),
        radio_advanced=radio_advanced,
        passive_keys=tuple(sorted(key for key in body if key in PASSIVE_CONFIG_KEYS)),
        ack_only_keys=tuple(sorted(key for key in body if key in ACK_ONLY_CONFIG_KEYS)),
        unhandled_keys=unhandled,
        raw_body=dict(body),
    )



LAN_CONN_TYPES = {0: "static", 1: "dhcp"}


def _parse_lan_setting(raw: Any) -> LanIpSetting | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "lanSetting")
    conn_type = _optional_int(data.get("connType"))
    if conn_type not in LAN_CONN_TYPES:
        # Unknown or missing mode: keep the AP's address as it is.
        return None

    def text(key: str) -> str | None:
        value = data.get(key)
        value = "" if value is None else str(value).strip()
        return value or None

    return LanIpSetting(
        mode=LAN_CONN_TYPES[conn_type],
        ip_address=text("ipAddr"),
        netmask=text("netMask"),
        gateway=text("gateway"),
        dns=tuple(v for v in (text("preferredDNS"), text("alternateDNS")) if v),
        fallback_enabled=bool(_optional_bool(data.get("useFallBack"))),
        fallback_ip=text("fallBackIp"),
        fallback_netmask=text("fallBackMask"),
        fallback_gateway=text("fallbackGateway"),
    )


# lanv6Setting.connType: 0 static, 1 dynamic (Observed: controller 6.3.0.112
# code). dnsMode: 0 from the network, 1 the servers given.
LANV6_CONN_TYPES = {0: "static", 1: "dynamic"}


def _parse_lanv6_setting(raw: Any) -> LanIpv6Setting | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "lanv6Setting")
    enabled = _optional_bool(data.get("ipv6DialEnable"))
    if enabled is None:
        return None
    if not enabled:
        return LanIpv6Setting(enabled=False)
    conn_type = _optional_int(data.get("connType"))
    if conn_type not in LANV6_CONN_TYPES:
        # Unknown mode: keep the AP's IPv6 as it is.
        return None

    def text(key: str) -> str | None:
        value = data.get(key)
        value = "" if value is None else str(value).strip()
        return value or None

    manual_dns = _optional_int(data.get("dnsMode")) == 1
    mode = LANV6_CONN_TYPES[conn_type]
    dns = tuple(v for v in (text("preferredDNS"), text("alternateDNS")) if v)
    return LanIpv6Setting(
        enabled=True,
        mode=mode,
        dns=dns if manual_dns or mode == "static" else (),
        address=text("ipv6Addr") if mode == "static" else None,
        prefix_len=_optional_int(data.get("prefixLen")) if mode == "static" else None,
        gateway=text("gateway") if mode == "static" else None,
    )


# Unix times up to 2106 and a daylight-saving shift of at most 2 hours.
MAX_DST_TIME = 2**32 - 1
MAX_DST_OFFSET = 7200


def parse_time_zone(body: Mapping[str, Any]) -> TimeZoneSetting | None:
    """``timeSetting.timeZone`` (offset + 720) and ``dst``; None if unusable."""
    raw = body.get("timeSetting")
    if not isinstance(raw, Mapping):
        return None
    try:
        code = _optional_int(raw.get("timeZone"))
    except (TypeError, ValueError):
        return None
    if code is None:
        return None
    offset = code - TIME_ZONE_BASE
    if not MIN_UTC_OFFSET_MINUTES <= offset <= MAX_UTC_OFFSET_MINUTES or offset % 15:
        return None
    return TimeZoneSetting(utc_offset_minutes=offset, daylight_saving=_parse_dst(body.get("dst")))


def _parse_dst(raw: Any) -> DaylightSaving | None:
    """``dst``; None if absent, off (all zero) if malformed or out of range."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        return DaylightSaving()
    try:
        dst = DaylightSaving(
            enabled=bool(_optional_bool(raw.get("enable"))),
            start=_optional_int(raw.get("start")) or 0,
            end=_optional_int(raw.get("end")) or 0,
            offset=_optional_int(raw.get("offset")) or 0,
        )
    except (TypeError, ValueError):
        return DaylightSaving()
    if not (0 <= dst.start <= MAX_DST_TIME and 0 <= dst.end <= MAX_DST_TIME and 0 <= dst.offset <= MAX_DST_OFFSET):
        return DaylightSaving()
    return dst


def _parse_lldp(raw: Any) -> LldpConfig | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "lldp")
    return LldpConfig(enabled=bool(_optional_bool(data.get("enable"))))


def _parse_common(raw: Any) -> DeviceCommonConfig | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "common")
    return DeviceCommonConfig(name=_device_name(data.get("name")), country=_optional_int(data.get("country")))


def _device_name(value: Any) -> str | None:
    """``common.name`` is base64 of the UTF-8 name (Observed: home controller,
    6.3.0.112, 2026-12-12). A value that does not decode to printable text is
    kept as it is."""
    name = _optional_str(value)
    if not name:
        return name
    try:
        decoded = base64.b64decode(name, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return name
    return decoded if decoded and decoded.isprintable() else name


def _parse_gpiod(raw: Any) -> HardwareResetConfig | None:
    """``{"disableResetButton": 0 | 1}`` (Inferred name: controller DTO
    ``ApGpiodConfig`` has one field and no ``@JsonProperty``)."""
    if raw is None:
        return None
    data = _require_mapping(raw, "gpiod")
    return HardwareResetConfig(disable_reset_button=bool(_optional_bool(data.get("disableResetButton"))))


def _parse_snmp(raw: Any) -> SnmpConfig | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "snmp")

    def text(key: str) -> str:
        value = data.get(key)
        return "" if value is None else str(value)

    def secret(key: str) -> SecretValue | None:
        value = text(key)
        return SecretValue(value) if value else None

    def number(key: str, default: int) -> int:
        value = _optional_int(data.get(key))
        return default if value is None else value

    return SnmpConfig(
        location=text("location"),
        contact=text("contact"),
        v1v2c_enabled=bool(_optional_bool(data.get("v1v2cEnable"))),
        community=secret("community"),
        v3_enabled=bool(_optional_bool(data.get("v3Enable"))),
        v3_username=text("v3Username"),
        v3_security_level=number("v3SecurityLevel", 1),
        v3_auth_mode=number("v3AuthMode", 1),
        v3_password=secret("v3Password"),
        v3_privacy_mode=number("v3PrivacyMode", 1),
        v3_privacy_password=secret("v3PrivacyPassword"),
    )


def _parse_roaming(raw: Any) -> RoamingSettings | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "roaming")
    # Ping-Pong Suppression also sends ``pingpangParameter`` (15 thresholds).
    # Nothing uses them, so they are not read.

    # A missing key stays None: the controller leaves out empty fields.
    def flag(key: str) -> bool | None:
        return _optional_bool(data.get(key))

    return RoamingSettings(
        non_stick=flag("nonStickRoaming"),
        ping_pong_suppression=flag("nonPingpangRoaming"),
        ai_roaming=flag("aiRoaming"),
        fast_roaming=flag("fastRoaming"),
        dual_band=flag("dualBand"),
        force_disassociation=flag("forceDisassoc"),
    )


def _parse_band_steering(raw: Any) -> BandSteeringSettings | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "bandSteering")
    mode = _optional_int(data.get("mode"))
    if mode is None:
        # bandSteer 1.0 sends ``enable`` and thresholds but no mode; the
        # agent advertises 1.1. Read it as on/off just in case (Observed:
        # lab, 1.0 sends the same body for Prefer and Balance).
        enabled = _optional_bool(data.get("enable"))
        if enabled is None:
            raise ValueError("bandSteering needs mode or enable")
        return BandSteeringSettings(
            BandSteeringMode.PREFER_HIGH_BAND if enabled else BandSteeringMode.DISABLE
        )
    try:
        return BandSteeringSettings(BandSteeringMode(mode))
    except ValueError:
        raise ValueError(f"unknown bandSteering mode {mode}") from None


def _parse_rf_scan(raw: Any) -> RfScanRequest | None:
    """SET ``rfScan``: ``{"cmdId": 1, "startScan": 1}`` (Observed: lab,
    Controller 6.3.0.112), with ``radioIdList`` for rfScan 1.1 (Inferred)."""
    if raw is None:
        return None
    data = _require_mapping(raw, "rfScan")
    radio_ids = data.get("radioIdList")
    if radio_ids is not None:
        if not isinstance(radio_ids, list):
            raise ValueError("rfScan.radioIdList must be a list")
        radio_ids = tuple(int(value) for value in radio_ids)
    return RfScanRequest(
        cmd_id=_optional_int(data.get("cmdId")),
        start=_optional_int(data.get("startScan")) == 1,
        radio_ids=radio_ids,
    )


def _parse_channel_deploy(raw: Any) -> tuple[ChannelDeployRequest, ...]:
    """SET ``channelDeploy``: ``setChannel`` and/or ``scanChannel`` (Observed:
    lab, Controller 6.3.0.112, ``{"scanChannel": {"cmdId": 6, "radioId": 0,
    "channel": 6, "type": 0}}`` and ``{"setChannel": {"radioId": 1,
    "channel": 40}}``)."""
    if raw is None:
        return ()
    data = _require_mapping(raw, "channelDeploy")
    requests = []
    for key, scan in (("setChannel", False), ("scanChannel", True)):
        item = data.get(key)
        if item is None:
            continue
        item = _require_mapping(item, f"channelDeploy.{key}")
        radio_id = _optional_int(item.get("radioId"))
        channel = _optional_int(item.get("channel"))
        scan_type = _optional_int(item.get("type"))
        if scan and scan_type == 1 and radio_id is None and channel is None:
            # Background scan: every radio, every channel (Observed: lab,
            # 6.3.0.112, {"scanChannel": {"cmdId": 1, "type": 1}}).
            radio_id, channel = -1, 0
        if radio_id is None or channel is None:
            raise ValueError(f"channelDeploy.{key} needs radioId and channel")
        requests.append(
            ChannelDeployRequest(
                scan=scan,
                radio_id=radio_id,
                channel=channel,
                cmd_id=_optional_int(item.get("cmdId")),
                scan_type=scan_type,
            )
        )
    return tuple(requests)


def _parse_network_checks(body: Mapping[str, Any]) -> tuple[NetworkCheckRequest, ...]:
    requests = []
    for kind in NETWORK_CHECK_KEYS:
        raw = body.get(kind)
        if raw is None:
            continue
        data = _require_mapping(raw, kind)
        additional = data.get("additional")
        additional = additional if isinstance(additional, Mapping) else {}
        dest = data.get("dest")
        requests.append(
            NetworkCheckRequest(
                kind=kind,
                cmd_id=str(data.get("cmdId") or ""),
                dest=str(dest).strip() if dest not in (None, "") else None,
                count=_optional_int(additional.get("cnt")),
                packet_size=_optional_int(additional.get("pktSize")),
            )
        )
    return tuple(requests)


PACKET_CAPTURE_OPERATIONS = ("start", "stop")


def _parse_packet_capture(raw: Any) -> PacketCaptureRequest | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "packageCapture")
    operation = str(data.get("operation") or "")
    if operation not in PACKET_CAPTURE_OPERATIONS:
        raise ValueError(f"unsupported packageCapture operation {operation!r}")
    info = data.get("captureInfo")
    info = info if isinstance(info, Mapping) else {}
    interface = str(info.get("interface") or "")
    return PacketCaptureRequest(
        operation=operation,
        cmd_id=str(data.get("nid") or ""),
        duration=_optional_int(info.get("duration")),
        total_size=_optional_int(info.get("totalSize")),
        packet_size=_optional_int(info.get("packageSize")),
        interface=interface,
        # Observed: a wired capture sends captureMode and "LAN Port"; a
        # wireless one sends channel and the SSID name.
        wired="captureMode" in info and "channel" not in info,
        radio_id=_optional_int(info.get("channel")),
    )


def _parse_transfer_channel(raw: Any) -> TransferChannelRequest | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "transferChannel")
    port = _optional_int(data.get("port"))
    token = data.get("token")
    if port is None or not 0 < port < 65536:
        raise ValueError("transferChannel has no valid port")
    if not isinstance(token, str) or not token:
        raise ValueError("transferChannel has no token")
    return TransferChannelRequest(port=port, token=token, encrypted=bool(data.get("aesKey")))


def _parse_radio_config(band: RadioBand, raw: Any) -> RadioConfig:
    data = _require_mapping(raw, f"{band.value} radio config")
    return RadioConfig(
        band=band,
        radio_id=_optional_int(data.get("radioId")),
        enabled=_optional_bool(data.get("radioEnable")),
        channel_width=_optional_int(data.get("chanWidth")),
        channel=_optional_int(data.get("channel")),
        channel_range=_frequency_list(data.get("channelRange")),
        tx_power=_optional_int(data.get("txPower")),
        channel_limit=_optional_bool(data.get("channelLimit")),
        wireless_mode=_optional_int(data.get("wirelessMode")),
        raw=dict(data),
    )


def _frequency_list(raw: Any) -> tuple[int, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    values = []
    for item in raw:
        value = _optional_int(item)
        if value is not None and value > 0:
            values.append(value)
    return tuple(values)


def _log_ssid_items(key: str, raw: Any, *, full_sync: bool) -> None:
    """Log each SSID item's index, name, operation and field names.

    Values other than these are never logged: the items carry the Wi-Fi key.
    """
    items = raw.get("ssid") if isinstance(raw, Mapping) else None
    if not isinstance(items, list):
        return
    for item in items:
        if isinstance(item, Mapping):
            log.info(
                "%s SET %s item: index=%s id=%s name=%r operation=%s fields=%s",
                "Full" if full_sync else "Incremental",
                key,
                item.get("index"),
                item.get("id"),
                item.get("ssidName"),
                item.get("operation"),
                ",".join(sorted(str(name) for name in item)),
            )
    if not items:
        log.info("%s SET %s has no SSID items", "Full" if full_sync else "Incremental", key)


def _parse_ssid_config(band: RadioBand, raw: Any) -> tuple[WirelessNetwork, ...]:
    data = _require_mapping(raw, f"{band.value} SSID config")
    radio_id = _optional_int(data.get("radioId"))
    ssid_items = data.get("ssid", ())
    return tuple(
        _parse_ssid_item(band, radio_id, item)
        for item in _iter_ssid_items(ssid_items)
    )


def _parse_multicast(raw: Any) -> MulticastSettings | None:
    data = _optional_mapping(raw)
    if data is None:
        return None
    limit = _optional_int(data.get("chUtil"))
    mode = _optional_int(data.get("mode")) or 0
    if limit is not None and not 0 <= limit <= 100:
        raise ValueError(f"multiCast chUtil {limit} is not 0 to 100")
    if mode & ~MCAST_FILTER_ALL:
        raise ValueError(f"unsupported multiCast mode {mode}")
    return MulticastSettings(
        ipv4_to_unicast=_optional_bool(data.get("multiCastEn")) is not False,
        ipv6_to_unicast=_optional_bool(data.get("ipv6CastEn")) is not False,
        channel_limit=100 if limit is None else limit,
        arp_to_unicast=bool(_optional_bool(data.get("arpCastEn"))),
        filter_mode=mode,
    )


def _parse_ssid_condition(raw: Any) -> SsidCondition | None:
    """``{"ssidCtrlEnable", "uplinkTrackType", "upDelayTime", "downDelayTime"}``.

    Off arrives as ``{"ssidCtrlEnable": false}`` alone (Observed: lab,
    6.3.0.112). The UCI adapter checks the values.
    """
    data = _optional_mapping(raw)
    if data is None or not _optional_bool(data.get("ssidCtrlEnable")):
        return None
    defaults = SsidCondition()
    track = _optional_int(data.get("uplinkTrackType"))
    up = _optional_int(data.get("upDelayTime"))
    down = _optional_int(data.get("downDelayTime"))
    return SsidCondition(
        track=defaults.track if track is None else track,
        up_delay=defaults.up_delay if up is None else up,
        down_delay=defaults.down_delay if down is None else down,
    )


def _parse_ssid_item(
    band: RadioBand,
    radio_id: int | None,
    raw: Any,
) -> WirelessNetwork:
    data = _require_mapping(raw, f"{band.value} SSID item")
    name = validate_ssid_name(str(data.get("ssidName") or ""))
    vlan_id = _optional_vlan_id(data.get("vlanId"))
    fast_transition = data.get("fastTransition")
    return WirelessNetwork(
        band=band,
        radio_id=radio_id,
        ssid_id=_optional_int(data.get("id")),
        index=_optional_int(data.get("index")),
        operation=_optional_int(data.get("operation")),
        name=name,
        broadcast=_optional_bool(data.get("ssidBcast")),
        client_isolation=_optional_bool(data.get("ssidIsolation")),
        load_balance=_optional_bool(data.get("loadBalance")),
        rate_control=_rate_control(data),
        multicast=_parse_multicast(data.get("multiCast")),
        condition=_parse_ssid_condition(data.get("ssidCondCtrl")),
        iot_enhanced=_optional_bool(data.get("iotEnhancedEn")),
        prohibit_wifi_share=_optional_bool(data.get("prohibitWifiShare")),
        vlan=WirelessVlanIntent(
            vlan_id=vlan_id,
            vlan_pool_ids=tuple(str(value) for value in data.get("vlanPoolIds") or ()),
            dynamic_vlan_mode=_optional_int(data.get("dyVlanMode")),
            dhcp_option82=_parse_dhcp_option82(data.get("dhcpOp82")),
        ),
        security=WirelessSecurity(
            security_mode=_optional_int(data.get("securityMode")),
            auth_type=_optional_int(data.get("authType")),
            wpa_version=_optional_int(data.get("wpaVer")),
            wpa_cipher=_optional_int(data.get("wpaCipher")),
            psk_version=_optional_int(data.get("pskVer")),
            psk_cipher=_optional_int(data.get("pskCipher")),
            psk_configured=bool(data.get("pskKey")),
            psk_key=(
                SecretValue(str(data["pskKey"]))
                if data.get("pskKey") is not None
                else None
            ),
            ppsk_keys=_ppsk_keys(data.get("ppsk")),
            ppsk_profile_id=_ppsk_profile_id(data.get("ppsk")),
            radius_profile_id=_optional_str(data.get("wpaRadiusProfileId")),
            radius_auth=_optional_active_mapping(data.get("radiusAuth")),
            radius_accounting=_optional_active_mapping(data.get("radiusAccounting")),
            radius_mac_auth=_radius_mac_auth(data.get("macAuth")),
            radius_auth_servers=_radius_auth_servers(data),
            radius_acct_servers=_radius_servers(_optional_active_mapping(data.get("radiusAccounting"))),
            group_rekey_seconds=_optional_int(data.get("wpaKeyUpdate")),
            nas_id_mode=_nas_id_mode(data.get("wpaEntNasid")),
            nas_id=_nas_id(data.get("wpaEntNasid")),
            acct_interim_requested=_acct_interim_requested(_optional_active_mapping(data.get("radiusAccounting"))),
            acct_interim_seconds=_acct_interim(_optional_active_mapping(data.get("radiusAccounting"))),
            coa_requested=_coa_requested(data.get("radiusCoa")),
            coa_secret=_coa_secret(data.get("radiusCoa")),
            radius_proxy=_radius_proxy(data),
            pmf_mode=_optional_int(data.get("pmfMode")),
            fast_roaming=(
                _optional_bool(fast_transition.get("enable11r"))
                if isinstance(fast_transition, Mapping)
                else None
            ),
            ft_mobility_domain=(
                _optional_str(fast_transition.get("mobilityDomain"))
                if isinstance(fast_transition, Mapping)
                else None
            ),
            ft_key=(
                SecretValue(str(fast_transition["keyRrb"]))
                if isinstance(fast_transition, Mapping) and fast_transition.get("keyRrb")
                else None
            ),
            raw=dict(data),
        ),
        portal=CaptivePortalIntent(
            enabled=bool(data.get("portal")),
            https_redirect=_optional_bool(data.get("httpsRedirectEnable")),
            hotspot_v2=_optional_mapping(data.get("hotspotV2")),
            raw=dict(data),
        ),
        raw=dict(data),
    )


def _parse_dhcp_option82(raw: Any) -> WirelessDhcpOption82Intent | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "DHCP option 82 config")
    return WirelessDhcpOption82Intent(
        enabled=bool(data.get("option82En")),
        format=_optional_int(data.get("option82Format")),
        delimiter=_optional_str(data.get("delimiter")),
        circuit_id=tuple(int(value) for value in data.get("circuitId") or ()),
        remote_id=tuple(int(value) for value in data.get("remoteId") or ()),
        site_name=_optional_str(data.get("siteName")),
        raw=dict(data),
    )


def _parse_radio_advanced(body: Mapping[str, Any]) -> tuple[RadioAdvancedConfig, ...]:
    configs: list[RadioAdvancedConfig] = []
    for suffix, band in BAND_SUFFIXES.items():
        raw = {prefix: body.get(f"{prefix}{suffix}") for prefix in RADIO_ADVANCED_PREFIXES}
        if all(value is None for value in raw.values()):
            continue
        load_balance = _optional_mapping(raw["loadBalance_"]) or {}
        rssi = _optional_mapping(raw["rssi_"]) or {}
        qos = _optional_mapping(raw["qosConfig_"]) or {}
        advanced = _optional_mapping(raw["wirelessAdv_"]) or {}
        radio_id = next(
            (
                _optional_int(section.get("radioId"))
                for section in (load_balance, qos, advanced)
                if section.get("radioId") is not None
            ),
            None,
        )
        configs.append(
            RadioAdvancedConfig(
                band=band,
                radio_id=radio_id,
                max_clients=_client_limit(load_balance, "maxAssocClient"),
                rssi_threshold=_client_limit(rssi, "threshold"),
                uapsd=_optional_bool(qos.get("uapsdEnable")),
                ofdma=_optional_bool(advanced.get("ofdma")),
                dtim_period=_optional_int(advanced.get("dtimPeriod")),
                beacon_interval=_beacon_interval(advanced),
                airtime_fairness=_optional_bool(advanced.get("airtimeFairness")),
                probe_response_threshold=_probe_response_threshold(advanced),
            )
        )
    return tuple(configs)


def _beacon_interval(advanced: Mapping[str, Any]) -> ClientLimit | None:
    """Custom beacon interval: ``beaconIntvMode`` 1 is Custom, 0 is Auto."""
    mode = _optional_int(advanced.get("beaconIntvMode"))
    if mode is None:
        return None
    return ClientLimit(enabled=mode == 1, value=_optional_int(advanced.get("beaconInterval")))


def _probe_response_threshold(advanced: Mapping[str, Any]) -> ClientLimit | None:
    """Probe Response Threshold: ``probeRespMode`` 0 off, 1 Auto, 2 Custom (dBm)."""
    mode = _optional_int(advanced.get("probeRespMode"))
    if mode is None:
        return None
    return ClientLimit(enabled=mode == 2, value=_optional_int(advanced.get("probeRespThres")))


def _client_limit(data: Mapping[str, Any], value_key: str) -> ClientLimit | None:
    if "enable" not in data:
        return None
    enabled = bool(_optional_bool(data.get("enable")))
    return ClientLimit(enabled=enabled, value=_optional_int(data.get(value_key)))


def _parse_management_vlan(raw: Any) -> ManagementVlan:
    data = _require_mapping(raw, "management VLAN config")
    enabled = _enabled_string(data.get("managementVlanEnable"))
    vlan_id = _optional_vlan_id(data.get("managementVlanId"))
    return ManagementVlan(enabled=enabled, vlan_id=vlan_id, raw=dict(data))


def _parse_portal_free_policy(raw: Any) -> PortalFreePolicy:
    data = _require_mapping(raw, "portal free policy config")
    return PortalFreePolicy(
        layer2_rules=tuple(
            _require_mapping(item, "portal free policy item")
            for item in data.get("portalFreePolicy") or ()
        ),
        url_rules=tuple(
            _require_mapping(item, "portal URL free policy item")
            for item in data.get("urlPortalFreePolicy") or ()
        ),
        raw=dict(data),
    )


def _parse_portal_configs(raw: Any) -> tuple[PortalConfiguration, ...]:
    return tuple(
        _parse_portal_config_item(item)
        for item in _iter_items(raw, "portalConfigList")
    )


def _parse_portal_config_item(raw: Any) -> PortalConfiguration:
    data = _require_mapping(raw, "portalConfigList item")
    return PortalConfiguration(
        auth_type=_optional_int(data.get("authType")),
        auth_timeout=_optional_int(data.get("authTimeout")),
        portal_day=_optional_int(data.get("portalDay")),
        portal_hour=_optional_int(data.get("portalHour")),
        portal_min=_optional_int(data.get("portalMin")),
        https_redirect_enable=_optional_bool(data.get("httpsRedirectEnable")),
        redirect=_optional_bool(data.get("redirect")),
        redirect_url=_optional_str(data.get("redirectUrl")),
        auth_server_type=_optional_int(data.get("authServerType")),
        ext_auth_server=_optional_str(data.get("extAuthServer")),
        external_portal_server=_optional_str(data.get("externalPortalServer")),
        site_id=_optional_str(data.get("siteId")),
        site_name=_optional_str(data.get("siteName") or data.get("site")),
        portal_title=_optional_str(data.get("portalTitle")),
        portal_accept=_optional_bool(data.get("portalAccept")),
        ssid_list=tuple(str(value) for value in data.get("ssidList") or ()),
        raw=_redact_portal_config(data),
    )


def _redact_portal_config(data: Mapping[str, Any]) -> dict[str, Any]:
    redacted = dict(data)
    for key in ("password", "radiusPassword"):
        if key in redacted:
            redacted[key] = "***"
    return redacted


def _parse_led(raw: Any) -> LedConfig:
    data = _require_mapping(raw, "LED config")
    return LedConfig(
        enabled=_optional_enabled(data.get("enable")),
        locate=_optional_bool(data.get("locate")),
        raw=dict(data),
    )


def _parse_wifi_control_led(raw: Any) -> WifiControlLedConfig:
    data = _require_mapping(raw, "WiFi control LED config")
    return WifiControlLedConfig(
        enabled=_optional_enabled(data.get("enable")),
        is_pressed=_optional_bool(data.get("isPressed")),
        raw=dict(data),
    )


def _parse_client_config(raw: Any) -> tuple[ClientAuthConfig, ...]:
    return tuple(_parse_client_config_item(item) for item in _iter_items(raw, "clientConfig"))


def _parse_client_config_item(raw: Any) -> ClientAuthConfig:
    data = _require_mapping(raw, "clientConfig item")
    return ClientAuthConfig(
        client_mac=_required_str(data.get("clientMac"), "clientConfig.clientMac"),
        unauthenticated=_optional_bool(data.get("unauth")),
        raw=dict(data),
    )


def _parse_client_operations(
    raw: Any,
    *,
    source_key: str,
) -> tuple[ClientControlOperation, ...]:
    return tuple(
        _parse_client_operation_item(item, source_key=source_key)
        for item in _iter_items(raw, source_key)
    )


def _parse_client_operation_item(
    raw: Any,
    *,
    source_key: str,
) -> ClientControlOperation:
    data = _require_mapping(raw, f"{source_key} item")
    return ClientControlOperation(
        client_mac=_required_str(data.get("clientMac"), f"{source_key}.clientMac"),
        operation=_optional_int(data.get("operation")),
        ssid=_optional_str(data.get("ssid")),
        radio_id=_optional_int(data.get("radioId")),
        vid=_optional_int(data.get("vid")),
        port=_optional_int(data.get("port")),
        wireless=_optional_bool(data.get("wireless")),
        source_key=source_key,
        raw=dict(data),
    )


def _parse_client_rate_config(raw: Any) -> ClientRateConfig:
    data = _require_mapping(raw, "clientRateConfig")
    limits = tuple(
        _parse_client_rate_limit(item)
        for item in _iter_items(data.get("clientRateLimit") or (), "clientRateLimit")
    )
    return ClientRateConfig(
        action=_optional_int(data.get("action")),
        limits=limits,
        raw=dict(data),
    )


def _parse_client_rate_limit(raw: Any) -> ClientRateLimit:
    data = _require_mapping(raw, "clientRateLimit item")
    return ClientRateLimit(
        mac=_required_str(data.get("mac"), "clientRateLimit.mac"),
        down=_optional_int(data.get("down")),
        up=_optional_int(data.get("up")),
        raw=dict(data),
    )


def _iter_ssid_items(raw: Any) -> Iterable[Any]:
    return _iter_items(raw, "SSID list")


def _iter_items(raw: Any, label: str) -> Iterable[Any]:
    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        return (raw,)
    if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes, bytearray)):
        return raw
    raise ValueError(f"{label} must be an object or array")


def _parse_mac_filter(body: Mapping[str, Any]) -> MacFilterChange | None:
    if not any(key in body for key in MAC_FILTER_KEYS):
        return None
    global_raw = _optional_mapping(body.get("macFilterGlobal")) or {}
    list_rules = []
    for item in _mac_filter_rules(body.get("macFilterList"), "macFilterList"):
        list_rules.append(
            MacFilterListRule(
                operation=_required_int(item, "operation", "macFilterList"),
                list_id=_required_int(item, "listId", "macFilterList"),
                rule_id=_optional_int(item.get("ruleId")),
                mac=str(item["mac"]) if item.get("mac") is not None else None,
            )
        )
    assoc_rules = []
    for item in _mac_filter_rules(body.get("macFilterAssoc"), "macFilterAssoc"):
        # ``type`` 1 links the SSID's multicast filter exception group; it has
        # no ``action`` and MacFilterState keeps it apart from client filters.
        # No ``listId`` means no list is linked to the SSID on that band
        # (Observed when an SSID without a MAC filter changes bands).
        list_id = _optional_int(item.get("listId"))
        assoc_rules.append(
            MacFilterAssocRule(
                operation=_required_int(item, "operation", "macFilterAssoc"),
                ssid_id=_required_int(item, "ssidId", "macFilterAssoc"),
                band=_required_int(item, "band", "macFilterAssoc"),
                list_id=MAC_FILTER_ANY_LIST if list_id is None else list_id,
                action=_optional_int(item.get("action")) or 0,
                type=_optional_int(item.get("type")) or 0,
            )
        )
    return MacFilterChange(
        enabled=_optional_bool(global_raw.get("enable")),
        list_rules=tuple(list_rules),
        assoc_rules=tuple(assoc_rules),
    )


def _parse_schedule(body: Mapping[str, Any]) -> ScheduleChange | None:
    if not any(key in body for key in SCHEDULE_KEYS):
        return None
    global_raw = _optional_mapping(body.get("schedulerGlobal")) or {}
    list_rules = []
    for item in _mac_filter_rules(body.get("schedulerList"), "schedulerList"):
        rule_id = _optional_int(item.get("ruleId"))
        period = None
        if rule_id is not None and item.get("type") is not None:
            period = SchedulePeriod(
                type=str(item["type"]),
                day=_optional_int(item.get("day")) or 0,
                start=(_optional_int(item.get("startH")) or 0) * 60 + (_optional_int(item.get("startM")) or 0),
                end=(_optional_int(item.get("endH")) or 0) * 60 + (_optional_int(item.get("endM")) or 0),
            )
        list_rules.append(
            ScheduleListRule(
                operation=_required_int(item, "operation", "schedulerList"),
                profile_id=_required_int(item, "profileId", "schedulerList"),
                rule_id=rule_id,
                period=period,
            )
        )
    assoc_rules = []
    for item in _mac_filter_rules(body.get("schedulerAssoc"), "schedulerAssoc"):
        assoc_rules.append(
            ScheduleAssocRule(
                ssid_id=_required_int(item, "ssidId", "schedulerAssoc"),
                band=_required_int(item, "band", "schedulerAssoc"),
                profile_id=_optional_int(item.get("profileId")),
                action=_optional_int(item.get("action")) or 0,
            )
        )
    return ScheduleChange(
        enabled=_optional_bool(global_raw.get("enable")),
        mode=_optional_int(global_raw.get("mode")),
        list_rules=tuple(list_rules),
        assoc_rules=tuple(assoc_rules),
    )


def _rate_control(data: Mapping[str, Any]) -> RateControl | None:
    """``rateCtl``/``manageRateCtl``; None when absent or not a number (Unknown values are not applied)."""
    try:
        rate_ctl = _optional_int(data.get("rateCtl"))
        manage = _optional_int(data.get("manageRateCtl")) or 0
    except (TypeError, ValueError):
        log.warning("Ignoring 802.11 Rate Control with a non-numeric rateCtl/manageRateCtl")
        return None
    return None if rate_ctl is None else RateControl.from_codes(rate_ctl, manage)


def _mac_filter_rules(raw: Any, label: str) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    rules = _require_mapping(raw, label).get("rule") or []
    if not isinstance(rules, list):
        raise ValueError(f"{label}.rule must be a list")
    return [_require_mapping(item, f"{label} rule") for item in rules]


def _required_int(item: Mapping[str, Any], key: str, label: str) -> int:
    value = _optional_int(item.get(key))
    if value is None:
        raise ValueError(f"{label} rule has no {key}")
    return value


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _optional_mapping(value: Any) -> Mapping[str, Any] | None:
    return dict(value) if isinstance(value, Mapping) else None


def _optional_active_mapping(value: Any) -> Mapping[str, Any] | None:
    data = _optional_mapping(value)
    if not data:
        return None
    for key in ("enable", "enabled", "radiusEnable", "authEnable", "accountingEnable"):
        if key in data and not _optional_bool(data.get(key)):
            return None
    return data


# WPA-Enterprise SSID item (Observed, lab, Controller 6.3.0.112):
# ``radiusAuth`` {"servers": [{"ip", "port", "pwd"}]} from the SSID's RADIUS
# profile, and ``wpaServer``/``wpaPort``/``wpaKey`` repeating its first server.
# ``radiusAccounting`` is {"enable": false} when accounting is off, and has
# the same ``servers`` list as ``radiusAuth`` when on (Observed).


def _radius_servers(section: Mapping[str, Any] | None) -> tuple[RadiusServer, ...]:
    servers = section.get("servers") if section else None
    if not isinstance(servers, list):
        return ()
    parsed = []
    for server in servers:
        if not isinstance(server, Mapping) or not server.get("ip"):
            continue
        port = _optional_int(server.get("port"))
        parsed.append(
            RadiusServer(
                host=str(server["ip"]).strip(),
                port=port if port is not None else 0,
                secret=SecretValue(str(server.get("pwd") or "")),
                radsec=bool(_optional_bool(server.get("radSecEnable"))),
            )
        )
    return tuple(parsed)


# Captured from the RADIUS profile (Observed, lab, Controller 6.3.0.112):
# Interim Update arrives in ``radiusAccounting`` as ``updateEnable`` and
# ``updateInterval``. RADIUS CoA arrives as ``radiusCoa`` {"servers":
# [{"pwd"}]}, and is left out when off. RadSec (``radSecEnable`` per server)
# and RADIUS Proxy (``proxyId``/``proxyPort``) are named from the
# controller's message classes (Inferred: the form needs certificates or the
# controller's proxy server, so they were not captured).
def _acct_interim_requested(section: Mapping[str, Any] | None) -> bool:
    return bool(section and _optional_bool(section.get("updateEnable")))


def _acct_interim(section: Mapping[str, Any] | None) -> int | None:
    if not _acct_interim_requested(section):
        return None
    return _optional_int(section.get("updateInterval"))


def _coa_requested(value: Any) -> bool:
    section = _optional_mapping(value)
    servers = section.get("servers") if section else None
    return isinstance(servers, list) and bool(servers)


def _coa_secret(value: Any) -> SecretValue | None:
    section = _optional_mapping(value)
    servers = section.get("servers") if section else None
    if not isinstance(servers, list):
        return None
    for server in servers:
        if isinstance(server, Mapping) and server.get("pwd"):
            return SecretValue(str(server["pwd"]))
    return None


def _radius_mac_auth(raw: Any) -> RadiusMacAuth | None:
    """``macAuth`` of an SSID, or None when it is off.

    Observed (lab, Controller 6.3.0.112): ``enable``, ``authType``, ``ip``,
    ``port``, ``pwd``, ``radiusServer[{ip, port, pwd}]``, ``acctEnable``,
    ``acctIp``, ``acctPort``, ``acctPwd``, ``radiusAcctServer[...]``,
    ``acctUpdateEnable``, ``acctUpdateInterval`` (s), ``macFmt``, ``emptyPwd``,
    ``macFailOver``, ``requireMessageAuthenticator``, and ``nasId`` when set.
    """
    data = _optional_mapping(raw)
    if not data or not _optional_bool(data.get("enable")):
        return None
    servers = _mac_auth_servers(data.get("radiusServer"), data.get("ip"), data.get("port"), data.get("pwd"), 1812)
    acct: tuple[RadiusServer, ...] = ()
    if _optional_bool(data.get("acctEnable")):
        acct = _mac_auth_servers(
            data.get("radiusAcctServer"), data.get("acctIp"), data.get("acctPort"), data.get("acctPwd"), 1813
        )
    interim = _optional_int(data.get("acctUpdateInterval")) if _optional_bool(data.get("acctUpdateEnable")) else None
    nas_id = data.get("nasId")
    return RadiusMacAuth(
        auth_type=_optional_int(data.get("authType")),
        servers=servers,
        acct_servers=acct,
        acct_interim_seconds=interim if acct else None,
        mac_format=_optional_int(data.get("macFmt")),
        empty_password=bool(_optional_bool(data.get("emptyPwd"))),
        fallback=bool(_optional_bool(data.get("macFailOver"))),
        nas_id=str(nas_id).strip() if isinstance(nas_id, str) and nas_id.strip() else None,
        proxy=_proxy_of(data),
    )


def _mac_auth_servers(listed: Any, ip: Any, port: Any, pwd: Any, default_port: int) -> tuple[RadiusServer, ...]:
    entries = [entry for entry in listed if isinstance(entry, Mapping)] if isinstance(listed, list) else []
    if not entries and ip:
        entries = [{"ip": ip, "port": port, "pwd": pwd}]
    servers = []
    for entry in entries:
        if not entry.get("ip"):
            continue
        parsed_port = _optional_int(entry.get("port"))
        servers.append(
            RadiusServer(
                host=str(entry["ip"]).strip(),
                port=parsed_port if parsed_port is not None else default_port,
                secret=SecretValue(str(entry.get("pwd") or "")),
                radsec=bool(_optional_bool(entry.get("radSecEnable"))),
            )
        )
    return tuple(servers)


def _radius_proxy(data: Mapping[str, Any]) -> RadiusProxy | None:
    """``proxyId`` and ``proxyPort`` of ``radiusAuth`` (or ``radiusAccounting``).

    Observed (lab, Controller 6.3.0.112): both sections carry the same values.
    """
    for key in ("radiusAuth", "radiusAccounting", "radiusCoa"):
        proxy = _proxy_of(_optional_mapping(data.get(key)))
        if proxy is not None:
            return proxy
    return None


def _proxy_of(section: Mapping[str, Any] | None) -> RadiusProxy | None:
    if not section or not (section.get("proxyId") or _optional_int(section.get("proxyPort"))):
        return None
    port = _optional_int(section.get("proxyPort"))
    return RadiusProxy(proxy_id=str(section.get("proxyId") or "").strip(), port=port if port is not None else 0)


def _parse_system(raw: Any) -> SystemCommand | None:
    """``system``: ``action`` and, for a scheduled reboot, ``param.rebootDelay`` (ms)."""
    if not isinstance(raw, Mapping):
        return None
    param = raw.get("param")
    delay = _optional_int(param.get("rebootDelay")) if isinstance(param, Mapping) else None
    return SystemCommand(action=_optional_int(raw.get("action")), reboot_delay_ms=delay)


def _ppsk_keys(raw: Any) -> tuple[PpskKey, ...]:
    """``ppsk.psks`` of a PPSK SSID: ``pwd``, optional ``mac`` and ``vlan``."""
    if not isinstance(raw, Mapping):
        return ()
    keys = []
    for item in raw.get("psks") or ():
        if not isinstance(item, Mapping) or item.get("pwd") is None:
            continue
        keys.append(
            PpskKey(
                key=SecretValue(str(item["pwd"])),
                mac=_optional_str(item.get("mac")) or None,
                vlan=_optional_int(item.get("vlan")) or None,
            )
        )
    return tuple(keys)


def _ppsk_profile_id(raw: Any) -> int | None:
    """``ppsk.psksProfileId``: the ``ppskV3`` profile that holds the keys."""
    if not isinstance(raw, Mapping):
        return None
    return _optional_int(raw.get("psksProfileId"))


def _parse_ppsk_v3(raw: Any, *, full_sync: bool) -> PpskProfileChange | None:
    """SET ``ppskV3`` (see contexts/wireless/ppsk.py for the format).

    A full sync that leaves the key out has no profile for this AP.
    """
    if raw is None:
        return PpskProfileChange(complete=True) if full_sync else None
    data = _require_mapping(raw, "ppskV3")
    items = data.get("ppsks") or []
    if not isinstance(items, list):
        raise ValueError("ppskV3.ppsks must be a list")
    profiles = []
    for item in items:
        if not isinstance(item, Mapping) or _optional_int(item.get("id")) is None:
            log.warning("Skipping a ppskV3 profile without an id")
            continue
        keys = []
        for entry in item.get("psks") or ():
            if not isinstance(entry, Mapping) or entry.get("psk") is None:
                continue
            keys.append(
                PpskProfileKey(
                    key=SecretValue(str(entry["psk"])),
                    mac=_optional_str(entry.get("mac")) or None,
                    vlan=_optional_int(entry.get("vlan")) or None,
                    down_kbps=max(0, _optional_int(entry.get("downLimit")) or 0),
                    up_kbps=max(0, _optional_int(entry.get("upLimit")) or 0),
                    expiry=PpskExpiry.from_dict(entry.get("expiration")),
                )
            )
        profiles.append(
            PpskProfile(
                profile_id=int(item["id"]),
                ssid_id=_optional_int(item.get("ssidId")),
                keys=tuple(keys),
                operation=_optional_int(item.get("operation")),
            )
        )
    return PpskProfileChange(profiles=tuple(profiles), complete=full_sync)


def _radius_auth_servers(data: Mapping[str, Any]) -> tuple[RadiusServer, ...]:
    servers = _radius_servers(_optional_active_mapping(data.get("radiusAuth")))
    if servers or _optional_int(data.get("securityMode")) != SECURITY_WPA_ENTERPRISE or not data.get("wpaServer"):
        return servers
    port = _optional_int(data.get("wpaPort"))
    return (
        RadiusServer(
            host=str(data["wpaServer"]).strip(),
            port=port if port is not None else 1812,
            secret=SecretValue(str(data.get("wpaKey") or "")),
        ),
    )


def _nas_id_mode(value: Any) -> int | None:
    return _optional_int(value.get("mode")) if isinstance(value, Mapping) else None


def _nas_id(value: Any) -> str | None:
    return _optional_str(value.get("nasid")) if isinstance(value, Mapping) else None


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _optional_vlan_id(value: Any) -> int | None:
    vlan_id = _optional_int(value)
    if vlan_id in {None, 0}:
        return None
    return validate_vlan_id(vlan_id)


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _required_str(value: Any, label: str) -> str:
    if value is None or str(value).strip() == "":
        raise ValueError(f"{label} is required")
    return str(value)


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enable", "enabled"}
    return bool(value)


def _optional_enabled(value: Any) -> bool | None:
    if value is None:
        return None
    return _enabled_string(value)


def _enabled_string(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"on", "enable", "enabled", "true", "1", "yes"}
    return bool(value)


def parse_ssid_rate_limits(body: Mapping[str, Any], *, full_sync: bool) -> SsidRateLimitChange | None:
    """``limits_2G``, ``limits_5G``, ... A full sync replaces the saved limits
    even when the keys are missing (Inferred: as for ``acl``)."""
    bands = {}
    for key, band in SSID_RATE_LIMIT_KEYS.items():
        raw = body.get(key)
        if raw is None:
            continue
        if not isinstance(raw, list):
            raise ValueError(f"{key} must be a list")
        items = []
        for item in raw:
            data = _require_mapping(item, key)
            limit_type = _required_int(data, "limitType", key)
            if limit_type not in (PER_CLIENT, WHOLE_SSID):
                raise ValueError(f"{key} limitType {limit_type} is not supported")
            items.append(
                SsidRateLimit(
                    ssid_id=_required_int(data, "id", key),
                    limit_type=limit_type,
                    enabled=bool(data.get("enable")),
                    down_kbps=max(0, _optional_int(data.get("downLimit")) or 0),
                    up_kbps=max(0, _optional_int(data.get("upLimit")) or 0),
                )
            )
        bands[band] = tuple(items)
    if not bands and not full_sync:
        return None
    return SsidRateLimitChange(bands=bands, full=full_sync)


def parse_url_filter(body: Mapping[str, Any], *, full_sync: bool) -> UrlFilterChange | None:
    """``urlFiltering``. A full sync replaces the saved rules even when the
    key is missing (Inferred: as for ``acl``)."""
    raw = body.get("urlFiltering")
    if raw is None:
        return UrlFilterChange(full=True) if full_sync else None
    section = _require_mapping(raw, "urlFiltering")
    rules = []
    for item in _acl_items(section.get("rules"), "urlFiltering.rules"):
        operation = _required_int(item, "operation", "urlFiltering.rules")
        rule_id = _required_int(item, "id", "urlFiltering.rules")
        if operation == ACL_OPERATION_DELETE:
            rules.append(UrlFilterRuleChange(operation, rule_id))
            continue
        sources = tuple(
            (_required_int(ref, "ssidId", "urlFiltering.sources"), _required_int(ref, "radioId", "urlFiltering.sources"))
            for ref in _acl_items(item.get("sources"), "urlFiltering.sources")
        )
        urls = item.get("urls") or []
        if not isinstance(urls, list) or not all(isinstance(url, str) for url in urls):
            raise ValueError("urlFiltering.rules urls must be a list of strings")
        rule = UrlFilterRule(
            rule_id=rule_id,
            index=_optional_int(item.get("index")) or 0,
            policy=_required_int(item, "policy", "urlFiltering.rules"),
            sources=sources,
            urls=tuple(urls),
        )
        rules.append(UrlFilterRuleChange(operation, rule_id, rule))
    return UrlFilterChange(full=full_sync, rules=tuple(rules))


def parse_acl(body: Mapping[str, Any], *, full_sync: bool) -> AclChange | None:
    """``acl`` and the address group keys. A full sync always gives a change:
    the controller leaves a key out when it has nothing to send (Inferred)."""
    if not full_sync and not any(key in body for key in ACL_KEYS):
        return None
    rules: list[AclRuleChange] = []
    rules_complete = False
    raw_acl = body.get("acl")
    if raw_acl is not None:
        acl = _require_mapping(raw_acl, "acl")
        rules_complete = _optional_int(acl.get("action")) == ACL_FULL_LIST
        for item in _acl_items(acl.get("acls"), "acl.acls"):
            rules.append(_parse_acl_rule(item))
    groups: list[GroupChange] = []
    groups_complete: list[int] = []
    for key, (list_key, kind) in ACL_GROUP_KEYS_INFO.items():
        raw = body.get(key)
        if raw is None:
            continue
        # Groups come in every full sync, used or not: a group the agent
        # cannot read must not fail the SET. A rule that uses it is refused
        # later as naming an unknown group.
        try:
            section = _require_mapping(raw, key)
            items = _acl_items(section.get(list_key), f"{key}.{list_key}")
        except ValueError as exc:
            log.warning("Skipping %s: %s", key, exc)
            continue
        if _optional_int(section.get("action")) == ACL_FULL_LIST:
            groups_complete.append(kind)
        for item in items:
            try:
                groups.append(_parse_address_group(item, kind, key))
            except (TypeError, ValueError) as exc:
                log.warning("Skipping %s item: %s", key, exc)
    return AclChange(
        full=full_sync,
        rules_complete=rules_complete,
        rules=tuple(rules),
        groups=tuple(groups),
        groups_complete=tuple(groups_complete),
    )


ACL_FULL_LIST = 1


def _acl_items(raw: Any, label: str) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list")
    return [_require_mapping(item, label) for item in raw]


def _parse_acl_rule(item: Mapping[str, Any]) -> AclRuleChange:
    operation = _required_int(item, "operation", "acl")
    rule_id = _required_int(item, "id", "acl")
    if operation == ACL_OPERATION_DELETE:
        return AclRuleChange(operation=operation, rule_id=rule_id)
    src_type = _required_int(item, "srcType", "acl")
    dst_type = _required_int(item, "dstType", "acl")
    ssids: tuple[SsidRef, ...] = ()
    sources: tuple[Any, ...] = ()
    if src_type == ACL_TYPE_SSID:
        ssids = tuple(
            SsidRef(_required_int(ref, "ssidId", "acl source"), _required_int(ref, "radioId", "acl source"))
            for ref in _acl_items(item.get("source"), "acl source")
        )
    else:
        sources = _acl_values(item.get("source"), src_type)
    rule = AclRule(
        rule_id=rule_id,
        priority=_optional_int(item.get("priority")) or 0,
        policy=_required_int(item, "policy", "acl"),
        services=tuple(int(value) for value in _acl_list(item.get("service"), "acl service")),
        src_type=src_type,
        dst_type=dst_type,
        sources=sources,
        destinations=_acl_values(item.get("destination"), dst_type),
        sources_ipv6=tuple(str(value) for value in _acl_list(item.get("sourceIpv6"), "acl sourceIpv6")),
        destinations_ipv6=tuple(
            str(value) for value in _acl_list(item.get("destinationIpv6"), "acl destinationIpv6")
        ),
        ssids=ssids,
    )
    return AclRuleChange(operation=operation, rule_id=rule_id, rule=rule)


def _acl_list(raw: Any, label: str) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list")
    return raw


def _acl_values(raw: Any, kind: int) -> tuple[Any, ...]:
    """Group ids for group types, subnet strings for the network type."""
    values = _acl_list(raw, "acl source/destination")
    if kind == ACL_TYPE_NETWORK:
        return tuple(str(value) for value in values)
    if kind in ACL_GROUP_TYPES:
        return tuple(int(value) for value in values)
    return tuple(values)


def _parse_address_group(item: Mapping[str, Any], kind: int, label: str) -> GroupChange:
    operation = _optional_int(item.get("operation")) or ACL_OPERATION_ADD
    group_id = _required_int(item, "id", label)
    if operation == ACL_OPERATION_DELETE:
        return GroupChange(operation=operation, kind=kind, group_id=group_id)
    subnet_key = "ipv6Subnets" if kind in (ACL_TYPE_IPV6_GROUP, ACL_TYPE_IPV6_PORT_GROUP) else "ipSubnets"
    ports = []
    for span in _acl_list(item.get("portRanges"), f"{label} portRanges"):
        if not isinstance(span, list) or not span or len(span) > 2:
            raise ValueError(f"{label} has a bad port range")
        first, last = int(span[0]), int(span[-1])
        ports.append((first, last))
    group = AddressGroup(
        kind=kind,
        subnets=tuple(str(value) for value in _acl_list(item.get(subnet_key), f"{label} {subnet_key}")),
        ports=tuple(ports),
        # IPv6 port groups carry portType 0 with portRanges (Observed: lab,
        # 6.3.0.112). Any other type is treated as masks and refused.
        port_masks=bool(item.get("portMasks")) or _optional_int(item.get("portType")) not in (None, 0),
    )
    return GroupChange(operation=operation, kind=kind, group_id=group_id, group=group)


# A host name: labels of letters, digits and hyphens. The domain becomes a
# dnsmasq record, so anything else is ignored.
_HOSTNAME = re.compile(r"(?=.{1,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _parse_logout_domain(raw: Any) -> str | None:
    if not isinstance(raw, Mapping):
        return None
    value = raw.get("logoutDomain")
    if not isinstance(value, str):
        return None
    domain = value.strip().rstrip(".").lower()
    return domain if _HOSTNAME.fullmatch(domain) else None
