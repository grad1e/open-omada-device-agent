"""Host/platform capability detection for Omada AP features.

The ECSP component map says what the protocol handler can parse.  This module
answers a different question: what the local host can actually enforce.
"""
from __future__ import annotations

import logging
import os
import platform as platform_module
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import replace

from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import RadioBand
from .iw_phy import DFS_REGIONS, parse_dfs_region, parse_iw_list
from .status_led import StatusLed, find_status_led


LOGGER = logging.getLogger("open_omada.openwrt.capabilities")

CommandExists = Callable[[str], str | None]
CommandOutput = Callable[[tuple[str, ...]], str | None]
CommandSucceeds = Callable[[tuple[str, ...]], bool]

# OpenWrt's ucode script that writes hostapd's per-SSID config.
OPENWRT_AP_UC = "/usr/share/ucode/wifi/ap.uc"

# Exits 0 when a running wpad or hostapd binary was replaced on disk.
# pidof can also return procd's ujail wrapper, so only the wpad and hostapd
# paths count.
STALE_WPAD_PROBE = (
    "sh",
    "-c",
    "for p in $(pidof wpad hostapd); do "
    "readlink /proc/$p/exe | grep -qE '/(wpad|hostapd) [(]deleted[)]$' && exit 0; done; exit 1",
)

# A dry run (``nft -c``) of the kind of table client rate limits load.
BRIDGE_LIMIT_PROBE = (
    "printf 'table bridge openomada_probe {\\n chain c {\\n"
    "  type filter hook prerouting priority -299; policy accept;\\n"
    "  ether saddr 02:00:00:00:00:01 limit rate over 1000 bytes/second drop\\n"
    " }\\n}\\n' | nft -c -f -"
)


def kernel_at_least(release: str, version: tuple[int, int]) -> bool:
    """True when a kernel release such as ``6.12.112`` is ``version`` or newer."""
    match = re.match(r"(\d+)\.(\d+)", release or "")
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= version


def detect_platform_capabilities(
    *,
    env: Mapping[str, str] | None = None,
    command_exists: CommandExists | None = None,
    command_output: CommandOutput | None = None,
    command_succeeds: CommandSucceeds | None = None,
    status_led: Callable[[], StatusLed | None] = find_status_led,
    kernel_release: Callable[[], str] = platform_module.release,
) -> PlatformCapabilities:
    values = env if env is not None else os.environ
    which = command_exists or shutil.which
    succeeds = command_succeeds or _run_command_succeeds

    platform = _platform(values)
    has_uci = which("uci") is not None
    has_ubus = which("ubus") is not None
    has_nft = which("nft") is not None
    has_hostapd = which("hostapd") is not None
    has_dnsmasq = which("dnsmasq") is not None
    has_opennds = which("opennds") is not None and which("ndsctl") is not None
    has_usteer = which("usteerd") is not None
    openwrt = platform == "openwrt" or (platform == "auto" and has_uci and has_ubus)

    raw_bands = values.get("OMADA_RADIO_BANDS", "").strip()
    if not raw_bands and openwrt and has_uci:
        # Unset: the bands of the radios in /etc/config/wireless.
        raw_bands = uci_radio_bands((command_output or _run_command_output)(("uci", "-q", "show", "wireless")) or "")
    radio_bands = _radio_bands(raw_bands or "2g")
    max_ssids = _int(values, "OMADA_MAX_SSIDS", 4)
    wlan_possible = openwrt and has_uci
    # ``hostapd -v<feature>`` exits 0 when the build has it (wpad-basic has
    # SAE and 802.11r; Validated on wpad-basic-mbedtls 2025.08.26).
    hostapd_sae = wlan_possible and has_hostapd and succeeds(("hostapd", "-vsae"))
    hostapd_11r = wlan_possible and has_hostapd and succeeds(("hostapd", "-v11r"))
    # WPA-Enterprise needs hostapd with EAP: full wpad, not wpad-basic
    # (Observed: ``hostapd -veap`` exits 1 on wpad-basic-mbedtls and 0 on
    # wpad-mbedtls 2025.08.26). Suite-B 192 is a separate build option.
    hostapd_eap = wlan_possible and has_hostapd and succeeds(("hostapd", "-veap"))
    # After wpad-basic is swapped for full wpad, the old daemon keeps running
    # until wpad restarts. It rejects the RADIUS options and the whole radio
    # stays down (Observed on OpenWrt 25.12), so treat EAP as missing.
    if hostapd_eap and succeeds(STALE_WPAD_PROBE):
        LOGGER.warning(
            "WPA-Enterprise is off: the running wpad was replaced on disk (a package "
            "swap or upgrade). Run /etc/init.d/wpad restart, then restart the agent."
        )
        hostapd_eap = False
    hostapd_suiteb192 = hostapd_eap and succeeds(("hostapd", "-vsuiteb192"))
    # OWE needs hostapd built with it (``-vowe``; Observed: exit 0 on
    # wpad-basic-mbedtls 2025.08.26) and OpenWrt's ``owe_transition`` option,
    # which builds the open twin of an OWE SSID. OpenWrt 25.12 does that in
    # ap.uc (Observed); older releases are not checked, so they count as
    # without it.
    hostapd_owe = (
        wlan_possible
        and has_hostapd
        and succeeds(("hostapd", "-vowe"))
        and succeeds(("grep", "-q", "owe-transition", OPENWRT_AP_UC))
    )
    # hostapd has no -v feature name for 802.11k/v. RRM (802.11k) is always
    # built in (Validated: wpad-basic-mbedtls accepts ieee80211k). 802.11v
    # needs CONFIG_WNM_AP, which wpad-basic lacks: hostapd then refuses
    # bss_transition and the radio stays down (Observed). Its config key
    # wnm_sleep_mode is only in WNM_AP builds (Inferred: absent from
    # wpad-basic-mbedtls 2025.08.26).
    hostapd_11k = wlan_possible and has_hostapd
    hostapd_path = which("hostapd") if hostapd_11k else None
    hostapd_11v = bool(hostapd_path) and succeeds(("grep", "-q", "wnm_sleep_mode", str(hostapd_path)))
    # Client rate limits load an nftables bridge table matched by MAC only.
    # ``nft -c`` checks it against the kernel without loading it.
    bridge_rate_limits = openwrt and has_nft and succeeds(("sh", "-c", BRIDGE_LIMIT_PROBE))
    iw_output = _iw_list_output(
        openwrt=openwrt,
        command_exists=which,
        command_output=command_output or _run_command_output,
    )
    max_ssids = _cap_max_ssids_by_iw(max_ssids=max_ssids, iw_output=iw_output)
    radio_hardware = tuple(
        hw for hw in parse_iw_list(iw_output or "") if hw.band in radio_bands
    )
    if radio_hardware:
        reg_output = _iw_output(
            ("reg", "get"),
            openwrt=openwrt,
            command_exists=which,
            command_output=command_output or _run_command_output,
        )
        if parse_dfs_region(reg_output or "") in DFS_REGIONS:
            radio_hardware = tuple(replace(hw, dfs=True) for hw in radio_hardware)

    return PlatformCapabilities(
        platform="openwrt" if openwrt else platform,
        has_uci=has_uci,
        has_ubus=has_ubus,
        has_nft=has_nft,
        has_hostapd=has_hostapd,
        has_dnsmasq=has_dnsmasq,
        has_opennds=has_opennds,
        has_usteer=has_usteer,
        radio_bands=radio_bands,
        max_ssids=max(0, max_ssids),
        supports_wlan_config=_feature(values, "OMADA_CAP_WLAN", wlan_possible),
        supports_wpa2_psk=_feature(values, "OMADA_CAP_WPA2_PSK", wlan_possible),
        supports_wpa3_psk=_feature(values, "OMADA_CAP_WPA3_PSK", hostapd_sae),
        supports_owe=_feature(values, "OMADA_CAP_OWE", hostapd_owe),
        supports_80211r=_feature(values, "OMADA_CAP_80211R", hostapd_11r),
        supports_80211k=_feature(values, "OMADA_CAP_80211K", hostapd_11k),
        supports_80211v=_feature(values, "OMADA_CAP_80211V", hostapd_11v),
        supports_wpa_enterprise=_feature(values, "OMADA_CAP_WPA_ENTERPRISE", hostapd_eap),
        supports_radius=_feature(values, "OMADA_CAP_RADIUS", hostapd_eap),
        supports_wpa3_enterprise_192=_feature(values, "OMADA_CAP_WPA3_ENTERPRISE_192", hostapd_suiteb192),
        # RADIUS CoA: hostapd listens per SSID on a local port and the agent
        # relays UDP 3799 to it (coa_relay.py). Two SSIDs on port 3799
        # crashed hostapd (Observed: lab, OpenWrt 25.12.6).
        supports_radius_coa=hostapd_eap and _feature(values, "OMADA_CAP_RADIUS_COA", True),
        # RADIUS MAC authentication: hostapd's macaddr_acl 2, which OpenWrt
        # writes for an open or WPA-Personal SSID with an auth_server
        # (Observed: OpenWrt 25.12 ap.uc iface_ppsk). It needs hostapd's
        # RADIUS client, so hostapd with EAP.
        supports_radius_mac_auth=hostapd_eap and _feature(values, "OMADA_CAP_RADIUS_MAC_AUTH", True),
        # RADIUS Proxy: plain RADIUS to the controller with a TP-Link
        # attribute that hostapd adds (radius_auth_req_attr).
        supports_radius_proxy=hostapd_eap and _feature(values, "OMADA_CAP_RADIUS_PROXY", True),
        # SSID VLAN: a bridge per VLAN on an 802.1Q device on br-lan. OpenWrt
        # kernels have 802.1Q built in (Observed: OpenWrt 25.12).
        supports_ssid_vlan=_feature(values, "OMADA_CAP_SSID_VLAN", openwrt and has_uci),
        # Dynamic VLAN: hostapd puts each RADIUS client on its VLAN, with the
        # same bridges as SSID VLAN. It needs RADIUS, so hostapd with EAP.
        supports_dynamic_vlan=_feature(values, "OMADA_CAP_DYNAMIC_VLAN", openwrt and has_uci and hostapd_eap),
        # VLAN pools: hostapd asks the agent over RADIUS which VLAN a client
        # gets (local_radius.py), so it needs the same hostapd.
        supports_vlan_pool=_feature(values, "OMADA_CAP_VLAN_POOL", openwrt and has_uci and hostapd_eap),
        # PPSK without RADIUS: one OpenWrt wifi-station per key, which OpenWrt
        # writes into hostapd's wpa_psk_file.
        supports_ppsk=_feature(values, "OMADA_CAP_PPSK", openwrt and has_uci),
        # Reboot from the controller (device list Reboot, Reboot Schedule).
        supports_reboot=_feature(values, "OMADA_CAP_REBOOT", openwrt),
        # Forget resets the AP to factory state: open Omada_ SSIDs, DHCP,
        # controller settings removed, then a reboot (factory_reset.py).
        supports_factory_reset=_feature(values, "OMADA_CAP_FACTORY_RESET", openwrt and has_uci),
        # Management VLAN: network.lan moves to the VLAN bridge, with the IP
        # Settings rollback (management_vlan.py, ip_settings.py).
        supports_management_vlan=_feature(values, "OMADA_CAP_MANAGEMENT_VLAN", openwrt and has_uci),
        supports_portal=_feature(values, "OMADA_CAP_PORTAL", openwrt and has_opennds),
        # Guest Log Out: a DNS record, a firewall redirect and a small HTTP
        # listener on the guest network (portal_logout.py).
        supports_portal_logout=_feature(
            values, "OMADA_CAP_PORTAL_LOGOUT", openwrt and has_opennds and has_uci
        ),
        supports_dhcp_tracking=_feature(values, "OMADA_CAP_DHCP_TRACKING", openwrt and has_ubus),
        # DHCP Option 82: an nftables netdev drop plus a packet socket that
        # sends the request on with the option (dhcp_option82.py).
        supports_option82=_feature(values, "OMADA_CAP_OPTION82", openwrt and has_uci and has_nft),
        # Prohibit Wi-Fi Sharing: an nftables netdev egress chain per SSID
        # interface that sets TTL 1, as an EAP does (wifi_sharing.py).
        supports_prohibit_wifi_share=_feature(
            values, "OMADA_CAP_PROHIBIT_WIFI_SHARE", openwrt and has_uci and has_nft and has_ubus
        ),
        supports_led_control=_feature(
            values,
            "OMADA_CAP_LED",
            bool(
                values.get("OMADA_LED_BRIGHTNESS_PATH", "").strip()
                or values.get("OMADA_LED_TRIGGER_PATH", "").strip()
                or (openwrt and status_led() is not None)
            ),
        ),
        supports_client_operations=_feature(
            values,
            "OMADA_CAP_CLIENT_OPERATIONS",
            openwrt and has_ubus,
        ),
        supports_client_rate_limits=_feature(values, "OMADA_CAP_CLIENT_RATE_LIMITS", bridge_rate_limits),
        # ``iw dev <ap> scan ap-force`` works when iw reports the radios.
        supports_rogue_ap_scan=_feature(
            values,
            "OMADA_CAP_ROGUE_AP_SCAN",
            openwrt and bool(radio_hardware),
        ),
        # WLAN Optimization scans one channel at a time with
        # ``iw dev <ap> scan freq <f> ap-force`` and ``iw survey dump``.
        supports_wlan_optimization=_feature(
            values,
            "OMADA_CAP_WLAN_OPTIMIZATION",
            openwrt and bool(radio_hardware),
        ),
        # Statistics -> Channel Scanning: one ``iw dev <ap> scan ap-force``
        # per radio and ``iw survey dump``.
        supports_rf_scan=_feature(
            values,
            "OMADA_CAP_RF_SCAN",
            openwrt and bool(radio_hardware),
        ),
        # Tools -> Network Check runs BusyBox ping/traceroute/nslookup.
        supports_network_check=_feature(values, "OMADA_CAP_NETWORK_CHECK", openwrt),
        # Tools -> Packet Capture runs tcpdump on the SSID's interfaces.
        supports_packet_capture=_feature(
            values,
            "OMADA_CAP_PACKET_CAPTURE",
            openwrt and bool(radio_hardware) and which("tcpdump") is not None,
        ),
        # Config -> General -> Disable Hardware Reset swaps OpenWrt's reset
        # button handler for one that does nothing.
        supports_disable_hardware_reset=_feature(
            values,
            "OMADA_CAP_DISABLE_HARDWARE_RESET",
            openwrt and os.path.exists("/etc/rc.button/reset"),
        ),
        # Config -> Services -> SNMP writes /etc/config/snmpd for net-snmp.
        supports_snmp=_feature(
            values,
            "OMADA_CAP_SNMP",
            openwrt and has_uci and which("snmpd") is not None,
        ),
        # Config -> Services -> LLDP runs lldpd on the LAN ports and reports
        # the neighbours it hears.
        supports_lldp=_feature(
            values,
            "OMADA_CAP_LLDP",
            openwrt and has_uci and which("lldpd") is not None and which("lldpcli") is not None,
        ),
        # The site country from the controller (SET key ``common``) sets the
        # Wi-Fi country of every radio.
        supports_wifi_country=_feature(
            values, "OMADA_CAP_WIFI_COUNTRY", openwrt and has_uci and bool(radio_hardware)
        ),
        # The site time zone from the controller sets OpenWrt's system time zone.
        supports_time_zone=_feature(values, "OMADA_CAP_TIMEZONE", openwrt and has_uci),
        # Device Config -> IP Settings rewrites the LAN address, as on an
        # EAP. A wrong address is rolled back after 3 minutes; otherwise the
        # user resets the AP, as with an EAP.
        supports_ip_settings=_feature(values, "OMADA_CAP_IP_SETTINGS", openwrt and has_uci),
        # Device Config -> IP Settings -> IPv6 adds an IPv6 interface on the
        # LAN bridge (DHCPv6 needs odhcp6c). The IPv4 address is not touched.
        # Guest Network SSIDs: clients are kept off private addresses with
        # an nftables netdev table, as an EAP keeps them off the LAN.
        supports_guest_network=_feature(
            values, "OMADA_CAP_GUEST_NETWORK", openwrt and has_uci and which("nft") is not None
        ),
        # Network Config -> ACL -> EAP ACL: rules from wireless clients,
        # applied with an nftables netdev table on the SSID interfaces.
        supports_acl=_feature(
            values, "OMADA_CAP_ACL", openwrt and has_uci and which("nft") is not None
        ),
        # EAP URL filtering, by answering the SSID's DNS queries.
        supports_url_filter=_feature(values, "OMADA_CAP_URL_FILTER", True)
        and openwrt
        and has_uci
        and which("nft") is not None
        and which("dnsmasq") is not None,
        # Conditional SSID Broadcast Control. Off by default: most EAPs do
        # not offer it. ssid 2.22 also offers Enhanced IoT Connectivity.
        supports_ssid_condition=_feature(values, "OMADA_CAP_SSID_CONDITION", False)
        and openwrt
        and has_uci
        and which("ping") is not None,
        # SSID Multicast/Broadcast Management: conversion, ARP-to-unicast and
        # the multicast filter. Off by default: it changes every SSID
        # (proxy_arp turns on ap_isolate) and is not yet tested with clients.
        # The filter uses the netdev egress hook, which needs Linux 5.16.
        supports_mcast_mgmt=_feature(values, "OMADA_CAP_MCAST_MGMT", False)
        and openwrt
        and has_uci
        and which("nft") is not None
        and kernel_at_least(kernel_release(), (5, 16)),
        # PPSK profiles with rate limits and expiry (SET ``ppskV3``). Needs
        # PPSK, and nft with the netdev egress hook for the rate limits
        # (Linux 5.16; OpenWrt 23.05 has 5.15).
        supports_ppsk_v3=_feature(
            values, "OMADA_CAP_PPSK_V3",
            _feature(values, "OMADA_CAP_PPSK", openwrt and has_uci)
            and which("nft") is not None
            and kernel_at_least(kernel_release(), (5, 16)),
        ),
        # SSID rate limits (SET ``limits_*``): nft with the netdev egress
        # hook for the download limits (Linux 5.16), as for PPSK v3.
        supports_ssid_rate_limits=_feature(
            values, "OMADA_CAP_SSID_RATE_LIMITS",
            openwrt and has_uci and which("nft") is not None and kernel_at_least(kernel_release(), (5, 16)),
        ),
        supports_ipv6_settings=_feature(
            values, "OMADA_CAP_IPV6", openwrt and has_uci and which("odhcp6c") is not None
        ),
        # Site roaming settings: Band Steering runs through usteer, and
        # Non-Stick through hostapd's 802.11v (full wpad). Either one turns
        # the switch on; OMADA_CAP_ROAMING=false turns both off.
        supports_roaming=_feature(
            values, "OMADA_CAP_ROAMING", wlan_possible and (has_usteer or hostapd_11v)
        ),
        radio_hardware=radio_hardware,
    )


def capability_summary(capabilities: PlatformCapabilities) -> str:
    bands = ",".join(band.value for band in capabilities.radio_bands) or "none"
    enabled = []
    for field in (
        "supports_wlan_config",
        "supports_wpa2_psk",
        "supports_wpa3_psk",
        "supports_owe",
        "supports_80211r",
        "supports_80211k",
        "supports_80211v",
        "supports_wpa_enterprise",
        "supports_radius",
        "supports_wpa3_enterprise_192",
        "supports_radius_coa",
        "supports_radius_mac_auth",
        "supports_radius_proxy",
        "supports_ssid_vlan",
        "supports_reboot",
        "supports_factory_reset",
        "supports_ppsk",
        "supports_dynamic_vlan",
        "supports_vlan_pool",
        "supports_management_vlan",
        "supports_portal",
        "supports_portal_logout",
        "supports_dhcp_tracking",
        "supports_option82",
        "supports_prohibit_wifi_share",
        "supports_led_control",
        "supports_client_operations",
        "supports_client_rate_limits",
        "supports_rogue_ap_scan",
        "supports_network_check",
        "supports_packet_capture",
        "supports_wlan_optimization",
        "supports_rf_scan",
        "supports_snmp",
        "supports_disable_hardware_reset",
        "supports_lldp",
        "supports_wifi_country",
        "supports_time_zone",
        "supports_ip_settings",
        "supports_ipv6_settings",
        "supports_guest_network",
        "supports_acl",
        "supports_mcast_mgmt",
        "supports_ssid_condition",
        "supports_url_filter",
        "supports_ppsk_v3",
        "supports_ssid_rate_limits",
        "supports_roaming",
    ):
        if getattr(capabilities, field):
            enabled.append(field.removeprefix("supports_"))
    features = ",".join(enabled) if enabled else "none"
    return (
        f"platform={capabilities.platform} bands={bands} maxSsids={capabilities.max_ssids} "
        f"tools=uci:{int(capabilities.has_uci)},ubus:{int(capabilities.has_ubus)},"
        f"nft:{int(capabilities.has_nft)},hostapd:{int(capabilities.has_hostapd)},"
        f"dnsmasq:{int(capabilities.has_dnsmasq)},opennds:{int(capabilities.has_opennds)},"
        f"usteer:{int(capabilities.has_usteer)} "
        f"features={features}"
    )


def _platform(env: Mapping[str, str]) -> str:
    value = env.get("OMADA_PLATFORM", "auto").strip().lower()
    if value not in {"auto", "openwrt", "generic"}:
        raise ValueError("OMADA_PLATFORM must be auto, openwrt or generic")
    return value


_UCI_BAND = re.compile(r"^wireless\.[^.=]+\.band='?([0-9a-z]+)'?$")


def uci_radio_bands(uci_show: str) -> str:
    """``2g,5g`` from ``uci show wireless``, in radio order; a second 5 GHz radio is ``5g2``."""
    out: list[str] = []
    for line in uci_show.splitlines():
        match = _UCI_BAND.match(line.strip())
        if match is None:
            continue
        band = match.group(1)
        if band == "5g" and "5g" in out:
            band = "5g2"
        if band in {"2g", "5g", "5g2", "6g"} and band not in out:
            out.append(band)
    return ",".join(out)


def _radio_bands(raw: str) -> tuple[RadioBand, ...]:
    bands = []
    for item in raw.split(","):
        value = item.strip().lower()
        if not value:
            continue
        try:
            bands.append(RadioBand(value))
        except ValueError as exc:
            raise ValueError(f"unsupported OMADA_RADIO_BANDS entry: {value}") from exc
    return tuple(dict.fromkeys(bands))


def _feature(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "enable", "enabled"}


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw, 0)


def _iw_list_output(
    *,
    openwrt: bool,
    command_exists: CommandExists,
    command_output: CommandOutput,
) -> str | None:
    return _iw_output(
        ("list",),
        openwrt=openwrt,
        command_exists=command_exists,
        command_output=command_output,
    )


def _iw_output(
    args: tuple[str, ...],
    *,
    openwrt: bool,
    command_exists: CommandExists,
    command_output: CommandOutput,
) -> str | None:
    if not openwrt:
        return None
    iw = command_exists("iw")
    if iw is None:
        return None
    return command_output((iw, *args))


def _cap_max_ssids_by_iw(*, max_ssids: int, iw_output: str | None) -> int:
    configured = max(0, max_ssids)
    if configured <= 1 or iw_output is None:
        return configured

    detected = _iw_ap_interface_limit(iw_output)
    if detected is None:
        return configured
    return min(configured, max(0, detected))


def _iw_ap_interface_limit(output: str) -> int | None:
    if "interface combinations are not supported" in output:
        return 1 if _iw_supports_ap_mode(output) else None

    limits = []
    for modes, limit in re.findall(r"#\{\s*([^}]*)\s*\}\s*<=\s*(\d+)", output):
        if any(mode.strip() == "AP" for mode in modes.split(",")):
            limits.append(int(limit))
    if not limits:
        return None
    return max(limits)


def _iw_supports_ap_mode(output: str) -> bool:
    for line in output.splitlines():
        if line.strip() == "* AP":
            return True
    return False


def _run_command_succeeds(args: tuple[str, ...]) -> bool:
    # 10 s: grep reads the whole hostapd binary (1-2 MB from squashfs), which
    # can be slow on a small AP with a cold cache.
    try:
        result = subprocess.run(args, capture_output=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _run_command_output(args: tuple[str, ...]) -> str | None:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            check=False,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout
