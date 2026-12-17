"""openNDS integration for captive portal state observations."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import ipaddress
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import ParseResult, urlparse

from .... import config
from ....contexts.portal.domain import PortalConfiguration, PortalFreePolicy
from ....contexts.clients.domain import ClientPortalState, WirelessClientState
from ....shared.domain import MacAddress
from .addresses import is_plain_ip
from .command_runner import CommandRunner, SubprocessRunner
from ....application.contracts import PlatformCapabilities
from .capabilities import detect_platform_capabilities
from .guest_guard import ensure_guest_guard_loaded
from .opennds_themespec import build_openomada_redirect_themespec
from .vlan_bridge import LAN_BRIDGE

log = logging.getLogger("open_omada.opennds")


OPENNDS_STATE_MAP = {
    "authenticated": ClientPortalState.AUTHENTICATED,
    "trusted": ClientPortalState.AUTHENTICATED,
    "preauthenticated": ClientPortalState.UNAUTHENTICATED,
    "preauth": ClientPortalState.UNAUTHENTICATED,
    "blocked": ClientPortalState.BLOCKED,
}


OPENOMADA_THEMESPEC_PATH = "/usr/lib/opennds/theme_openomada_redirect.sh"


@dataclass(frozen=True)
class OpenNdsPortalPolicy:
    walled_garden_fqdns: tuple[str, ...] = ()
    preauthenticated_user_rules: tuple[str, ...] = ()
    walled_garden_ports: tuple[int, ...] = (80, 443, 8088, 8843)
    portal_redirect_url: str | None = None
    landing_page_url: str | None = None
    default_ssid_name: str | None = None
    ap_mac: str | None = None
    site_id: str | None = None
    site_name: str | None = None


@dataclass(frozen=True)
class OpenNdsPortalResult:
    applied: bool
    changed: bool = False
    error: str = ""


def default_route_device(runner: CommandRunner) -> str | None:
    """Device of the IPv4 default route (the AP's uplink), if any."""
    try:
        result = runner.run(["ip", "-4", "route", "show", "default"])
    except OSError:
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"\bdev\s+(\S+)", result.stdout or "")
    return match.group(1) if match else None


def uplink_device(runner: CommandRunner, controller_host: str | None = None) -> str | None:
    """The AP's uplink: the default route's device or, without a default route
    (an AP on a network with no internet), the device of the route to the
    controller. None if neither is known."""
    device = default_route_device(runner)
    if device is not None:
        return device
    return controller_route_device(runner, controller_host)


def controller_route_device(runner: CommandRunner, controller_host: str | None) -> str | None:
    """Device of the route to the controller, when its address is known."""
    if not controller_host:
        return None
    try:
        address = str(ipaddress.ip_address(controller_host))
    except ValueError:
        return None  # a host name; no DNS lookup for this
    try:
        result = runner.run(["ip", "-4", "route", "get", address])
    except OSError:
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"\bdev\s+(\S+)", result.stdout or "")
    return match.group(1) if match else None


_VLAN_BRIDGE = re.compile(r"^br-ovlan\d+$")


def protected_devices(runner: CommandRunner, controller_host: str | None = None) -> tuple[str, ...]:
    """Devices openNDS must never capture: the default route's device and
    the device of the route to the controller. They differ when the
    controller is on the LAN and the internet is behind another port. Empty
    when neither is known."""
    devices = [default_route_device(runner), controller_route_device(runner, controller_host)]
    # With a management VLAN on, the uplink is br-ovlan<id>, whose port
    # br-lan.<id> rides on br-lan's ports. br-lan then carries the uplink too.
    if any(device and _VLAN_BRIDGE.match(device) for device in devices):
        devices.append(LAN_BRIDGE)
    return tuple(dict.fromkeys(device for device in devices if device))


def uplink_capture_message(interface: str, uplink: str | None = None) -> str:
    if uplink is None:
        return (
            f"openNDS not started on {interface}: the AP has no default route and "
            "no route to a known controller address yet, so it cannot tell whether "
            "that interface is its uplink. Portal SSIDs "
            "need a routed guest network (OMADA_PORTAL_NETWORK, "
            "OMADA_OPENNDS_INTERFACE); the agent retries when the controller "
            "sends the portal again."
        )
    return (
        f"openNDS gateway interface {interface} is the AP's uplink (it carries the "
        "default route or the route to the controller): the "
        "uplink router would be treated as an unauthenticated portal client and "
        "the AP would lose its controller connection. Put portal SSIDs on a "
        "routed guest network (OMADA_PORTAL_NETWORK, OMADA_OPENNDS_INTERFACE)."
    )


OPENNDS_DEFAULT_GATEWAY = "br-lan"


class OpenNdsPortalAdapter:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        controller_host: Callable[[], str | None] = lambda: None,
        applied: dict[str, str] | None = None,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._controller_host = controller_host
        # What the last successful apply() wrote, kept by the caller across
        # adapter instances so an unchanged policy does not restart openNDS.
        self._applied = applied if applied is not None else {}

    def uplink_capture_error(self) -> str | None:
        """Why openNDS must not run here, or None when its gateway is safe."""
        interface = self.gateway_interface()
        protected = protected_devices(self._runner, self._controller_host())
        if not protected:
            return uplink_capture_message(interface, None)
        if interface in protected:
            return uplink_capture_message(interface, interface)
        return None

    def guest_guard_error(self) -> str | None:
        """Why guests could reach the AP's own services, or None when they cannot."""
        return ensure_guest_guard_loaded(self._runner, self.gateway_interface())

    def apply(self, policy: OpenNdsPortalPolicy) -> OpenNdsPortalResult:
        if error := self.uplink_capture_error():
            return OpenNdsPortalResult(applied=False, error=error)
        if error := self.guest_guard_error():
            return OpenNdsPortalResult(applied=False, error=error)
        delete_commands = [
            ["uci", "-q", "delete", "opennds.@opennds[0].walledgarden_fqdn_list"],
            ["uci", "-q", "delete", "opennds.@opennds[0].walledgarden_port_list"],
            ["uci", "-q", "delete", "opennds.@opennds[0].preauthenticated_users"],
            ["uci", "-q", "delete", "opennds.@opennds[0].themespec_path"],
        ]
        commands = []
        commands.extend(
            [
                "uci",
                "add_list",
                f"opennds.@opennds[0].walledgarden_fqdn_list={fqdn}",
            ]
            for fqdn in policy.walled_garden_fqdns
        )
        if policy.walled_garden_fqdns:
            ports = " ".join(str(port) for port in policy.walled_garden_ports)
            commands.append(
                [
                    "uci",
                    "add_list",
                    f"opennds.@opennds[0].walledgarden_port_list={ports}",
                ]
            )
        commands.extend(
            [
                "uci",
                "add_list",
                f"opennds.@opennds[0].preauthenticated_users={rule}",
            ]
            for rule in policy.preauthenticated_user_rules
        )
        themespec = build_openomada_redirect_themespec(policy) if policy.portal_redirect_url else ""
        # Every full sync carries the portal policy. Restarting openNDS logs
        # the guests out (Inferred), so do it only when something changed.
        fingerprint = hashlib.sha256(repr((commands, themespec)).encode()).hexdigest()
        if self._applied.get("policy") == fingerprint and self._is_running():
            return OpenNdsPortalResult(applied=True, changed=False)
        self._applied.pop("policy", None)
        if policy.portal_redirect_url:
            write_result = self._runner.run(
                ["tee", OPENOMADA_THEMESPEC_PATH],
                input_text=themespec,
            )
            if write_result.returncode != 0:
                return OpenNdsPortalResult(
                    applied=False,
                    error=(
                        write_result.stderr
                        or write_result.stdout
                        or "openNDS ThemeSpec write failed"
                    ).strip(),
                )
            chmod_result = self._runner.run(["chmod", "0644", OPENOMADA_THEMESPEC_PATH])
            if chmod_result.returncode != 0:
                return OpenNdsPortalResult(
                    applied=False,
                    error=(
                        chmod_result.stderr
                        or chmod_result.stdout
                        or "openNDS ThemeSpec chmod failed"
                    ).strip(),
                )
            commands.append(["uci", "set", "opennds.@opennds[0].login_option_enabled=3"])
            commands.append(
                [
                    "uci",
                    "set",
                    f"opennds.@opennds[0].themespec_path={OPENOMADA_THEMESPEC_PATH}",
                ]
            )
        else:
            commands.append(["uci", "set", "opennds.@opennds[0].login_option_enabled=1"])
        commands.append(["uci", "set", "opennds.@opennds[0].gatewayfqdn=disable"])
        commands.append(["uci", "set", "opennds.@opennds[0].allow_preemptive_authentication=0"])
        commands.append(["uci", "commit", "opennds"])
        commands.append(["/etc/init.d/opennds", "restart"])

        for command in delete_commands:
            self._runner.run(command)
        for command in commands:
            result = self._runner.run(command)
            if result.returncode != 0:
                return OpenNdsPortalResult(
                    applied=False,
                    error=(result.stderr or result.stdout or f"{command[0]} failed").strip(),
                )
        self._applied["policy"] = fingerprint
        return OpenNdsPortalResult(applied=True, changed=True)

    def _is_running(self) -> bool:
        return self._runner.run(["ndsctl", "status"]).returncode == 0


    def ensure_running(self) -> OpenNdsPortalResult:
        """Start openNDS if it is not running.

        openNDS exits when its bridge has no carrier; a guest bridge only comes
        up once a portal SSID is attached, so the first portal SSID SET has to
        start it.
        """
        # Also for a running openNDS: something may have removed the table.
        guard_error = self.guest_guard_error()
        if guard_error:
            return OpenNdsPortalResult(applied=False, error=guard_error)
        status = self._runner.run(["ndsctl", "status"])
        if status.returncode == 0:
            return OpenNdsPortalResult(applied=True, changed=False)
        if error := self.uplink_capture_error():
            return OpenNdsPortalResult(applied=False, error=error)
        result = self._runner.run(["/etc/init.d/opennds", "restart"])
        if result.returncode != 0:
            return OpenNdsPortalResult(
                applied=False,
                error=(result.stderr or result.stdout or "openNDS restart failed").strip(),
            )
        return OpenNdsPortalResult(applied=True, changed=True)

    def gateway_interface(self) -> str:
        """The bridge openNDS captures.

        Unset means openNDS falls back to its built-in default, br-lan
        (Inferred from the openNDS defaults), which is the uplink on a dumb AP.
        """
        return self._configured_gateway() or OPENNDS_DEFAULT_GATEWAY

    def _configured_gateway(self) -> str:
        try:
            result = self._runner.run(["uci", "-q", "get", "opennds.@opennds[0].gatewayinterface"])
        except OSError:
            return ""
        return (result.stdout or "").strip() if result.returncode == 0 else ""

class OpenNdsClientTelemetry:
    def __init__(self, runner: CommandRunner | None = None) -> None:
        self._runner = runner or SubprocessRunner()

    def collect(self) -> tuple[WirelessClientState, ...]:
        try:
            result = self._runner.run(["ndsctl", "json"])
        except OSError:
            return ()
        if result.returncode != 0 or not result.stdout.strip():
            return ()
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return ()
        if not isinstance(payload, Mapping):
            return ()
        return opennds_clients_from_json(payload)


def collect_opennds_clients(
    *,
    capabilities: PlatformCapabilities | None = None,
    runner: CommandRunner | None = None,
) -> tuple[WirelessClientState, ...]:
    detected = capabilities or detect_platform_capabilities()
    if detected.platform != "openwrt" or not detected.has_opennds:
        return ()
    return OpenNdsClientTelemetry(runner).collect()


def opennds_clients_from_json(payload: Mapping[str, Any]) -> tuple[WirelessClientState, ...]:
    raw_clients = payload.get("clients")
    if not isinstance(raw_clients, Mapping):
        return ()

    clients: list[WirelessClientState] = []
    for raw_mac, raw_client in raw_clients.items():
        if not isinstance(raw_client, Mapping):
            continue
        mac = _mac(raw_client.get("mac"), raw_mac)
        if mac is None:
            continue
        clients.append(
            WirelessClientState(
                mac=mac,
                ipv4=_optional_str(raw_client.get("ip")),
                portal_state=_portal_state(raw_client.get("state")),
                rx_bytes=_optional_int(raw_client.get("download_this_session")) or 0,
                tx_bytes=_optional_int(raw_client.get("upload_this_session")) or 0,
            )
        )
    return tuple(sorted(clients, key=lambda client: client.mac))


def opennds_portal_policy_from_free_policy(
    policy: PortalFreePolicy | None,
) -> OpenNdsPortalPolicy:
    if policy is None:
        return OpenNdsPortalPolicy()
    return OpenNdsPortalPolicy(
        walled_garden_fqdns=_portal_free_policy_fqdns(policy),
        preauthenticated_user_rules=_portal_free_policy_preauth_rules(policy),
    )


def opennds_portal_policy_from_omada_config(
    *,
    free_policy: PortalFreePolicy | None,
    portal_configs: tuple[PortalConfiguration, ...] = (),
    controller_host: str | None = None,
    portal_ports: tuple[int | None, int | None] = (None, None),
    device_mac: str | None = None,
    site_id: str | None = None,
    site_name: str | None = None,
) -> OpenNdsPortalPolicy:
    base = opennds_portal_policy_from_free_policy(free_policy)
    redirect_url = _portal_redirect_url(
        free_policy=free_policy,
        portal_configs=portal_configs,
        controller_host=controller_host or "",
        portal_ports=portal_ports,
    )
    fqdns, preauth_rules = _allow_portal_host(
        redirect_url, base.walled_garden_fqdns, base.preauthenticated_user_rules
    )
    return OpenNdsPortalPolicy(
        walled_garden_fqdns=fqdns,
        preauthenticated_user_rules=preauth_rules,
        walled_garden_ports=base.walled_garden_ports,
        portal_redirect_url=redirect_url,
        landing_page_url=_portal_landing_page_url(portal_configs),
        default_ssid_name=_portal_default_ssid_name(portal_configs),
        ap_mac=_portal_ap_mac(config.MAC if device_mac is None else device_mac),
        site_id=_portal_site_id(
            portal_configs=portal_configs,
            configured_site_id=config.SITE_ID if site_id is None else site_id,
        ),
        site_name=_portal_site_name(
            portal_configs=portal_configs,
            configured_site_name=config.SITE_NAME if site_name is None else site_name,
        ),
    )


def _portal_free_policy_fqdns(policy: PortalFreePolicy) -> tuple[str, ...]:
    fqdns = []
    for rule in _iter_rules(policy.url_rules):
        host = _host_from_rule(rule)
        if host is not None:
            fqdns.append(host)
    return tuple(dict.fromkeys(fqdns))


def _portal_free_policy_preauth_rules(policy: PortalFreePolicy) -> tuple[str, ...]:
    rules = []
    for raw_rule in _iter_rules(policy.layer2_rules):
        if target := _network_from_rule(raw_rule):
            rules.append(f"allow all to {target}")
    return tuple(dict.fromkeys(rules))


def _allow_portal_host(
    redirect_url: str | None,
    fqdns: tuple[str, ...],
    preauth_rules: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Let clients reach the login page before they log in.

    On a routed guest network the controller is a forwarded destination, and
    openNDS rejects it for preauthenticated clients unless it is allowed.
    """
    if not redirect_url:
        return fqdns, preauth_rules
    parsed = _parse_url(redirect_url)
    host = parsed.hostname if parsed is not None else None
    if parsed is None or not host:
        return fqdns, preauth_rules
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not is_plain_ip(host):
        if not _HOSTNAME.fullmatch(host):
            log.warning("Portal login page host %r is not a plain host name; not allowed before login", host)
            return fqdns, preauth_rules
        return tuple(dict.fromkeys((*fqdns, host))), preauth_rules
    rule = f"allow tcp port {port} to {host}"
    return fqdns, tuple(dict.fromkeys((*preauth_rules, rule)))


def _portal_redirect_url(
    *,
    free_policy: PortalFreePolicy | None,
    portal_configs: tuple[PortalConfiguration, ...],
    controller_host: str,
    portal_ports: tuple[int | None, int | None] = (None, None),
) -> str | None:
    for portal_config in portal_configs:
        for raw_url in (
            portal_config.external_portal_server,
            portal_config.ext_auth_server,
        ):
            normalized = _normal_portal_url(raw_url)
            if normalized is not None:
                return normalized
    if free_policy is not None:
        for rule in _iter_rules(free_policy.url_rules):
            normalized = _normal_portal_url(
                rule.get("url") or rule.get("host") or rule.get("value"),
                require_portal_path=True,
            )
            if normalized is not None:
                return normalized
    for portal_config in portal_configs:
        normalized = _normal_portal_url(
            portal_config.redirect_url if portal_config.redirect is not False else None
        )
        if normalized is not None:
            return normalized
    host = (controller_host or "").strip()
    if not host:
        return None
    parsed = _parse_url(host if "://" in host else f"//{host}")
    hostname = parsed.hostname if parsed is not None else None
    if parsed is None or not hostname:
        return None
    scheme = parsed.scheme or "http"
    # The controller's portal ports from SYSTEM_NEGOTIATION; 8088 and 8843
    # are its defaults. A Docker controller may use others (18088 seen).
    http_port, https_port = portal_ports
    port = parsed.port or (
        (https_port or 8843) if scheme == "https" else (http_port or 8088)
    )
    return f"{scheme}://{hostname}:{port}/portal/entry"


def _portal_landing_page_url(portal_configs: tuple[PortalConfiguration, ...]) -> str | None:
    for portal_config in portal_configs:
        if portal_config.redirect is False:
            continue
        normalized = _normal_portal_url(portal_config.redirect_url)
        if normalized is not None:
            return normalized
    return None


def _portal_default_ssid_name(portal_configs: tuple[PortalConfiguration, ...]) -> str | None:
    for portal_config in portal_configs:
        for ssid in portal_config.ssid_list:
            normalized = str(ssid).strip()
            if normalized:
                return normalized
    return None


def _portal_ap_mac(value: object) -> str | None:
    try:
        return MacAddress(str(value)).omada
    except ValueError:
        return None


def _portal_site_id(
    *,
    portal_configs: tuple[PortalConfiguration, ...],
    configured_site_id: str,
) -> str | None:
    for portal_config in portal_configs:
        normalized = (portal_config.site_id or "").strip()
        if normalized:
            return normalized
    normalized = configured_site_id.strip()
    return normalized or None


def _portal_site_name(
    *,
    portal_configs: tuple[PortalConfiguration, ...],
    configured_site_name: str,
) -> str | None:
    for portal_config in portal_configs:
        normalized = (portal_config.site_name or "").strip()
        if normalized:
            return normalized
    normalized = configured_site_name.strip()
    return normalized or None


def _normal_portal_url(
    value: object,
    *,
    require_portal_path: bool = False,
) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    parsed = _parse_url(raw if "://" in raw else f"https://{raw}")
    if parsed is None or parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    path = parsed.path or ""
    if require_portal_path and "portal" not in path.lower():
        return None
    return parsed.geturl()


# Letters, digits, dot, hyphen and underscore, plus "*" for a wildcard entry.
# Anything else (a space, a quote, shell characters) is not a host name.
_HOSTNAME = re.compile(r"[A-Za-z0-9*_.-]{1,253}")


def _parse_url(text: str) -> ParseResult | None:
    """``urlparse`` that returns None for text it cannot read.

    ``urlparse`` raises ValueError for an unclosed IPv6 bracket, and reading
    ``.port`` raises it for a port that is not a number from 0 to 65535. The
    text comes from the controller, so neither may stop the SET.
    """
    try:
        parsed = urlparse(text)
        _ = parsed.port  # reading it checks it
    except ValueError:
        return None
    return parsed


def _iter_rules(rules: tuple[Mapping[str, Any], ...]) -> tuple[Mapping[str, Any], ...]:
    collected: list[Mapping[str, Any]] = []
    for rule in rules:
        collected.append(rule)
        raw_children = rule.get("children") or rule.get("entries") or ()
        if isinstance(raw_children, tuple | list):
            collected.extend(
                child for child in raw_children if isinstance(child, Mapping)
            )
    return tuple(collected)


def _host_from_rule(rule: Mapping[str, Any]) -> str | None:
    raw = rule.get("url") or rule.get("host") or rule.get("value")
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    parsed = _parse_url(value if "://" in value else f"//{value}")
    if parsed is None:
        return None
    host = (parsed.hostname or "").strip(".").lower()
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if _HOSTNAME.fullmatch(host):
            return host
        log.warning("Portal walled garden: skipping %r, not a plain host name", host)
    return None


def _network_from_rule(rule: Mapping[str, Any]) -> str | None:
    raw = rule.get("dstIp") or rule.get("value") or rule.get("ip") or rule.get("address")
    if raw is None:
        return None
    mask = rule.get("dstMask") or rule.get("mask")
    try:
        if mask is not None:
            return str(ipaddress.ip_network(f"{raw}/{mask}", strict=False))
        address = ipaddress.ip_address(str(raw))
    except ValueError:
        return None
    if address.version != 4:
        return None
    return str(address)


def _mac(*values: object) -> str | None:
    for value in values:
        if value is None:
            continue
        try:
            return MacAddress(str(value)).value
        except ValueError:
            continue
    return None


def _portal_state(value: object) -> ClientPortalState:
    if value is None:
        return ClientPortalState.UNKNOWN
    return OPENNDS_STATE_MAP.get(
        str(value).strip().lower(),
        ClientPortalState.UNKNOWN,
    )


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return max(0, int(float(str(value))))
    except ValueError:
        return None
