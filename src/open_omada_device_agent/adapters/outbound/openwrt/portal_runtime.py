"""Runtime wiring for captive portal enforcement."""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .... import config
from ....application.commands import ApplyDeviceConfigurationCommand
from ....contexts.portal.domain import PortalConfiguration, PortalFreePolicy
from .uci import active_wlans
from .command_runner import CommandRunner, SubprocessRunner
from ....application.contracts import PlatformCapabilities
from .opennds import OpenNdsPortalAdapter, opennds_portal_policy_from_omada_config
from .portal_enforcement import NftablesPortalAdapter, PortalPolicy

log = logging.getLogger("open_omada.portal")


@dataclass(frozen=True)
class PortalRuntimeResult:
    applied: bool
    changed: bool = False
    error: str = ""


class OpenWrtPortalRuntime:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        interface: str | None = None,
        redirect_port: int | None = None,
        controller_host: Callable[[], str | None] = lambda: None,
        portal_ports: Callable[[], tuple[int | None, int | None]] = lambda: (None, None),
        portal_network: str = "",
        lan_interface: str = "lan",
    ) -> None:
        self._runner = runner
        self._controller_host = controller_host
        # Where the wireless adapter puts a portal SSID: the untagged LAN
        # without a portal network.
        self._ssid_network = portal_network or lan_interface
        self._portal_ports = portal_ports
        self._opennds_applied: dict[str, str] = {}
        # The portal policy from the last SET that carried one (every full
        # sync does). A SET that only adds a
        # portal SSID carries no policy, and a full sync with no portal SSID
        # leaves openNDS as it was. Without this, openNDS kept a redirect to
        # the controller it had before (Observed, 2026-12-12).
        self._free_policy: PortalFreePolicy | None = None
        self._portal_configs: tuple[PortalConfiguration, ...] = ()
        self._interface = config.PORTAL_INTERFACE if interface is None else interface
        self._redirect_port = (
            config.PORTAL_REDIRECT_PORT if redirect_port is None else redirect_port
        )

    def _opennds(self) -> OpenNdsPortalAdapter:
        return OpenNdsPortalAdapter(
            self._runner, controller_host=self._controller_host, applied=self._opennds_applied
        )

    def preflight(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> str | None:
        """Refuse a portal SSID before any port writes it.

        The UCI adapter runs first; checking only in reconcile() would leave
        the portal SSID broadcasting with nothing enforcing the portal.
        """
        if capabilities.has_opennds and _needs_portal_runtime(update, capabilities):
            opennds = self._opennds()
            return opennds.uplink_capture_error() or self._placement_error(opennds) or opennds.guest_guard_error()
        return None

    def _placement_error(self, opennds: OpenNdsPortalAdapter) -> str | None:
        """Why openNDS would not see the clients of a portal SSID."""
        runner = self._runner or SubprocessRunner()
        shown = runner.run(["uci", "-q", "get", f"network.{self._ssid_network}.device"])
        device = shown.stdout.strip() if shown.returncode == 0 else ""
        gateway = opennds.gateway_interface()
        if device == gateway:
            return None
        return (
            f"portal SSIDs join network {self._ssid_network} on {device or 'an unknown bridge'}, but openNDS "
            f"works on {gateway}: guests would be online with no login page. Set OMADA_PORTAL_NETWORK and "
            "OMADA_OPENNDS_INTERFACE to the same guest network."
        )

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> PortalRuntimeResult:
        needs_portal_wlan = _needs_portal_runtime(update, capabilities)
        carries_policy = update.portal_free_policy is not None or bool(update.portal_configs)
        if carries_policy:
            self._free_policy = update.portal_free_policy
            self._portal_configs = tuple(update.portal_configs)
        needs_opennds_policy = capabilities.has_opennds and (
            carries_policy
            # Rebuild from the stored policy so the redirect follows the
            # controller that manages the AP now.
            or (needs_portal_wlan and bool(self._controller_host()))
        )
        if not needs_portal_wlan and not needs_opennds_policy:
            return PortalRuntimeResult(applied=True, changed=False)
        if needs_portal_wlan and not capabilities.supports_portal:
            return PortalRuntimeResult(
                applied=False,
                error="portal requested but platform capability is disabled",
            )
        if capabilities.has_opennds:
            if not needs_portal_wlan and (reason := self._opennds().uplink_capture_error()):
                # Full syncs always carry the free policy and portal list, even
                # on an AP without a portal SSID. With openNDS on the uplink
                # there is nothing to enforce them on, so this is not an error.
                log.info("Portal policy not applied to openNDS (no portal SSID): %s", reason)
                return PortalRuntimeResult(applied=True, changed=False)
            if not needs_opennds_policy:
                started = self._opennds().ensure_running()
                if not started.applied:
                    return PortalRuntimeResult(applied=False, error=started.error)
                return PortalRuntimeResult(applied=True, changed=started.changed)
            result = self._opennds().apply(
                opennds_portal_policy_from_omada_config(
                    free_policy=self._free_policy,
                    portal_configs=self._portal_configs,
                    controller_host=self._controller_host(),
                    portal_ports=self._portal_ports(),
                )
            )
            if not result.applied:
                return PortalRuntimeResult(applied=False, error=result.error)
            return PortalRuntimeResult(applied=True, changed=result.changed)
        if not capabilities.has_nft:
            return PortalRuntimeResult(applied=False, error="portal enforcement requires nft")
        if not self._interface:
            return PortalRuntimeResult(applied=False, error="OMADA_PORTAL_INTERFACE is required")

        policy = PortalPolicy(
            interface=self._interface,
            redirect_port=self._redirect_port,
            walled_garden_ipv4=_walled_garden_ipv4(update.portal_free_policy),
        )
        result = NftablesPortalAdapter(self._runner).apply(policy, ())
        if not result.applied:
            return PortalRuntimeResult(applied=False, error=result.error)
        return PortalRuntimeResult(applied=True, changed=True)


def _needs_portal_runtime(
    update: ApplyDeviceConfigurationCommand,
    capabilities: PlatformCapabilities,
) -> bool:
    wlans = active_wlans(update, capabilities)
    return any(wlan.portal.enabled for wlan in wlans)


def _walled_garden_ipv4(policy: PortalFreePolicy | None) -> tuple[str, ...]:
    if policy is None:
        return ()
    addresses = []
    for raw_rule in _iter_rules(policy.layer2_rules):
        if address := _ipv4_from_rule(raw_rule):
            addresses.append(address)
    return tuple(dict.fromkeys(addresses))


def _iter_rules(rules: Iterable[Mapping[str, Any]]) -> Iterable[Mapping[str, Any]]:
    for rule in rules:
        yield rule
        raw_children = rule.get("children") or rule.get("entries") or ()
        if isinstance(raw_children, Iterable) and not isinstance(raw_children, (str, bytes)):
            for child in raw_children:
                if isinstance(child, Mapping):
                    yield child


def _ipv4_from_rule(rule: Mapping[str, Any]) -> str | None:
    for key in ("value", "ip", "ipAddress", "address", "dstIp", "dst"):
        raw = rule.get(key)
        if raw is None:
            continue
        try:
            address = ipaddress.ip_address(str(raw))
        except ValueError:
            continue
        if address.version == 4:
            return str(address)
    return None
