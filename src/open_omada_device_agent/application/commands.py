"""Typed aggregate commands crossing configuration bounded contexts."""
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..contexts.clients.domain import ClientAuthConfig, ClientControlOperation, ClientRateConfig
from ..contexts.device.domain import (
    DeviceCommonConfig, HardwareResetConfig, LedConfig, LldpConfig, NetworkCheckRequest, PacketCaptureRequest, SnmpConfig, SystemCommand,
    TimeZoneSetting, TransferChannelRequest, WifiControlLedConfig,
)
from ..contexts.networking.acl import AclChange
from ..contexts.networking.url_filter import UrlFilterChange
from ..contexts.networking.domain import LanIpSetting, LanIpv6Setting, ManagementVlan
from ..contexts.portal.domain import PortalConfiguration, PortalFreePolicy
from ..contexts.wireless.domain import (
    ChannelDeployRequest, MacFilterChange, RfScanRequest, RadioAdvancedConfig, RadioBand, RadioConfig,
    WirelessNetwork,
)
from ..contexts.wireless.ppsk import PpskProfileChange
from ..contexts.wireless.ssid_rate_limit import SsidRateLimitChange
from ..contexts.wireless.schedule import ScheduleChange
from ..contexts.wireless.steering import BandSteeringSettings, RoamingSettings

@dataclass(frozen=True)
class ApplyDeviceConfigurationCommand:
    sequence_id: int | None
    config_version: int | None
    config_version_inc: int | None
    radios: tuple[RadioConfig, ...] = ()
    wlans: tuple[WirelessNetwork, ...] = ()
    # Bands whose ssid_* key was sent (on a full sync: every band).
    wlan_bands: tuple[RadioBand, ...] = ()
    # True only on a full sync (configVersion): then each band's list is its
    # complete SSID set. An incremental SET (configVersionInc) carries only
    # the SSIDs that changed (Observed: lab, Controller 6.3.0.112).
    wlan_lists_complete: bool = False
    # SSIDs sent with operation 2 (switched off for this AP).
    wlans_off: tuple[WirelessNetwork, ...] = ()
    management_vlan: ManagementVlan | None = None
    portal_free_policy: PortalFreePolicy | None = None
    portal_configs: tuple[PortalConfiguration, ...] = ()
    led: LedConfig | None = None
    wifi_control_led: WifiControlLedConfig | None = None
    client_configs: tuple[ClientAuthConfig, ...] = ()
    client_operations: tuple[ClientControlOperation, ...] = ()
    # True only on a full sync (configVersion). Then client_operations lists
    # every current Lock to AP for this AP, and the controller leaves the key
    # out when there is none (Inferred: controller 6.3.0.112 code; Observed:
    # lab, a full sync with no lock had no clientOperation).
    client_operations_complete: bool = False
    client_rate_config: ClientRateConfig | None = None
    rogue_ap_scan: bool = False
    system: SystemCommand | None = None
    network_checks: tuple[NetworkCheckRequest, ...] = ()
    packet_capture: PacketCaptureRequest | None = None
    transfer_channel: TransferChannelRequest | None = None
    channel_deploy: tuple[ChannelDeployRequest, ...] = ()
    rf_scan: RfScanRequest | None = None
    snmp: SnmpConfig | None = None
    hardware_reset: HardwareResetConfig | None = None
    roaming: RoamingSettings | None = None
    band_steering: BandSteeringSettings | None = None
    lldp: LldpConfig | None = None
    common: DeviceCommonConfig | None = None
    time_zone: TimeZoneSetting | None = None
    lan_ip: LanIpSetting | None = None
    lan_ipv6: LanIpv6Setting | None = None
    radio_advanced: tuple[RadioAdvancedConfig, ...] = ()
    mac_filter: MacFilterChange | None = None
    schedule: ScheduleChange | None = None
    acl: AclChange | None = None
    url_filter: UrlFilterChange | None = None
    ppsk_profiles: PpskProfileChange | None = None
    ssid_rate_limits: SsidRateLimitChange | None = None
    # controllerSetting.logoutDomain: the host name guests open to log out
    # of the portal (default portal.tplink.net).
    portal_logout_domain: str | None = None
    passive_keys: tuple[str, ...] = ()
    ack_only_keys: tuple[str, ...] = ()
    unhandled_keys: tuple[str, ...] = ()
    # The raw SET body holds Wi-Fi keys and RADIUS secrets: keep it out of repr.
    raw_body: Mapping[str, Any] = field(default_factory=dict, repr=False)
