"""Application-level contracts shared by orchestration ports."""
from dataclasses import dataclass

from ..contexts.wireless.domain import RadioBand, RadioHardware

@dataclass(frozen=True)
class PlatformCapabilities:
    platform: str
    has_uci: bool = False
    has_ubus: bool = False
    has_nft: bool = False
    has_hostapd: bool = False
    has_dnsmasq: bool = False
    has_opennds: bool = False
    has_usteer: bool = False
    radio_bands: tuple[RadioBand, ...] = ()
    max_ssids: int = 0
    supports_wlan_config: bool = False
    supports_wpa2_psk: bool = False
    supports_wpa3_psk: bool = False
    # OWE (Enhanced Open): a None SSID with ``oweEnable`` is written as OWE in
    # transition mode (an open SSID plus a hidden OWE twin).
    supports_owe: bool = False
    supports_80211r: bool = False
    supports_80211k: bool = False
    supports_80211v: bool = False
    supports_wpa_enterprise: bool = False
    supports_radius: bool = False
    # WPA3-Enterprise 192-bit (Suite-B 192): hostapd built with it.
    supports_wpa3_enterprise_192: bool = False
    # RADIUS CoA/Disconnect (hostapd radius_das). Off by default: it crashed
    # hostapd on OpenWrt 25.12 (see capabilities.py).
    supports_radius_coa: bool = False
    # RADIUS MAC authentication (``macAuth``) on open and WPA-Personal SSIDs:
    # hostapd asks the RADIUS server about each client's MAC address.
    supports_radius_mac_auth: bool = False
    # RADIUS Proxy: RADIUS goes to the controller's RADIUS Proxy Server.
    supports_radius_proxy: bool = False
    supports_ssid_vlan: bool = False
    supports_dynamic_vlan: bool = False
    # An SSID's VLAN pool: the agent's own RADIUS server names each client's VLAN.
    supports_vlan_pool: bool = False
    supports_ppsk: bool = False
    supports_reboot: bool = False
    # Reset to factory state after a resetting Forget, as an EAP does.
    supports_factory_reset: bool = False
    supports_management_vlan: bool = False
    supports_portal: bool = False
    # Guest Log Out at the controller's logout domain (portal_logout.py).
    supports_portal_logout: bool = False
    supports_dhcp_tracking: bool = False
    supports_option82: bool = False
    # Prohibit Wi-Fi Sharing: TTL 1 on the SSID's IPv4 downlink (wifi_sharing.py).
    supports_prohibit_wifi_share: bool = False
    supports_led_control: bool = False
    supports_client_operations: bool = False
    supports_client_rate_limits: bool = False
    supports_rogue_ap_scan: bool = False
    supports_network_check: bool = False
    supports_packet_capture: bool = False
    supports_wlan_optimization: bool = False
    supports_rf_scan: bool = False
    supports_snmp: bool = False
    supports_disable_hardware_reset: bool = False
    supports_lldp: bool = False
    supports_wifi_country: bool = False
    supports_time_zone: bool = False
    supports_ip_settings: bool = False
    supports_ipv6_settings: bool = False
    supports_guest_network: bool = False
    supports_acl: bool = False
    # SSID Multicast/Broadcast Management (devCap supportMcastMgmt).
    supports_mcast_mgmt: bool = False
    # Conditional SSID Broadcast Control (ssid component 2.22).
    supports_ssid_condition: bool = False
    # EAP URL filtering through a DNS redirect (component urlFiltering).
    supports_url_filter: bool = False
    # PPSK v3 (``ppskV3``): keys, VLAN, rate limits and expiry per profile.
    supports_ppsk_v3: bool = False
    supports_ssid_rate_limits: bool = False
    supports_roaming: bool = False
    radio_hardware: tuple[RadioHardware, ...] = ()

    @property
    def supports_band_steering(self) -> bool:
        """usteer moves 2.4 GHz clients to a 5 GHz radio of the same AP with
        802.11v requests, so it needs usteer, both bands and hostapd with 802.11v."""
        return (
            self.supports_roaming
            and self.has_usteer
            and self.supports_80211v
            and RadioBand.TWO_G in self.radio_bands
            and RadioBand.FIVE_G in self.radio_bands
        )

    @property
    def supports_non_stick(self) -> bool:
        """The agent sends 802.11v roam suggestions itself through hostapd's ubus."""
        return self.supports_roaming and self.supports_80211v and self.has_ubus

    def hardware_for(self, band: RadioBand) -> RadioHardware | None:
        return next((hw for hw in self.radio_hardware if hw.band is band), None)
