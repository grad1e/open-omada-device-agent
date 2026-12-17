"""The sole default wiring point for application ports and concrete adapters."""
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
import logging
import threading
from pathlib import Path
from typing import Any, Callable

from ..application.configuration import ApplyDeviceConfiguration
from ..application.contracts import PlatformCapabilities
from ..adapters.outbound.openwrt.model_select import resolve_model
from ..adapters.outbound.openwrt.bootstrap import (
    GUEST_BRIDGE,
    GUEST_NETWORK,
    OpenWrtBootstrapConfig,
    OpenWrtStartupBootstrap,
)
from ..adapters.outbound.openwrt.client_block import HostapdClientBlocklist
from ..adapters.outbound.openwrt.client_rates import NFT_CLIENT_RATE_TABLE, ClientRateLimits
from ..adapters.outbound.openwrt.portal_logout import OpenWrtPortalLogout, firewall_zone_for_network
from ..adapters.outbound.openwrt.command_runner import SubprocessRunner
from ..adapters.outbound.openwrt.nftables import remove_leftover_tables, run_until_done
from ..adapters.outbound.openwrt.owed_reload import NOTE_DIR
from ..adapters.outbound.openwrt.ppsk_profiles import RATE_TABLE as PPSK_RATE_TABLE, PpskProfileStore, PpskRateLimits
from ..adapters.outbound.openwrt.ssid_rates import RATE_TABLE as SSID_RATE_TABLE, OpenWrtSsidRateLimits
from ..adapters.outbound.openwrt.local_radius import LocalRadiusServer
from ..adapters.outbound.openwrt.lan_multicast import LanMulticastStats
from ..adapters.outbound.openwrt.lan_traffic import LanTraffic
from ..adapters.outbound.openwrt.device_commands import OpenWrtClientControlAdapter, SysfsLedAdapter
from ..adapters.outbound.openwrt.status_led import find_status_led
from ..adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from ..adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from ..adapters.outbound.openwrt.portal_runtime import OpenWrtPortalRuntime
from ..adapters.outbound.openwrt.acl import TABLE as ACL_TABLE, OpenWrtAcl
from ..adapters.outbound.openwrt.reboot import OpenWrtReboot
from ..adapters.outbound.openwrt.rogue_ap_scan import OpenWrtRogueApScanner
from ..adapters.outbound.openwrt.network_check import OpenWrtNetworkCheck
from ..adapters.outbound.openwrt.packet_capture import OpenWrtPacketCapture
from ..file_transfer import FileTransferChannel
from ..adapters.outbound.openwrt.wlan_optimization import OpenWrtWlanOptimization
from ..adapters.outbound.openwrt.rf_scan import OpenWrtRfScan
from ..adapters.outbound.openwrt.reset_button import OpenWrtResetButtonAdapter
from ..adapters.outbound.openwrt.snmp import OpenWrtSnmpAdapter
from ..adapters.outbound.openwrt.usteer import OpenWrtUsteerAdapter
from ..adapters.outbound.openwrt.association_timing import AssociationTimes
from ..adapters.outbound.openwrt.station_details import ClientActivity
from ..adapters.outbound.openwrt.bss_transition_watch import BssTransitionWatch
from ..adapters.outbound.openwrt.soft_roaming import OpenWrtSoftRoaming
from ..adapters.outbound.openwrt.non_stick_candidates import NonStickCandidates
from ..adapters.outbound.openwrt.lldp import OpenWrtLldpAdapter
from ..adapters.outbound.openwrt.wifi_country import OpenWrtWifiCountryAdapter, load_saved_country
from ..adapters.outbound.openwrt.timezone import OpenWrtTimeZoneAdapter
from ..adapters.outbound.openwrt.dhcp_fallback import DhcpFallback, start_dhcp_fallback
from ..adapters.outbound.openwrt.ip_settings import OpenWrtIpSettings
from ..adapters.outbound.openwrt.ipv6_settings import OpenWrtIpv6Settings
from ..adapters.outbound.openwrt.guest_network import TABLE as GUEST_NETWORK_TABLE, GuestNetworkFilter
from ..adapters.outbound.openwrt.multicast_filter import TABLE as MULTICAST_TABLE, MulticastFilter
from ..adapters.outbound.openwrt.wifi_sharing import TABLE as WIFI_SHARING_TABLE, WifiSharingBlock
from ..adapters.outbound.openwrt.ssid_condition import SsidConditionWatch
from ..adapters.outbound.openwrt.factory_reset import FactoryReset
from ..controller_link import CONTROLLER_LINK
from ..adapters.outbound.openwrt.uci_schedule import WlanScheduleWatch
from ..adapters.outbound.openwrt.coa_relay import CoaRelay
from ..adapters.outbound.openwrt.dhcp_option82 import DhcpOption82Relay
from ..adapters.outbound.openwrt.url_filter import TABLE as URL_FILTER_TABLE, OpenWrtUrlFilter
from ..application.notifications import OutboundNotifications
from ..adapters.outbound.openwrt.portal_query import PortalJoinWatch
from ..adapters.outbound.openwrt.client_snoop import BridgeClientSnooper
from ..adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
    clients_from_dhcp_leases,
    load_dnsmasq_leases,
    merge_associated_wireless_client_states,
)
from ..network_tools import forget_local_ip, get_device_ip
from .. import config
from ..config import mac_is_random, random_mac_message
from ..adapters.outbound.openwrt.device_profile import GenericOpenWrtAccessPointProfile
from .settings import AgentSettings
from ..projections.inform import InformAssembler, LanObservation
from ..contexts.lifecycle.infrastructure.session_state import JsonSessionStateRepository
from ..adapters.outbound.openwrt.telemetry import (
    OpenWrtWirelessTelemetry,
    collect_openwrt_wireless_clients,
    collect_openwrt_wireless_inform,
)
from ..adapters.outbound.openwrt.opennds import OpenNdsPortalAdapter, collect_opennds_clients


log = logging.getLogger("open_omada.bootstrap")


@dataclass(frozen=True)
class AgentRuntime:
    configuration: ApplyDeviceConfiguration
    inform: InformAssembler
    state_repository: JsonSessionStateRepository
    settings: AgentSettings
    device_profile: GenericOpenWrtAccessPointProfile
    capabilities: PlatformCapabilities
    notifications: OutboundNotifications
    # Set when the LAN address changes, so the session reconnects from it.
    session_reset: threading.Event
    # GET keys the agent answers, with the function that builds each answer.
    get_handlers: Mapping[str, Callable[[Any], dict[str, Any]]] = field(default_factory=dict)
    # New guests at the portal to ask the controller about (message type 64).
    portal_queries: Callable[[], list[dict[str, Any]]] | None = None
    # Runs after a resetting Forget (OMADA_CAP_FACTORY_RESET).
    factory_reset: FactoryReset | None = None
    # True while the AP needs every setting again (a PPSK write was cut off).
    full_sync_wanted: Callable[[], bool] | None = None


@lru_cache(maxsize=1)
def build_runtime(settings: AgentSettings) -> AgentRuntime:
    """Build production dependencies; tests may construct the use cases directly."""
    capabilities = detect_platform_capabilities(env=dict(settings.capability_environment))
    if mac_is_random(settings.openwrt_lan_bridge):
        log.warning("%s", random_mac_message(settings.openwrt_lan_bridge, settings.mac))
    state_repository = JsonSessionStateRepository(
        settings.state_file,
        device_mac=settings.mac,
    )

    def controller_host() -> str | None:
        # The controller that adopted the AP, found by broadcast discovery.
        state = state_repository.load()
        return state.controller_host if state else None

    def controller_portal_ports() -> tuple[int | None, int | None]:
        state = state_repository.load()
        return (state.portal_http_port, state.portal_https_port) if state else (None, None)

    wifi_country_file = Path(config.WIFI_COUNTRY_STATE_FILE).expanduser()
    # The site country the controller sent wins over OMADA_WIFI_COUNTRY.
    saved_country = load_saved_country(wifi_country_file) if capabilities.supports_wifi_country else ""
    if saved_country and saved_country != settings.wifi_country:
        log.info("Using the Wi-Fi country %s the controller sent, not OMADA_WIFI_COUNTRY", saved_country)
    startup_bootstrap = OpenWrtStartupBootstrap(
        controller_host=controller_host,
        config=OpenWrtBootstrapConfig(
            enabled=settings.openwrt_bootstrap,
            ensure_lan=settings.openwrt_bootstrap_lan,
            lan_interface=settings.openwrt_lan_interface,
            lan_bridge=settings.openwrt_lan_bridge,
            lan_ipaddr=settings.openwrt_lan_ipaddr,
            ensure_opennds=settings.openwrt_bootstrap_opennds,
            opennds_gateway_port=settings.opennds_gateway_port,
            opennds_gateway_name=settings.opennds_gateway_name,
            enable_wan_management=settings.openwrt_enable_wan_management,
            wan_zone=settings.openwrt_wan_zone,
            wifi_country=saved_country or settings.wifi_country,
            opennds_interface=settings.opennds_interface,
            ensure_guest=settings.openwrt_bootstrap_guest,
            guest_interface=settings.portal_network or GUEST_NETWORK,
            guest_bridge=settings.opennds_interface or GUEST_BRIDGE,
            guest_ipaddr=settings.openwrt_guest_ipaddr,
        )
    )
    bootstrap_result = startup_bootstrap.apply(capabilities)
    if bootstrap_result.wireless_changed:
        # The regulatory domain changed, so the iw channel list is stale.
        capabilities = detect_platform_capabilities(env=dict(settings.capability_environment))
    prune_result = startup_bootstrap.prune_auto_channels(capabilities)
    if prune_result.warnings:
        log.warning("Auto channel cleanup warning(s): %s", "; ".join(prune_result.warnings))
    if bootstrap_result.warnings:
        log.warning(
            "OpenWrt bootstrap completed with warning(s): %s",
            "; ".join(bootstrap_result.warnings),
        )
    wireless_telemetry = OpenWrtWirelessTelemetry(
        streams={hardware.band: hardware.streams for hardware in capabilities.radio_hardware},
        region=settings.customize_region,
    )
    rogue_ap_scanner = OpenWrtRogueApScanner()
    client_snooper = BridgeClientSnooper(settings.client_snoop_interfaces)
    notifications = OutboundNotifications()
    def controller_endpoint() -> tuple[str, int] | None:
        state = state_repository.load()
        return (state.controller_host, state.manage_port) if state else None

    session_reset = threading.Event()

    def address_changed() -> None:
        # Report the new address in the next session, not a cached old one.
        forget_local_ip()
        session_reset.set()

    ip_settings = OpenWrtIpSettings(
        interface=settings.openwrt_lan_interface,
        lan_bridge=settings.openwrt_lan_bridge,
        controller_endpoint=controller_endpoint,
        on_address_changed=address_changed,
    )
    try:
        # A change left unconfirmed by a reboot gets a new confirm window.
        ip_settings.recover_after_reboot()
    except Exception:  # noqa: BLE001 - never stop the agent over this
        log.exception("IP Settings: recovery after a reboot failed")
    if capabilities.supports_ip_settings:
        start_dhcp_fallback(
            DhcpFallback(interface=settings.openwrt_lan_interface, on_change=address_changed)
        )
    client_blocklist = HostapdClientBlocklist(
        settings.client_block_state_file or config.CLIENT_BLOCK_STATE_FILE
    )
    if capabilities.supports_client_operations and capabilities.has_ubus:
        # Put saved blocks back now and after every wifi reload, even while
        # the controller is away: hostapd forgets them and they time out.
        client_blocklist.start()
    if capabilities.supports_guest_network:
        # Keep Guest Network clients off the LAN; follows Wi-Fi reloads.
        GuestNetworkFilter().start()
    if capabilities.supports_mcast_mgmt:
        # Multicast filter table and conversion limit; follows Wi-Fi reloads.
        MulticastFilter().start()
    if capabilities.supports_prohibit_wifi_share:
        # TTL 1 on the IPv4 downlink of SSIDs that prohibit sharing; follows
        # Wi-Fi reloads, and removes a table a previous run left.
        WifiSharingBlock().start()
    acl = OpenWrtAcl(settings.acl_state_file or config.ACL_STATE_FILE)
    url_filter = OpenWrtUrlFilter(config.URL_FILTER_STATE_FILE, bridge=settings.openwrt_lan_bridge or "br-lan")
    if capabilities.has_nft:
        leftovers = {
                name
                for name, on in (
                    (ACL_TABLE, capabilities.supports_acl),
                    (URL_FILTER_TABLE, capabilities.supports_url_filter),
                    (PPSK_RATE_TABLE, capabilities.supports_ppsk_v3),
                    (SSID_RATE_TABLE, capabilities.supports_ssid_rate_limits),
                    (MULTICAST_TABLE, capabilities.supports_mcast_mgmt),
                    (GUEST_NETWORK_TABLE, capabilities.supports_guest_network),
                    (WIFI_SHARING_TABLE, capabilities.supports_prohibit_wifi_share),
                    (NFT_CLIENT_RATE_TABLE, capabilities.supports_client_rate_limits),
                )
                if not on
        }

        def remove_leftovers() -> bool:
            if not remove_leftover_tables(SubprocessRunner(), leftovers):
                return False
            if not capabilities.supports_url_filter:
                # Only now: while the redirects are there, clients need them.
                url_filter.remove_leftovers()
            return True

        run_until_done(remove_leftovers)
    if capabilities.supports_url_filter:
        # Start the saved rules' DNS filter now, even while the controller is away.
        url_filter.start(enabled=True)
    if capabilities.supports_acl:
        # Load the saved rules now and follow Wi-Fi reloads, even while the
        # controller is away: a reboot empties the kernel table.
        acl.start(enabled=True)
    ppsk_rates = PpskRateLimits()
    ppsk_profiles = PpskProfileStore(settings.ppsk_state_file or config.PPSK_STATE_FILE, rates=ppsk_rates)
    if capabilities.supports_ppsk_v3:
        # Load the saved rate limits now and follow Wi-Fi reloads.
        ppsk_rates.start(enabled=True)
    ssid_rates = OpenWrtSsidRateLimits(config.SSID_RATE_STATE_FILE)
    if capabilities.supports_ssid_rate_limits:
        # Load the saved limits now and follow Wi-Fi reloads.
        ssid_rates.start(enabled=True)
    client_rates = ClientRateLimits(settings.client_rate_state_file or config.CLIENT_RATE_STATE_FILE)
    if capabilities.supports_client_rate_limits:
        # A reboot empties the kernel table and a reconnect sends no limits.
        client_rates.restore()
    soft_roaming = OpenWrtSoftRoaming(
        settings.roaming_state_file or config.ROAMING_STATE_FILE,
        candidates=NonStickCandidates(rogue_ap_scanner.scan_now)
        if capabilities.supports_rogue_ap_scan
        else None,
        watch=BssTransitionWatch() if capabilities.supports_non_stick else None,
    )
    if capabilities.supports_non_stick:
        # Runs while the controller is away too, like an EAP.
        soft_roaming.start()
    # Long-lived: it times each join from hostapd events between INFORMs.
    association_times = AssociationTimes()
    # Long-lived too: activity is the byte rate between two INFORMs.
    client_activity = ClientActivity()
    settings = resolve_model(settings, capabilities)
    lan_traffic = LanTraffic(settings.openwrt_lan_bridge)
    ipv6_settings = OpenWrtIpv6Settings(
        device=settings.openwrt_lan_bridge, reload_note=NOTE_DIR / "ipv6.json"
    )
    profile = GenericOpenWrtAccessPointProfile(
        settings,
        ip_address=lambda: get_device_ip(
            settings.device_ip,
            controller_host() or "",
            settings.public_ip_lookup_url,
            settings.public_ip_lookup_timeout,
        ),
        capabilities=capabilities,
        lan_setting=ip_settings.report if capabilities.supports_ip_settings else None,
        ipv6_list=ipv6_settings.ipv6_list if capabilities.supports_ipv6_settings else None,
    )
    lldp = OpenWrtLldpAdapter(bridge=settings.openwrt_lan_bridge, lan_port=settings.lan_port)
    wireless = OpenWrtUciAdapter(
        # Portal SSIDs go to the guest network only once the bootstrap built
        # or found it.
        portal_network=settings.portal_network or startup_bootstrap.portal_network(),
        state_file=settings.wireless_state_file,
        ppsk_profiles=ppsk_profiles,
        controller_host=controller_host,
        skip_unchanged_reload=True,
        reload_note=NOTE_DIR / "wireless.json",
    )
    if capabilities.supports_wlan_config:
        # WLAN schedules and PPSK key expiry keep running while the controller is away.
        WlanScheduleWatch(wireless.tick).start()
    if capabilities.supports_ipv6_settings:
        # Runs a network reload that is due while the controller is away too:
        # the AP may need it to reach the controller.
        WlanScheduleWatch(ipv6_settings.tick).start()
    if capabilities.supports_ssid_condition:
        # Conditional SSID Broadcast; keeps checking while the controller is away.
        SsidConditionWatch(wireless.condition_tick, controller_up=CONTROLLER_LINK.up).start()
    if capabilities.supports_vlan_pool or capabilities.supports_radius_mac_auth:
        # Answers or passes on RADIUS requests for SSIDs with a VLAN pool or
        # with another MAC Address Format. Clients cannot join those SSIDs
        # without it, so it runs while the controller is away.
        LocalRadiusServer().start()
    if capabilities.supports_radius_coa:
        # hostapd listens for CoA per SSID on local ports; the relay takes
        # requests on port 3799, also while the controller is away.
        CoaRelay().start()
    def controller_ids() -> tuple[str, str] | None:
        state = state_repository.load()
        return (state.controller_host, state.controller_id) if state else None

    packet_capture = OpenWrtPacketCapture(notifications.put, mac=profile.identity().mac.omada)
    file_transfer = FileTransferChannel(
        mac=settings.mac,
        version=settings.ecsp_version,
        ver_cap=settings.ecsp_ver_cap,
        controller=controller_ids,
        files=packet_capture.file,
        verify=settings.tls_verify,
        ca_file=settings.tls_ca_file,
    )
    get_handlers: dict[str, Callable[[Any], dict[str, Any]]] = {}
    if capabilities.supports_packet_capture:
        get_handlers["pktCapStatus"] = lambda _request: {"status": packet_capture.status()}

    if capabilities.supports_option82:
        # Adds Option 82 to client DHCP requests; stops dropping them within
        # 30 s if the agent stops.
        DhcpOption82Relay(profile.identity().mac.omada).start()
    portal_logout = OpenWrtPortalLogout(
        ap_mac=settings.mac,
        controller_host=controller_host,
        portal_ports=controller_portal_ports,
        reload_note=NOTE_DIR / "logout.json",
    )
    portal_network = settings.portal_network or startup_bootstrap.portal_network()
    if capabilities.supports_portal_logout and portal_network:
        zone = firewall_zone_for_network(SubprocessRunner(), portal_network)
        logged: list[str] = []

        def start_logout() -> bool:
            started = portal_logout.start(startup_bootstrap.opennds_interface(), zone or "")
            if not started.applied and started.error not in logged:
                logged.append(started.error)
                log.warning("%s", started.error)
            return started.applied

        if zone is None:
            log.warning("Guest Log Out off: no firewall zone holds network %s", portal_network)
        else:
            # Again later: right after a boot the uplink may not be known yet.
            run_until_done(start_logout, name="portal-logout-start")
    return AgentRuntime(
        configuration=ApplyDeviceConfiguration(
            capability_detector=lambda: capabilities,
            platform_ports=(
                wireless,
                OpenWrtPortalRuntime(
                    interface=settings.portal_interface,
                    redirect_port=settings.portal_redirect_port,
                    controller_host=controller_host,
                    portal_ports=controller_portal_ports,
                    ssid_network=wireless.portal_ssid_network,
                ),
            ),
            command_ports=(
                SysfsLedAdapter(
                    **_led_paths(settings),
                    on_value=settings.led_on_value,
                    off_value=settings.led_off_value,
                    locate_trigger=settings.led_locate_trigger,
                    default_trigger=settings.led_default_trigger,
                ),
                OpenWrtClientControlAdapter(
                    hostapd_iface=settings.hostapd_ubus_iface,
                    blocklist=client_blocklist,
                    rate_limits=client_rates,
                ),
                rogue_ap_scanner,
                OpenWrtNetworkCheck(notifications.put),
                packet_capture,
                file_transfer,
                OpenWrtWlanOptimization(notifications.put),
                OpenWrtRfScan(notifications.put),
                ssid_rates,
                OpenWrtSnmpAdapter(),
                OpenWrtResetButtonAdapter(),
                portal_logout,
                OpenWrtUsteerAdapter(capabilities=capabilities),
                soft_roaming,
                lldp,
                OpenWrtWifiCountryAdapter(startup_bootstrap.apply_wifi_country, wifi_country_file),
                OpenWrtTimeZoneAdapter(),
                ip_settings,
                ipv6_settings,
                OpenWrtReboot(),
                acl,
                url_filter,
            ),
            allow_ack_only_config=settings.lab_ack_control_plane_config,
            background_ticks=(
                *((wireless,) if capabilities.supports_wlan_config else ()),
                *((ipv6_settings,) if capabilities.supports_ipv6_settings else ()),
            ),
        ),
        inform=InformAssembler(
            device_info=profile.device_info,
            lan=LanObservation(settings.lan_rate, settings.lan_duplex, settings.lan_port),
            clients=lambda: merge_associated_wireless_client_states(
                collect_openwrt_wireless_clients(
                    capabilities=capabilities,
                    association_times=association_times,
                    activity=client_activity,
                ),
                client_snooper.clients(),
                clients_from_dhcp_leases(load_dnsmasq_leases(settings.dhcp_lease_file)),
                collect_opennds_clients(capabilities=capabilities),
            ),
            client_projection=client_stats_payload,
            wireless_projection=lambda: collect_openwrt_wireless_inform(
                capabilities=capabilities,
                telemetry=wireless_telemetry,
            ),
            rogue_aps=rogue_ap_scanner.inform_items,
            lldp=lldp.inform_item if capabilities.supports_lldp else None,
            connection_records=association_times.connection_records,
            radio_access=association_times.radio_access,
            lan_traffic=lan_traffic.inform_item,
            lan_multicast=(
                LanMulticastStats(lan_traffic.uplink_port).inform_item
                if capabilities.platform == "openwrt" and capabilities.has_nft
                else None
            ),
            roam_records=association_times.roam_records,
        ),
        state_repository=state_repository,
        settings=settings,
        device_profile=profile,
        capabilities=capabilities,
        notifications=notifications,
        session_reset=session_reset,
        full_sync_wanted=lambda: ppsk_profiles.needs_full_sync,
        factory_reset=(
            FactoryReset(
                mac=settings.mac,
                bands=capabilities.radio_bands,
                state_files=[
                    Path(path).expanduser()
                    for path in (
                        settings.acl_state_file or config.ACL_STATE_FILE,
                        config.URL_FILTER_STATE_FILE,
                        settings.client_block_state_file or config.CLIENT_BLOCK_STATE_FILE,
                        settings.client_rate_state_file or config.CLIENT_RATE_STATE_FILE,
                        settings.ppsk_state_file or config.PPSK_STATE_FILE,
                        settings.roaming_state_file or config.ROAMING_STATE_FILE,
                        config.SSID_RATE_STATE_FILE,
                        config.WIFI_COUNTRY_STATE_FILE,
                        settings.device_account_file or config.DEVICE_ACCOUNT_FILE,
                    )
                ],
                interface=settings.openwrt_lan_interface,
                lan_bridge=settings.openwrt_lan_bridge,
            )
            if capabilities.supports_factory_reset
            else None
        ),
        get_handlers=get_handlers,
        portal_queries=(
            PortalJoinWatch(
                restart=OpenNdsPortalAdapter(controller_host=controller_host).ensure_running
            )
            if capabilities.has_opennds and capabilities.supports_portal
            else None
        ),
    )


def _led_paths(settings: AgentSettings) -> dict[str, str]:
    """The LED files from .env, or the status LED the device tree names."""
    if settings.led_brightness_path or settings.led_trigger_path:
        return {"brightness_path": settings.led_brightness_path, "trigger_path": settings.led_trigger_path}
    led = find_status_led()
    if led is None:
        return {"brightness_path": "", "trigger_path": ""}
    log.info("Status LED: %s (from the device tree)", led.name)
    return {"brightness_path": led.brightness_path, "trigger_path": led.trigger_path}
