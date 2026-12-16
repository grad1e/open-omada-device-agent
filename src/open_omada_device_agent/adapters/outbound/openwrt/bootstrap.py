"""OpenWrt startup bootstrap for AP runtime prerequisites."""
from __future__ import annotations

import ipaddress
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from ....application.contracts import PlatformCapabilities
from .guest_guard import GUARD_DIR, GUARD_PATH, LOGOUT_PORT, RequiredGuard, guest_guard_script, users_to_router_lines
from .opennds import protected_devices, uplink_capture_message, uplink_device
from .uci_radio import assign_radio_bands, usable_channels
from .uci_syntax import uci_quote
from .command_runner import CommandRunner, SubprocessRunner
from .uci_batch import run_uci_batch


log = logging.getLogger("open_omada.openwrt.bootstrap")


# Default names of the guest network (OMADA_OPENWRT_BOOTSTRAP_GUEST).
GUEST_NETWORK = "guest"
GUEST_BRIDGE = "br-guest"


@dataclass(frozen=True)
class OpenWrtBootstrapConfig:
    enabled: bool = True
    ensure_lan: bool = True
    lan_interface: str = "lan"
    lan_bridge: str = "br-lan"
    lan_ipaddr: str = "192.168.1.1/24"
    ensure_opennds: bool = True
    opennds_gateway_port: int = 2050
    opennds_gateway_name: str = "OpenOmada-AP"
    enable_wan_management: bool = False
    wan_zone: str = "wan"
    wifi_country: str = ""
    opennds_interface: str = ""
    # Build a routed guest network for portal SSIDs (OMADA_OPENWRT_BOOTSTRAP_GUEST).
    ensure_guest: bool = False
    guest_interface: str = GUEST_NETWORK
    guest_bridge: str = GUEST_BRIDGE
    guest_ipaddr: str = "10.77.0.1/24"


@dataclass(frozen=True)
class OpenWrtBootstrapResult:
    applied: bool
    changed: bool = False
    warnings: tuple[str, ...] = ()
    command_count: int = 0
    wireless_changed: bool = False


# Section names the agent owns in network, dhcp and firewall for the guest
# network. Existing sections with the same role are reused instead.
GUEST_DEVICE_SECTION = "openomada_guest_dev"
GUEST_ZONE_SECTION = "openomada_guest"
GUEST_FORWARD_SECTION = "openomada_guest_fwd"
GUEST_NAT_SECTION = "openomada_guest_nat"
GUEST_RULE_SECTIONS = (
    ("openomada_guest_dhcp", "Allow-Guest-DHCP", "udp", "67-68"),
    ("openomada_guest_dns", "Allow-Guest-DNS", "tcp udp", "53"),
)
GUEST_PORTAL_RULE_SECTION = "openomada_guest_portal"
# How long netifd gets to bring the new bridge up before the agent checks
# that the uplink is still there.
GUEST_SETTLE_SECONDS = 3.0

# How long to wait for the kernel to apply a new Wi-Fi country after
# `wifi reload`; capabilities read earlier still show the old channel list.
REGDOMAIN_WAIT_SECONDS = 10.0
REGDOMAIN_POLL_SECONDS = 0.5
# `wifi reload` with a radio up applies the country within about 1 s
# (Observed: JioRouter AX6000); give it this long before `iw reg set`.
REGDOMAIN_RELOAD_SECONDS = 3.0


class OpenWrtStartupBootstrap:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        config: OpenWrtBootstrapConfig | None = None,
        sleep: Callable[[float], None] = time.sleep,
        controller_host: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._config = config or OpenWrtBootstrapConfig()
        self._controller_host = controller_host
        self._sleep = sleep
        # True once the guest network exists and is safe to use.
        self.guest_ready = False

    def apply(self, capabilities: PlatformCapabilities) -> OpenWrtBootstrapResult:
        if capabilities.platform != "openwrt":
            return OpenWrtBootstrapResult(applied=True)
        if not self._config.enabled:
            # The DHCP check only reads, so it runs with the bootstrap off too.
            dhcp_warning = self._lan_dhcp_server_warning() if capabilities.has_uci else None
            if dhcp_warning:
                log.warning(dhcp_warning)
            return OpenWrtBootstrapResult(applied=True, warnings=(dhcp_warning,) if dhcp_warning else ())
        if not capabilities.has_uci:
            return OpenWrtBootstrapResult(
                applied=True,
                warnings=("OpenWrt bootstrap skipped because uci is not available",),
            )

        changed = False
        command_count = 0
        warnings: list[str] = []

        if self._config.ensure_lan:
            result = self._ensure_lan_bridge()
            changed = changed or result.changed
            command_count += result.command_count
            warnings.extend(result.warnings)

        if self._config.enable_wan_management:
            result = self._ensure_wan_management()
            changed = changed or result.changed
            command_count += result.command_count
            warnings.extend(result.warnings)

        if self._config.ensure_guest:
            result = self._ensure_guest_network()
            changed = changed or result.changed
            command_count += result.command_count
            warnings.extend(result.warnings)

        wifi = self._ensure_wifi_country()
        changed = changed or wifi.changed
        command_count += wifi.command_count
        warnings.extend(wifi.warnings)

        if self._config.ensure_opennds and capabilities.has_opennds:
            result = self._ensure_opennds()
            changed = changed or result.changed
            command_count += result.command_count
            warnings.extend(result.warnings)

        dhcp_warning = self._lan_dhcp_server_warning()
        if dhcp_warning:
            warnings.append(dhcp_warning)

        for warning in warnings:
            log.warning(warning)
        if changed:
            log.info("OpenWrt startup bootstrap applied %d command(s)", command_count)
        return OpenWrtBootstrapResult(
            applied=True,
            changed=changed,
            warnings=tuple(dict.fromkeys(warnings)),
            command_count=command_count,
            wireless_changed=wifi.changed,
        )

    def _ensure_guest_network(self) -> OpenWrtBootstrapResult:
        """Create the routed guest network that portal SSIDs join.

        It is a bridge with its own subnet, DHCP and a firewall zone that only
        lets clients reach DHCP, DNS and the openNDS port on the AP, and
        forwards (with NAT) to the LAN zone. The LAN zone itself is not
        changed, and existing guest sections are only added to, never
        rewritten. If a step fails, or the uplink or the route to the
        controller changes afterwards, the new sections are removed again.
        Sets ``self.guest_ready`` when the network is usable.
        """
        cfg = self._config
        name = cfg.guest_interface
        bridge = cfg.guest_bridge
        uplink = uplink_device(self._runner, self._controller_host())
        if uplink is None:
            return _warning(
                "Guest network not created: the AP has no default route and no "
                "route to the controller yet, so its uplink is unknown. The agent "
                "tries again at the next start."
            )
        if bridge in (uplink, cfg.lan_bridge) or name == cfg.lan_interface:
            return _warning(
                f"Guest network not created: {name} on {bridge} would be the LAN or "
                "the AP's uplink. Leave OMADA_PORTAL_NETWORK and "
                "OMADA_OPENNDS_INTERFACE empty, or point them at a separate network."
            )
        exists = self._uci_get(f"network.{name}") == "interface"
        if exists:
            device = self._uci_get(f"network.{name}.device")
            if device != bridge:
                return _warning(
                    f"Guest network not created: network {name!r} already exists "
                    f"on {device or 'no device'}, not {bridge}. Set "
                    "OMADA_PORTAL_NETWORK and OMADA_OPENNDS_INTERFACE to a network "
                    "you manage, or remove it."
                )
            address = self._existing_address(name)
            if address is None:
                return _warning(
                    f"Guest network not used: network {name!r} has no static IPv4 "
                    "address the agent can read."
                )
        else:
            try:
                address = ipaddress.ip_interface(cfg.guest_ipaddr)
            except ValueError:
                return _warning(
                    f"Guest network not created: {cfg.guest_ipaddr!r} is not an IPv4 "
                    "address with a prefix (OMADA_OPENWRT_GUEST_IPADDR, e.g. "
                    "10.77.0.1/24)."
                )
            if address.version != 4 or address.network.prefixlen > 24:
                return _warning(
                    f"Guest network not created: {cfg.guest_ipaddr} needs an IPv4 "
                    "prefix of /24 or shorter (the DHCP pool is .100 to .199)."
                )
        clash = self._address_clash(address.network, bridge)
        if clash:
            return _warning(
                f"Guest network not created: {address.network} overlaps {clash}. "
                "Set OMADA_OPENWRT_GUEST_IPADDR to a free subnet."
            )
        controller = self._controller_address()
        if controller is not None and controller in address.network:
            return _warning(
                f"Guest network not created: the controller {controller} is inside "
                f"{address.network}, so the AP would lose its route to it. Set "
                "OMADA_OPENWRT_GUEST_IPADDR to another subnet."
            )
        lan_zone = self._zone_for_network(cfg.lan_interface)
        if lan_zone is None:
            return _warning(
                "Guest network not created: no firewall zone holds the "
                f"{cfg.lan_interface!r} network, so guest traffic has nowhere to go."
            )
        owned = self._owned_guest_conflict(name, bridge, address.network)
        if owned:
            return _warning(
                f"Guest network not created: the agent's guest sections already serve {owned}. "
                f"Building {name} on {bridge} would rewrite them and break that network. "
                "Remove the openomada_guest* sections first, or set OMADA_PORTAL_NETWORK, "
                "OMADA_OPENNDS_INTERFACE and OMADA_OPENWRT_GUEST_IPADDR back."
            )
        controller_route = self._route_device(controller)

        created: list[tuple[str, str]] = []
        network: list[str] = []
        device = self._find_section_by_option("network", "name", bridge)
        if device is None:
            device = GUEST_DEVICE_SECTION
            self._append_owned_section(network, created, "network", device, "device")
            self._append_set_if_needed(network, "network", device, "type", "bridge")
            self._append_set_if_needed(network, "network", device, "name", bridge)
        self._append_set_if_needed(network, "network", device, "bridge_empty", "1")
        if not exists:
            self._append_owned_section(network, created, "network", name, "interface")
            self._append_set_if_needed(network, "network", name, "proto", "static")
            self._append_set_if_needed(network, "network", name, "device", bridge)
            self._append_set_if_needed(network, "network", name, "ipaddr", str(address))

        dhcp: list[str] = []
        if self._uci_get(f"dhcp.{name}") != "dhcp":
            self._append_owned_section(dhcp, created, "dhcp", name, "dhcp")
            self._append_set_if_needed(dhcp, "dhcp", name, "interface", name)
            self._append_set_if_needed(dhcp, "dhcp", name, "start", "100")
            self._append_set_if_needed(dhcp, "dhcp", name, "limit", "100")

        firewall: list[str] = []
        zone = self._zone_for_network(name)
        if zone is None:
            if self._find_zone(name) is not None:
                return _warning(
                    f"Guest network not created: a firewall zone named {name!r} "
                    f"exists but does not hold the {name!r} network."
                )
            section = GUEST_ZONE_SECTION
            self._append_owned_section(firewall, created, "firewall", section, "zone")
            for option, value in (
                ("name", name),
                ("network", name),
                ("input", "REJECT"),
                ("output", "ACCEPT"),
                ("forward", "REJECT"),
            ):
                self._append_set_if_needed(firewall, "firewall", section, option, value)
            zone = name
        forward = GUEST_FORWARD_SECTION
        self._append_owned_section(firewall, created, "firewall", forward, "forwarding")
        self._append_set_if_needed(firewall, "firewall", forward, "src", zone)
        self._append_set_if_needed(firewall, "firewall", forward, "dest", lan_zone)
        # A NAT section, not masq on the LAN zone: the LAN zone stays as it is.
        nat = GUEST_NAT_SECTION
        self._append_owned_section(firewall, created, "firewall", nat, "nat")
        for option, value in (
            ("name", "Guest-NAT"),
            ("src", lan_zone),
            ("src_ip", str(address.network)),
            ("target", "MASQUERADE"),
        ):
            self._append_set_if_needed(firewall, "firewall", nat, option, value)
        rules = (
            *GUEST_RULE_SECTIONS,
            (GUEST_PORTAL_RULE_SECTION, "Allow-Guest-Portal", "tcp",
             str(cfg.opennds_gateway_port)),
        )
        for section, label, proto, port in rules:
            self._append_owned_section(firewall, created, "firewall", section, "rule")
            for option, value in (
                ("name", label),
                ("src", zone),
                ("proto", proto),
                ("dest_port", port),
                ("target", "ACCEPT"),
            ):
                self._append_set_if_needed(firewall, "firewall", section, option, value)

        warnings: list[str] = []
        command_count = 0
        changed = False
        committed: set[str] = set()
        for config, lines, reload in (
            ("network", network, ("/etc/init.d/network", "reload")),
            ("dhcp", dhcp, ("/etc/init.d/dnsmasq", "reload")),
            ("firewall", firewall, ("/etc/init.d/firewall", "reload")),
        ):
            if not lines:
                continue
            result = self._run_batch(config, lines)
            command_count += result.command_count
            warnings.extend(result.warnings)
            if not result.changed:
                if changed:
                    count, removal = self._remove_sections(created, committed)
                    command_count += count
                    warnings.extend(removal)
                warnings.append(
                    f"Guest network not created: the {config} change failed, so "
                    "what was added is removed again."
                )
                return OpenWrtBootstrapResult(
                    applied=True, changed=changed, warnings=tuple(warnings),
                    command_count=command_count,
                )
            changed = True
            committed.add(config)
            run_result = self._runner.run(reload)
            command_count += 1
            if run_result.returncode != 0:
                warnings.append(_command_warning(reload, run_result))
        if not changed:
            self.guest_ready = True
            return OpenWrtBootstrapResult(
                applied=True, warnings=tuple(warnings), command_count=command_count
            )

        self._sleep(GUEST_SETTLE_SECONDS)
        lost = None
        if uplink_device(self._runner, self._controller_host()) != uplink:
            lost = f"the uplink {uplink} was gone"
        elif self._route_device(controller) != controller_route:
            lost = f"the route to the controller {controller} moved"
        if lost:
            count, removal = self._remove_sections(created, committed)
            warnings.extend(removal)
            warnings.append(f"Guest network removed again: {lost} after it was created.")
            return OpenWrtBootstrapResult(
                applied=True, changed=True, warnings=tuple(warnings),
                command_count=command_count + count,
            )
        self.guest_ready = True
        log.info("Guest network %s ready on %s (%s)", name, bridge, address)
        return OpenWrtBootstrapResult(
            applied=True, changed=True, warnings=tuple(warnings),
            command_count=command_count,
        )

    def _existing_address(self, name: str) -> ipaddress.IPv4Interface | None:
        """The static IPv4 address of an existing network, in either uci form."""
        if self._uci_get(f"network.{name}.proto") != "static":
            return None
        raw = self._uci_get(f"network.{name}.ipaddr").split()
        if not raw:
            return None
        value = raw[0]
        if "/" not in value:
            value = f"{value}/{self._uci_get(f'network.{name}.netmask') or '24'}"
        try:
            address = ipaddress.ip_interface(value)
        except ValueError:
            return None
        return address if address.version == 4 else None

    def _controller_address(self) -> ipaddress.IPv4Address | None:
        try:
            address = ipaddress.ip_address(self._controller_host() or "")
        except ValueError:
            return None  # a host name or not known yet; no DNS lookup for this
        return address if address.version == 4 else None

    def _route_device(self, address: ipaddress.IPv4Address | None) -> str | None:
        if address is None:
            return None
        result = self._runner.run(("ip", "-4", "route", "get", str(address)))
        if result.returncode != 0:
            return None
        match = re.search(r"\bdev\s+(\S+)", result.stdout or "")
        return match.group(1) if match else None

    def _address_clash(self, network: ipaddress.IPv4Network, bridge: str) -> str | None:
        """The first IPv4 address on another device that overlaps network."""
        result = self._runner.run(("ip", "-4", "-o", "addr", "show"))
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            match = re.search(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", line)
            if not match or match.group(1) == bridge:
                continue
            try:
                other = ipaddress.ip_interface(match.group(2)).network
            except ValueError:
                continue
            if other.overlaps(network):
                return f"{match.group(2)} on {match.group(1)}"
        return None

    def _firewall_zones(self) -> list[tuple[str, str, list[str]]]:
        """(section, name, networks) for every firewall zone."""
        result = self._runner.run(("uci", "-q", "show", "firewall"))
        if result.returncode != 0:
            return []
        zones: dict[str, dict] = {}
        for line in result.stdout.splitlines():
            match = re.match(r"^firewall\.([^.=]+)=zone$", line)
            if match:
                zones.setdefault(match.group(1), {"name": "", "networks": []})
                continue
            match = re.match(r"^firewall\.([^.=]+)\.(name|network)=(.*)$", line)
            if not match or match.group(1) not in zones:
                continue
            section, option, value = match.groups()
            if option == "name":
                zones[section]["name"] = value.strip("'")
            else:
                zones[section]["networks"] = re.findall(r"[^\s']+", value)
        return [(s, z["name"], z["networks"]) for s, z in zones.items()]

    def _zone_for_network(self, network: str) -> str | None:
        """Name of the firewall zone whose network list holds network."""
        for _section, name, networks in self._firewall_zones():
            if network in networks and name:
                return name
        return None

    def _find_zone(self, name: str) -> str | None:
        for section, zone_name, _networks in self._firewall_zones():
            if zone_name == name:
                return section
        return None

    def _append_owned_section(
        self,
        lines: list[str],
        created: list[tuple[str, str]],
        config: str,
        section: str,
        section_type: str,
    ) -> None:
        before = len(lines)
        self._append_section_if_needed(lines, config, section, section_type)
        if len(lines) > before:
            created.append((config, section))

    def _owned_guest_conflict(
        self, name: str, bridge: str, network: ipaddress.IPv4Network | ipaddress.IPv6Network
    ) -> str:
        """What the agent's fixed guest sections serve, if not this guest network.

        They have fixed names. A guest network built earlier for another
        name, bridge or subnet still owns them, and building this one would
        rewrite them in place (Observed: lab Jio, 2026-12-09: the old bridge
        lost its device section and openNDS could not start).
        """
        if self._find_section_by_option("network", "name", bridge) is None:
            owned_bridge = self._uci_get(f"network.{GUEST_DEVICE_SECTION}.name")
            if owned_bridge and owned_bridge != bridge:
                return f"bridge {owned_bridge}"
        if self._zone_for_network(name) is None:
            owned_zone = self._uci_get(f"firewall.{GUEST_ZONE_SECTION}.name")
            if owned_zone and owned_zone != name:
                return f"firewall zone {owned_zone}"
        owned_subnet = self._uci_get(f"firewall.{GUEST_NAT_SECTION}.src_ip")
        if owned_subnet and owned_subnet != str(network):
            return f"subnet {owned_subnet}"
        return ""

    def _remove_sections(
        self, created: list[tuple[str, str]], committed: set[str]
    ) -> tuple[int, list[str]]:
        """Delete the sections this run created, in the configs it committed."""
        count = 0
        warnings: list[str] = []
        for config, reload in (
            ("network", ("/etc/init.d/network", "reload")),
            ("dhcp", ("/etc/init.d/dnsmasq", "reload")),
            ("firewall", ("/etc/init.d/firewall", "reload")),
        ):
            lines = [f"delete {config}.{section}" for cfg, section in created if cfg == config]
            if not lines or config not in committed:
                continue
            result = self._run_batch(config, lines)
            if not result.changed:
                warnings.extend(result.warnings)
                warnings.append(
                    f"Could not remove the guest {config} sections: "
                    f"{', '.join(section for cfg, section in created if cfg == config)}."
                )
                count += 1
                continue
            reloaded = self._runner.run(reload)
            if reloaded.returncode != 0:
                warnings.append(_command_warning(reload, reloaded))
            count += 2
        return count, warnings

    def apply_wifi_country(self, country: str) -> OpenWrtBootstrapResult:
        """Set ``country`` on every radio and in the kernel (the site country)."""
        return self._ensure_wifi_country(country)

    def _ensure_wifi_country(self, country: str | None = None) -> OpenWrtBootstrapResult:
        radios = self._sections_of_type("wireless", "wifi-device")
        country = country or self._config.wifi_country
        if not country:
            missing = [r for r in radios if not self._uci_get(f"wireless.{r}.country")]
            if not missing:
                return OpenWrtBootstrapResult(applied=True)
            return OpenWrtBootstrapResult(
                applied=True,
                warnings=(
                    f"Wi-Fi radio(s) {', '.join(missing)} have no country code; the "
                    "controller does not send one, so channels it picks may be refused "
                    "and the radio may go down. Set OMADA_WIFI_COUNTRY (e.g. IN, US).",
                ),
            )
        lines: list[str] = []
        updated: list[str] = []
        for radio in radios:
            before = len(lines)
            self._append_set_if_needed(lines, "wireless", radio, "country", country)
            if len(lines) > before:
                updated.append(radio)
        warnings: tuple[str, ...] = ()
        command_count = 0
        changed = False
        if lines:
            result = self._run_batch("wireless", lines)
            if not result.changed:
                return result
            changed = True
            command_count += result.command_count
            log.info("Set Wi-Fi country %s on %s", country, ", ".join(updated))
            reload = self._runner.run(("wifi", "reload"))
            command_count += 1
            if reload.returncode != 0:
                warnings += (_command_warning(("wifi", "reload"), reload),)
        kernel = self._ensure_regdomain(country, after_reload=changed)
        if kernel.changed:
            changed = True
        return OpenWrtBootstrapResult(
            applied=True,
            changed=changed,
            warnings=warnings + kernel.warnings,
            command_count=command_count + kernel.command_count,
        )

    def _ensure_regdomain(self, country: str, *, after_reload: bool) -> OpenWrtBootstrapResult:
        """Make the kernel use ``country``, so the channel list read next is right.

        OpenWrt applies the country only when it brings a radio up. A fresh
        image has its radios disabled, so after ``wifi reload`` the kernel
        stays on the world domain ("00"), where channels 149-165 are passive
        and left out of what the controller is told (Observed: JioRouter
        AX6000, OpenWrt 25.12.6). ``iw reg set`` applies it directly, as
        OpenWrt does itself when a radio comes up.
        """
        if self._regdomain_is(country, wait=REGDOMAIN_RELOAD_SECONDS if after_reload else 0.0):
            return OpenWrtBootstrapResult(applied=True)
        result = self._runner.run(("iw", "reg", "set", country))
        if result.returncode != 0:
            return OpenWrtBootstrapResult(
                applied=True, command_count=1, warnings=(_command_warning(("iw", "reg", "set", country), result),)
            )
        if self._regdomain_is(country, wait=REGDOMAIN_WAIT_SECONDS):
            log.info("Set the kernel Wi-Fi country to %s", country)
            return OpenWrtBootstrapResult(applied=True, changed=True, command_count=1)
        return OpenWrtBootstrapResult(
            applied=True,
            changed=True,
            command_count=1,
            warnings=(
                f"Kernel regulatory domain did not switch to {country} within "
                f"{REGDOMAIN_WAIT_SECONDS:.0f} s; advertised channels may be stale "
                "until the agent restarts.",
            ),
        )

    def _regdomain_is(self, country: str, *, wait: float) -> bool:
        """True once ``iw reg get`` reports ``country``, checking for up to ``wait`` s.

        Also True when iw is missing or prints no country: there is nothing
        to compare with.
        """
        expected = re.compile(rf"^country {re.escape(country)}:", re.MULTILINE)
        any_country = re.compile(r"^country \S+:", re.MULTILINE)
        polls = max(1, int(wait / REGDOMAIN_POLL_SECONDS))
        for attempt in range(polls):
            result = self._runner.run(("iw", "reg", "get"))
            if result.returncode != 0 or not any_country.search(result.stdout or ""):
                return True
            if expected.search(result.stdout):
                return True
            if attempt + 1 < polls:
                self._sleep(REGDOMAIN_POLL_SECONDS)
        return False

    def prune_auto_channels(self, capabilities: PlatformCapabilities) -> OpenWrtBootstrapResult:
        """Drop channels the radio can no longer use from each Auto channel list.

        ``wireless.radioX.channels`` limits OpenWrt ACS. A list saved under
        another country or DFS state can make ACS pick a channel hostapd
        refuses (e.g. a radar channel under DFS-UNSET), taking the radio down.
        """
        if not self._config.enabled or capabilities.platform != "openwrt" or not capabilities.has_uci:
            return OpenWrtBootstrapResult(applied=True)
        lines: list[str] = []
        pruned: list[str] = []
        sections = self._sections_of_type("wireless", "wifi-device")
        # Same band rule as the settings side: a second 5g radio (by name) is
        # 5 GHz-2, checked against the second 5 GHz phy from ``iw list``, not
        # the first one's channels (Inferred: UCI name order follows phy
        # order; no tri-band board tested). Without that phy it is skipped.
        bands = {
            name: band
            for band, name in assign_radio_bands(
                {radio: self._uci_get(f"wireless.{radio}.band") for radio in sections}
            ).items()
        }
        for radio in sections:
            band = bands.get(radio)
            if band is None:
                continue
            current = self._uci_get(f"wireless.{radio}.channels").split()
            usable = usable_channels(capabilities, band)
            if not current or not usable:
                continue
            kept = [ch for ch in current if ch.isdigit() and int(ch) in usable]
            if kept == current:
                continue
            value = " ".join(kept) if kept else " ".join(map(str, usable))
            lines.append(f"set wireless.{radio}.channels='{uci_quote(value)}'")
            pruned.append(f"{radio} -> {value}")
        if not lines:
            return OpenWrtBootstrapResult(applied=True)
        result = self._run_batch("wireless", lines)
        if not result.changed:
            return result
        log.info("Removed unusable Auto channels: %s", "; ".join(pruned))
        reload = self._runner.run(("wifi", "reload"))
        warnings = () if reload.returncode == 0 else (_command_warning(("wifi", "reload"), reload),)
        return OpenWrtBootstrapResult(
            applied=True,
            changed=True,
            warnings=warnings,
            command_count=result.command_count + 1,
        )

    def _sections_of_type(self, config: str, section_type: str) -> list[str]:
        result = self._runner.run(("uci", "-q", "show", config))
        if result.returncode != 0:
            return []
        suffix = f"={section_type}"
        return [
            line[len(config) + 1 : -len(suffix)]
            for line in result.stdout.splitlines()
            if line.startswith(f"{config}.") and line.endswith(suffix) and line.count(".") == 1
        ]

    def _ensure_lan_bridge(self) -> OpenWrtBootstrapResult:
        bridge = self._config.lan_bridge
        lan = self._config.lan_interface
        lines: list[str] = []

        bridge_section = self._find_section_by_option("network", "name", bridge)
        if bridge_section is None:
            bridge_section = "openomada_br_lan"
            self._append_section_if_needed(lines, "network", bridge_section, "device")
            self._append_set_if_needed(lines, "network", bridge_section, "name", bridge)
        self._append_set_if_needed(lines, "network", bridge_section, "type", "bridge")
        self._append_set_if_needed(lines, "network", bridge_section, "bridge_empty", "1")

        if self._uci_get(f"network.{lan}") != "interface":
            self._append_section_if_needed(lines, "network", lan, "interface")
        if not self._uci_get(f"network.{lan}.device"):
            self._append_set_if_needed(lines, "network", lan, "device", bridge)
        proto = self._uci_get(f"network.{lan}.proto")
        if not proto:
            self._append_set_if_needed(lines, "network", lan, "proto", "static")
        # Only a static interface needs an address. On a DHCP (or other) LAN
        # an ipaddr would be a wrong setting, and writing it reloads the
        # network the AP is reached through.
        if proto in ("", "static") and not self._uci_get(f"network.{lan}.ipaddr"):
            self._append_set_if_needed(lines, "network", lan, "ipaddr", self._config.lan_ipaddr)

        if not lines:
            return OpenWrtBootstrapResult(applied=True)

        result = self._run_batch("network", lines)
        warnings = list(result.warnings)
        command_count = result.command_count
        if not result.changed:
            return result
        for command in (("/etc/init.d/network", "reload"), ("wifi", "reload")):
            run_result = self._runner.run(command)
            command_count += 1
            if run_result.returncode != 0:
                warnings.append(_command_warning(command, run_result))
        return OpenWrtBootstrapResult(
            applied=True,
            changed=True,
            warnings=tuple(warnings),
            command_count=command_count,
        )

    def _ensure_wan_management(self) -> OpenWrtBootstrapResult:
        lines: list[str] = []
        for section, name, port in (
            ("openomada_allow_ssh_wan", "Allow-SSH-WAN", "22"),
            ("openomada_allow_luci_http_wan", "Allow-LuCI-HTTP-WAN", "80"),
            ("openomada_allow_luci_https_wan", "Allow-LuCI-HTTPS-WAN", "443"),
        ):
            self._append_section_if_needed(lines, "firewall", section, "rule")
            self._append_set_if_needed(lines, "firewall", section, "name", name)
            self._append_set_if_needed(lines, "firewall", section, "src", self._config.wan_zone)
            self._append_set_if_needed(lines, "firewall", section, "proto", "tcp")
            self._append_set_if_needed(lines, "firewall", section, "dest_port", port)
            self._append_set_if_needed(lines, "firewall", section, "target", "ACCEPT")

        if not lines:
            return OpenWrtBootstrapResult(applied=True)

        result = self._run_batch("firewall", lines)
        warnings = list(result.warnings)
        command_count = result.command_count
        if not result.changed:
            return result
        run_result = self._runner.run(("/etc/init.d/firewall", "reload"))
        command_count += 1
        if run_result.returncode != 0:
            warnings.append(_command_warning(("/etc/init.d/firewall", "reload"), run_result))
        return OpenWrtBootstrapResult(
            applied=True,
            changed=True,
            warnings=tuple(warnings),
            command_count=command_count,
        )

    def opennds_interface(self) -> str:
        """The bridge openNDS guards: the configured one, the guest bridge
        once it is ready, or the LAN bridge."""
        if self._config.opennds_interface:
            return self._config.opennds_interface
        if self.guest_ready:
            return self._config.guest_bridge
        return self._config.lan_bridge

    def portal_network(self) -> str:
        """The network portal SSIDs join: the guest network once it is ready."""
        return self._config.guest_interface if self.guest_ready else ""

    def _ensure_opennds(self) -> OpenWrtBootstrapResult:
        interface = self.opennds_interface()
        protected = protected_devices(self._runner, self._controller_host())
        uplink = interface if interface in protected else None
        if not protected or interface in protected:
            # A dumb AP without a guest network: leave openNDS off. Without a
            # default route or a route to a known controller (DHCP still
            # waiting, link down) the uplink is unknown, so openNDS stays off too. The portal runtime reports
            # this if the controller ever sends a portal SSID.
            log.debug("openNDS not started: %s", uplink_capture_message(interface, uplink))
            return OpenWrtBootstrapResult(applied=True)
        lines: list[str] = []
        section = "@opennds[0]"
        if self._uci_get("opennds.@opennds[0]") != "opennds":
            section = "openomada"
            self._append_section_if_needed(lines, "opennds", section, "opennds")

        self._append_set_if_needed(lines, "opennds", section, "enabled", "1")
        self._append_set_if_needed(
            lines,
            "opennds",
            section,
            "gatewayinterface",
            interface,
        )
        self._append_set_if_needed(
            lines,
            "opennds",
            section,
            "gatewayport",
            str(self._config.opennds_gateway_port),
        )
        if self._config.opennds_gateway_name:
            self._append_set_if_needed(
                lines,
                "opennds",
                section,
                "gatewayname",
                self._config.opennds_gateway_name,
            )
        self._append_set_if_needed(
            lines,
            "opennds",
            section,
            "gatewayfqdn",
            "disable",
        )
        self._append_set_if_needed(
            lines,
            "opennds",
            section,
            "allow_preemptive_authentication",
            "0",
        )
        # Guests get DNS and DHCP on the AP, not SSH or HTTPS (see guest_guard).
        router_path = f"opennds.{section}.users_to_router"
        lines.extend(users_to_router_lines(router_path, self._uci_list(router_path)))

        command_count = 0
        warnings: list[str] = []
        if interface == self._config.guest_bridge:
            guard = self._ensure_guest_guard(interface)
            command_count += guard.command_count
            warnings.extend(guard.warnings)
            if not guard.applied:
                warnings.append("openNDS not started: the rules that keep guests off the AP did not load")
                return OpenWrtBootstrapResult(
                    applied=True, warnings=tuple(warnings), command_count=command_count
                )
        changed = bool(lines)
        if lines:
            result = self._run_batch("opennds", lines)
            command_count += result.command_count
            warnings.extend(result.warnings)
            if not result.changed:
                return OpenWrtBootstrapResult(
                    applied=True,
                    warnings=tuple(warnings),
                    command_count=command_count,
                )

        action = "restart" if changed else "start"
        command = ("/etc/init.d/opennds", action)
        run_result = self._runner.run(command)
        command_count += 1
        if run_result.returncode != 0:
            warnings.append(_command_warning(command, run_result))
        return OpenWrtBootstrapResult(
            applied=True,
            changed=changed,
            warnings=tuple(warnings),
            command_count=command_count,
        )

    def _ensure_guest_guard(self, interface: str) -> OpenWrtBootstrapResult:
        """Write and load the nft table that keeps guests off the AP's services."""
        script = guest_guard_script(interface, (self._config.opennds_gateway_port, LOGOUT_PORT))
        RequiredGuard.script = script
        current = self._runner.run(("cat", GUARD_PATH))
        commands: list[tuple[str, ...]] = []
        if current.returncode != 0 or current.stdout != script:
            commands.append(("mkdir", "-p", GUARD_DIR))
            commands.append(("tee", GUARD_PATH))
        warnings: list[str] = []
        for command in commands:
            result = self._runner.run(command, input_text=script if command[0] == "tee" else None)
            if result.returncode != 0:
                warnings.append(_command_warning(command, result))
                break
        # Load it every start: a firewall reload loads it too, but the table
        # may be missing if the file is new or nft failed before. When the
        # file could not be written (flash full), load the rules without it.
        load = ("nft", "-f", "-" if warnings else GUARD_PATH)
        result = self._runner.run(load, input_text=script if warnings else None)
        if result.returncode != 0:
            warnings.append(_command_warning(load, result))
        return OpenWrtBootstrapResult(
            applied=result.returncode == 0,
            changed=bool(commands),
            warnings=tuple(warnings),
            command_count=len(commands) + 1,
        )

    def _uci_list(self, path: str) -> list[str]:
        """Items of a uci list, read from ``uci show``, which quotes each one."""
        result = self._runner.run(("uci", "-q", "show", path))
        if result.returncode != 0:
            return []
        _, _, value = result.stdout.strip().partition("=")
        return [item for item in value.split("'") if item.strip()]

    def _run_batch(self, config: str, lines: list[str]) -> OpenWrtBootstrapResult:
        payload = "\n".join((*lines, f"commit {config}")) + "\n"
        result = run_uci_batch(self._runner, payload.splitlines())
        if result.returncode != 0:
            return OpenWrtBootstrapResult(
                applied=True,
                warnings=(_command_warning(("uci", "-q", "batch"), result),),
                command_count=1,
            )
        return OpenWrtBootstrapResult(applied=True, changed=True, command_count=1)

    def _append_section_if_needed(
        self,
        lines: list[str],
        config: str,
        section: str,
        section_type: str,
    ) -> None:
        if self._uci_get(f"{config}.{section}") == section_type:
            return
        lines.append(f"set {config}.{section}={section_type}")

    def _append_set_if_needed(
        self,
        lines: list[str],
        config: str,
        section: str,
        option: str,
        value: str,
    ) -> None:
        if self._uci_get(f"{config}.{section}.{option}") == value:
            return
        lines.append(f"set {config}.{section}.{option}='{uci_quote(value)}'")

    def _uci_get(self, path: str) -> str:
        result = self._runner.run(("uci", "-q", "get", path))
        if result.returncode != 0:
            return ""
        return result.stdout.strip()

    def _lan_dhcp_server_warning(self) -> str | None:
        """Warn when the AP still serves DHCP or IPv6 RA on its LAN.

        A fresh OpenWrt device is a router with its own DHCP server. As an AP
        it would hand out addresses next to the real router. The agent only
        warns: turning the server off on a device someone still uses as a
        router would cut off its clients.
        """
        lan = self._config.lan_interface
        result = self._runner.run(("uci", "-q", "show", "dhcp"))
        if result.returncode != 0:
            return None
        sections = _uci_sections(result.stdout, "dhcp")
        options = next(
            (values for values in sections.values() if values.get("") == "dhcp" and values.get("interface") == lan),
            None,
        )
        # dnsmasq and odhcpd read `ignore` as a uci boolean.
        if options is None or options.get("ignore", "").lower() in UCI_TRUE:
            return None
        dnsmasq = self._service_enabled("dnsmasq")
        odhcpd = self._service_enabled("odhcpd")
        served: list[str] = []
        # dnsmasq adds no DHCPv4 range when dhcpv4 is 'disabled' (Observed:
        # /etc/init.d/dnsmasq, OpenWrt 25.12.6). odhcpd serves DHCPv4 only
        # when it is 'server'.
        dhcpv4 = options.get("dhcpv4", "")
        if (dnsmasq and dhcpv4 != "disabled") or (odhcpd and dhcpv4 == "server"):
            served.append("DHCP")
        if odhcpd:
            served.extend(name for name, option in (("DHCPv6", "dhcpv6"), ("IPv6 RA", "ra")) if options.get(option) == "server")
        if not served:
            return None
        commands = [f"uci set dhcp.{lan}.ignore='1'"]
        if odhcpd:
            commands += [f"uci set dhcp.{lan}.dhcpv6='disabled'", f"uci set dhcp.{lan}.ra='disabled'"]
        commands.append("uci commit dhcp")
        commands += [f"/etc/init.d/{name} restart" for name, on in (("dnsmasq", dnsmasq), ("odhcpd", odhcpd)) if on]
        return (
            f"This AP serves {', '.join(served)} on its '{lan}' network, so it may hand out addresses "
            f"next to your router. If it is used only as an AP, turn this off: {'; '.join(commands)} "
            "(see docs/install-openwrt.md)."
        )

    def _service_enabled(self, name: str) -> bool:
        return self._runner.run((f"/etc/init.d/{name}", "enabled")).returncode == 0

    def _find_section_by_option(self, config: str, option: str, value: str) -> str | None:
        result = self._runner.run(("uci", "-q", "show", config))
        if result.returncode != 0:
            return None
        suffix = f".{option}='{value}'"
        for line in result.stdout.splitlines():
            if not line.startswith(f"{config}.") or not line.endswith(suffix):
                continue
            return line[len(config) + 1 : -len(suffix)]
        return None


UCI_TRUE = frozenset({"1", "true", "yes", "on", "enabled"})


def _uci_sections(show: str, config: str) -> dict[str, dict[str, str]]:
    """Parse `uci show <config>` into {section: {option: value}}; "" holds the type."""
    sections: dict[str, dict[str, str]] = {}
    for line in show.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key.startswith(f"{config}."):
            continue
        section, _, option = key[len(config) + 1 :].partition(".")
        sections.setdefault(section, {})[option] = value.strip().strip("'")
    return sections


def _warning(message: str) -> OpenWrtBootstrapResult:
    return OpenWrtBootstrapResult(applied=True, warnings=(message,))


def _command_warning(command: tuple[str, ...], result) -> str:
    output = (result.stderr or result.stdout or "").strip()
    if output:
        return f"{' '.join(command)} failed: {output}"
    return f"{' '.join(command)} failed with exit code {result.returncode}"
