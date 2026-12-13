"""Conservative ECSP V2 capabilities advertised by the fake EAP.

The controller intersects this map with its own component table during
DEVICE_NEGOTIATION.  Advertising an empty ``components_v2`` map causes the
controller to build an invalid ComponentInfo and mark the AP incompatible.

Keep this baseline intentionally small: every version below was observed in
Controller 6.2.14.11's SYSTEM_NEGOTIATION response.  More AP capabilities can
be added incrementally as their SET/GET/INFORM behavior is implemented.
"""
from __future__ import annotations

from .application.contracts import PlatformCapabilities


AP_COMPONENTS_V2: dict[str, str] = {
    # Core managed-device lifecycle/config synchronization.
    "system": "2.0",
    "configVersion": "1.0",
    "time": "1.0",
    "informInterval": "1.2",
    "devInform": "2.0",
    # Per-section config sync: the controller marks each section a SET
    # reply lists, and reads cfgResults from INFORMs. An EAP225 reports
    # 1.1 (Observed: lab controller log, 2026-12-09).
    "uiConfigSync": "1.1",
}

AP_WLAN_COMPONENTS_V2: dict[str, str] = {
    # Controller 6.2.14.11 component table:
    # wlanBasic=2.2, ssid=2.20, wlanInform=2.1, ssidInform=2.0.
    "wlanBasic": "2.2",
    "ssid": "2.20",
    "wlanInform": "2.1",
    "ssidInform": "2.0",
}


def ap_components_v2(
    capabilities: PlatformCapabilities | None = None,
) -> dict[str, str]:
    """Return a copy so callers cannot mutate the module-level baseline."""
    components = dict(AP_COMPONENTS_V2)
    if capabilities is None:
        return components
    if capabilities.supports_wlan_config:
        components.update(AP_WLAN_COMPONENTS_V2)
        if capabilities.supports_ssid_condition:
            # ssid 2.22 makes the controller offer Conditional SSID Broadcast
            # (the EAP225 reports 2.22, Observed). 2.21 also offers Enhanced
            # IoT Connectivity (iotEnhancedEn), which the agent refuses.
            components["ssid"] = "2.22"
    elif capabilities.has_ubus:
        components.update(
            {
                "wlanInform": AP_WLAN_COMPONENTS_V2["wlanInform"],
                "ssidInform": AP_WLAN_COMPONENTS_V2["ssidInform"],
            }
        )
    if capabilities.supports_dhcp_tracking or capabilities.has_ubus:
        components["clientInform"] = "2.0"
    if capabilities.supports_led_control:
        components["led"] = "1.0"
    if capabilities.supports_management_vlan:
        components["mVlan"] = "1.0"
    if capabilities.supports_client_rate_limits:
        components["clientRateLimit"] = "1.0"
    if capabilities.supports_client_operations:
        # Controller 6.3.0.112 sends client actions (Reconnect, portal logout,
        # block) only to an AP that lists ``clientAct``; without it the
        # controller logs AP_CLIENT_OPERATION as unsupported and sends nothing
        # (Observed: lab server.log). Name and version 1.1 Inferred from the
        # controller's component table. Block/unblock ban the MAC in hostapd
        # on every interface (client_block.py). The controller also treats
        # clientAct 1.1 as Lock to AP support and then sends LOCK_TO_AP_BLOCK
        # (6) and LOCK_TO_AP_UNBLOCK (7) to the APs the client is not locked
        # to (Inferred: controller code); those use the same hostapd bans.
        # LOCK_ALLOW (10) lifts any Lock to AP ban here. The controller code
        # can send it to the AP a client is locked to; the lab has not seen it.
        components["clientAct"] = "1.1"
    if capabilities.supports_wlan_config:
        # EAP650 versions in Controller 6.3.0.111: per-radio Maximum Associated
        # Clients (lb), RSSI Threshold (rssiFilter), U-APSD (qos), OFDMA (wlanAdv).
        components.update(
            {"lb": "1.0", "rssiFilter": "1.0", "qos": "1.0", "wlanAdv": "1.1"}
        )
        # WLAN Schedule: without a scheduler component the controller marks
        # the schedule "not supported" on Configuration Result, although it
        # still sends it and the UCI adapter applies it (Observed: lab,
        # Controller 6.3.0.111, version 1.0 clears it).
        components["scheduler"] = "1.0"
    if capabilities.supports_non_stick:
        # Controller 6.3.0.112 sends SET key ``roaming`` only to an AP that
        # lists ``roaming`` (Observed: lab). The agent applies Non-Stick from
        # it with 802.11v requests of its own; 1.3 is the EAP683 UR
        # template's version.
        components["roaming"] = "1.3"
    if capabilities.supports_band_steering:
        # Controller 6.3.0.112 sends SET key ``bandSteering`` only to an AP
        # that lists ``bandSteer``; devMisc.supportRoaming is not needed
        # (Observed: lab). The version is the EAP683 UR template's. 1.1 sends
        # {"mode": 0|1|2}; 1.0 sends thresholds with no mode (Observed).
        # usteer moves 2.4 GHz clients to 5 GHz with 802.11v requests only, so
        # it needs full wpad and both bands.
        components["bandSteer"] = "1.1"
    if capabilities.supports_acl:
        # Controller 6.3.0.112 sends SET ``acl`` only to an AP that lists
        # ``acl``; IPv6 rules need 2.1 (Inferred: controller code). The
        # EAP225 on 5.3.2 reports 2.1 (Observed: lab).
        components["acl"] = "2.1"
        # The groups a rule points at come as their own keys. A full sync
        # left them out for an AP that listed only ``acl`` (Observed: lab);
        # the EAP225 lists these four at 1.0.
        components.update({"ipGroup": "1.0", "ipPortGroup": "1.0", "ipv6Group": "1.0", "ipv6PortGroup": "1.0"})
    if capabilities.supports_url_filter:
        # The controller sends urlFiltering only to an AP with this component
        # at 1.0 or later (Inferred: controller code).
        components["urlFiltering"] = "1.0"
    if capabilities.supports_mcast_mgmt:
        # "Multicast Filtering for IPv6" also needs multicastFilter 1.0 or
        # later (Inferred: controller code). The EAP225 lists 1.0 (Observed).
        components["multicastFilter"] = "1.0"
    if capabilities.supports_ppsk and capabilities.supports_ppsk_v3:
        # With ppskV3 the controller sends PPSK keys, with their rate limits
        # and expiry, in SET ``ppskV3``, and only the profile id in the SSID
        # (Observed: lab, Controller 6.3.0.112).
        components["ppskV3"] = "1.0"
    if capabilities.supports_ssid_rate_limits:
        # The controller sends ``limits_2G``/``limits_5G`` only to an AP with
        # ssidRateLimit 1.0 or later, and the SSID Rate Limit entries
        # (limitType 1) only with 2.1 or later (Inferred: controller code;
        # Observed: lab, both arrive with 2.1).
        components["ssidRateLimit"] = "2.1"
    if capabilities.supports_rogue_ap_scan:
        # Controller 6.3.0.111 model templates list rogueAp=3.0 and
        # rogueApInform=2.0 for the EAP650; results travel in ``rogueApList``.
        components.update({"rogueAp": "3.0", "rogueApInform": "2.0"})
    if capabilities.supports_wlan_optimization:
        # Without channelDeploy (version >= 1) WLAN Optimization lists the AP
        # as "not available for the device with this firmware"; it also needs
        # powerControl while power adjustment is on (Validated: lab, Controller
        # 6.3.0.112). The scan arrives as SET ``channelDeploy``. The new power
        # and channel plan comes back as ordinary wirelessBasic radio settings,
        # which the UCI adapter applies (Inferred: controller code); no
        # ``powerControl`` SET was seen. Versions are the EAP683 UR template's.
        components.update({"channelDeploy": "1.2", "powerControl": "1.0"})
    if capabilities.supports_rf_scan:
        # Statistics -> Channel Scanning needs rfScan >= 1; 1.1 lets the
        # controller name the radios (Inferred from controller code). The
        # EAP225 on 5.3.2 was sent the SET without a radio list (Observed).
        components["rfScan"] = "1.1"
    if capabilities.supports_network_check:
        # Controller 6.3.0.111 shows Tools -> Network Check when the AP lists
        # dnslookup/arptable >= 1.0; each tool is its own SET key.
        components.update(
            {"ping": "1.0", "traceroute": "1.0", "dnslookup": "1.0", "arptable": "1.0"}
        )
    if capabilities.supports_packet_capture:
        # Tools -> Packet Capture (SET packageCapture) and its Download
        # (SET transferChannel). Versions are the EAP683 UR template's.
        components.update({"packageCapture": "1.0", "transferChannel": "1.0"})
    if capabilities.supports_disable_hardware_reset:
        # Controller 6.3.0.112 shows Disable Hardware Reset for component
        # ``gpiod`` >= 1.0 and then sends SET ``gpiod`` (Observed: code; the
        # lab EAP225 reports ``gpiod`` 1.0).
        components["gpiod"] = "1.0"
    if capabilities.supports_snmp:
        # Controller 6.3.0.111 SET_SNMP component; the SET key is ``snmp``.
        # ``service`` >= 1.1 (ApImage.supportSnmpV3Plus) makes the controller
        # keep the SNMPv3 security level, auth/privacy modes and privacy
        # password; below that it sends only the v3 username and password.
        components.update({"snmp": "1.0", "service": "1.1"})
    if capabilities.supports_lldp:
        # Controller 6.3.0.111 shows the per-AP LLDP switch for devCap.supportLldp
        # and treats enable=1 as unsupported without the ``lldp`` component;
        # neighbours travel in the inform key ``lldp`` (``lldpInform``).
        components.update({"lldp": "1.0", "lldpInform": "1.0"})
    if capabilities.supports_wifi_country:
        # With common 1.1 or later the controller adds the site country to
        # SET key ``common`` (Observed: Controller 6.3.0.112 bytecode,
        # 2026-12-12). The EAP650 and EAP225 report 1.0 and never get it.
        components["common"] = "1.1"
    elif capabilities.supports_lldp:
        # The EAP650 and EAP225 report common 1.0. With it the controller
        # sends SET key ``common`` with the device's name, which the agent
        # uses as the LLDP system name, as an EAP does (Observed: home
        # controller, 6.3.0.112, 2026-12-12).
        components["common"] = "1.0"
    if capabilities.supports_ip_settings:
        # The EAP225 reports lan 1.0. Without it, saving IP Settings on
        # Controller 6.3.0.112 logged "failed to genConfigBodyAndAddVersion
        # with keys:[LAN_SETTING]" and sent nothing to a Jio, while the
        # EAP225 got lanSetting (Observed: home controller, 2026-12-12).
        # With lan listed the Jio got it (Validated, same day).
        components["lan"] = "1.0"
    if capabilities.supports_ipv6_settings:
        # An EAP225 reports lanv6 1.0 and gets the SET key lanv6Setting
        # (Observed: lab controller log, 2026-12-09).
        components["lanv6"] = "1.0"
    return components
