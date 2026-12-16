"""Cross-context configuration orchestration and outbound ports."""
import logging
from dataclasses import dataclass
from typing import Protocol

from .commands import ApplyDeviceConfigurationCommand
from .contracts import PlatformCapabilities

log = logging.getLogger("open_omada.config")

class ReconciliationResult(Protocol):
    applied: bool
    changed: bool
    error: str

class ConfigurationPort(Protocol):
    def reconcile(self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities) -> ReconciliationResult: ...

class PreflightPort(Protocol):
    """Optional extra on a ConfigurationPort: an error stops the SET before any port runs."""
    def preflight(self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities) -> str | None: ...

class CapabilityDetector(Protocol):
    def __call__(self) -> PlatformCapabilities: ...

@dataclass(frozen=True)
class ApplyConfigurationResult:
    applied: bool
    changed: bool = False
    error: str = ""
    # Set when the SET failed only because of these top-level keys: every
    # other section was applied.
    failed_keys: tuple[str, ...] = ()

class ApplyDeviceConfiguration:
    def __init__(self, *, capability_detector: CapabilityDetector, platform_ports: tuple[ConfigurationPort, ...], command_ports: tuple[ConfigurationPort, ...], allow_ack_only_config: bool = False, background_ticks: tuple[ConfigurationPort, ...] = ()) -> None:
        self._detect = capability_detector
        self._platform_ports = platform_ports
        self._command_ports = command_ports
        self._allow_ack_only_config = allow_ack_only_config
        # Ports whose tick runs on its own thread, also while the controller is away.
        self._background_ticks = background_ticks

    def tick(self) -> None:
        """Time-based work (usteer baseline); call about once a minute while connected."""
        for port in self._platform_ports + self._command_ports:
            if any(port is background for background in self._background_ticks):
                continue
            tick = getattr(port, "tick", None)
            if tick is not None:
                tick()

    def execute(self, update: ApplyDeviceConfigurationCommand) -> ApplyConfigurationResult:
        # Unsupported keys still fail the SET, but only after the supported
        # domains in the same SET are applied: one unknown key must not leave
        # SSID or radio changes behind.
        unsupported = f"unsupported keys: {','.join(update.unhandled_keys)}" if update.unhandled_keys else ""
        if update.passive_keys:
            log.info(
                "Preserving passive AP config domains without local OpenWrt changes: %s",
                ",".join(update.passive_keys),
            )
        has_platform = bool(update.radios or update.radio_advanced or update.wlans or update.wlans_off or update.wlan_bands or update.portal_free_policy is not None or update.portal_configs or update.mac_filter is not None or update.schedule is not None or update.ppsk_profiles is not None)
        has_commands = bool(update.led is not None or update.wifi_control_led is not None or update.client_configs or update.client_operations or update.client_operations_complete or update.client_rate_config is not None or update.rogue_ap_scan or update.system is not None or update.network_checks or update.packet_capture is not None or update.transfer_channel is not None or update.channel_deploy or update.rf_scan is not None or update.snmp is not None or update.hardware_reset is not None or update.roaming is not None or update.band_steering is not None or update.lldp is not None or update.common is not None or update.time_zone is not None or update.lan_ip is not None or update.lan_ipv6 is not None or update.management_vlan is not None or update.acl is not None or update.url_filter is not None or update.ssid_rate_limits is not None or update.portal_logout_domain is not None)
        changed = False
        capabilities = self._detect()
        ports = (self._platform_ports if has_platform else ()) + (self._command_ports if has_commands else ())
        # Checks that must pass before any port changes the AP (a portal SSID
        # must not be written when its portal cannot be enforced).
        for port in ports:
            preflight = getattr(port, "preflight", None)
            if preflight is not None and (error := preflight(update, capabilities)):
                return ApplyConfigurationResult(False, False, "; ".join(filter(None, (error, unsupported))))
        soft_errors: list[str] = []
        for port in ports:
            result = port.reconcile(update, capabilities)
            # A refused port may still have changed the AP (the UCI adapter
            # removes an open SSID it refuses), so count it before stopping.
            changed = changed or result.changed
            if not result.applied:
                return ApplyConfigurationResult(False, changed, "; ".join(filter(None, (result.error, unsupported))))
            if result.error:
                soft_errors.append(result.error)
        errors = list(soft_errors)
        if update.ack_only_keys:
            keys = ",".join(update.ack_only_keys)
            if self._allow_ack_only_config:
                log.warning("Acknowledging controller-side AP config without local OpenWrt changes: %s", keys)
            else:
                errors.append(f"ack-only control-plane keys require OMADA_LAB_ACK_CONTROL_PLANE_CONFIG=true: {keys}")
        if unsupported:
            errors.append(unsupported)
        if errors:
            if changed and len(errors) > len(soft_errors):
                errors.append("supported domains were applied first")
            failed_keys: tuple[str, ...] = ()
            if not soft_errors:
                failed_keys = tuple(update.unhandled_keys) + (
                    () if self._allow_ack_only_config else tuple(update.ack_only_keys)
                )
            return ApplyConfigurationResult(False, changed, "; ".join(errors), failed_keys)
        return ApplyConfigurationResult(True, changed)
