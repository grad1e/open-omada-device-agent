"""Immutable runtime settings consumed through application services."""
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class AgentSettings:
    discovery_port: int
    manage_port: int
    local_discovery_port: int
    discovery_interval: float
    tcp_timeout: float
    inform_interval: float | None
    reconnect_delay: float
    managed_reconnect_attempts: int
    tls_verify: bool
    tls_ca_file: Path | None
    mac: str
    device_name: str
    model: str
    model_version: str
    hardware_version: str
    firmware_version: str
    customize_region: int
    device_ip: str
    public_ip_lookup_url: str
    public_ip_lookup_timeout: float
    lan_rate: float
    lan_duplex: int
    lan_port: str
    dhcp_lease_file: Path
    led_brightness_path: str
    led_on_value: str
    led_off_value: str
    led_trigger_path: str
    led_locate_trigger: str
    led_default_trigger: str
    hostapd_ubus_iface: str
    portal_interface: str
    portal_redirect_port: int
    openwrt_bootstrap: bool
    openwrt_bootstrap_lan: bool
    openwrt_lan_interface: str
    openwrt_lan_bridge: str
    openwrt_lan_ipaddr: str
    openwrt_bootstrap_opennds: bool
    opennds_gateway_port: int
    opennds_gateway_name: str
    openwrt_enable_wan_management: bool
    openwrt_wan_zone: str
    wifi_country: str
    opennds_interface: str
    portal_network: str
    openwrt_bootstrap_guest: bool
    openwrt_guest_ipaddr: str
    lab_ack_control_plane_config: bool
    ecsp_version: str
    ecsp_ver_cap: int
    controller_id: str
    destination_controller_id: str
    site_id: str
    device_username: str
    device_password: str = field(repr=False)
    device_cipher_type: int
    state_file: Path
    capability_environment: tuple[tuple[str, str], ...]
    client_snoop_interfaces: str = "auto"
    # Wireless setup the controller only sends as changes (MAC filter groups).
    wireless_state_file: Path | None = None
    # MACs blocked from the controller (Block / Unblock).
    client_block_state_file: Path | None = None
    # Site Non-Stick Roaming.
    roaming_state_file: Path | None = None
    # Per-client rate limits (the controller sends only changes).
    client_rate_state_file: Path | None = None
    acl_state_file: Path | None = None
    ppsk_state_file: Path | None = None
    # The site Device Account the controller sent (user name and password MD5).
    device_account_file: Path | None = None
    # Reconnect with a session rebuild (REBUILD_REQUEST), as an EAP does.
    ecsp_rebuild: bool = True

    def validate(self) -> None:
        if not (1 <= self.discovery_port <= 65535 and 1 <= self.manage_port <= 65535):
            raise RuntimeError("OMADA discovery/manage ports must be between 1 and 65535")
        if self.openwrt_bootstrap and not (1 <= self.opennds_gateway_port <= 65535):
            raise RuntimeError("OMADA_OPENNDS_GATEWAY_PORT must be between 1 and 65535")
        if self.openwrt_bootstrap_lan and (
            not self.openwrt_lan_interface or not self.openwrt_lan_bridge
        ):
            raise RuntimeError(
                "OMADA_OPENWRT_LAN_INTERFACE and OMADA_OPENWRT_LAN_BRIDGE are required"
            )
        if self.wifi_country and not (
            len(self.wifi_country) == 2 and self.wifi_country.isalpha()
        ):
            raise RuntimeError("OMADA_WIFI_COUNTRY must be a two-letter country code")
        if self.openwrt_enable_wan_management and not self.openwrt_wan_zone:
            raise RuntimeError("OMADA_OPENWRT_WAN_ZONE is required")
        if self.tls_ca_file is not None and not self.tls_ca_file.exists():
            raise RuntimeError(f"OMADA_TLS_CA_FILE does not exist: {self.tls_ca_file}")
