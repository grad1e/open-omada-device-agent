"""EAP ACL (SET key ``acl``) as an nftables netdev table on the SSID interfaces.

An EAP ACL rule filters traffic from wireless clients: from an SSID, a
network or an address group, to a network or an address group (Observed:
lab, Controller 6.3.0.112 sends only those types for EAP rules). Rules run
in priority order and the first match wins. Traffic that matches no rule
passes (Inferred: the UI offers Deny and Permit rules and no default).

The agent puts the rules in the netdev table ``openomada_acl``, on ingress
of every SSID interface the agent manages, so only what clients send is
checked. Replies to a client's own connection are not. A Permit rule ends
the ACL check only: the Guest Network table still drops guest traffic to
the LAN.

A netdev chain can only name devices that exist, and a Wi-Fi reload
recreates them, so the table is rebuilt whenever the SSID interfaces
change (name or ifindex). A background check looks every second, and reads
the SSID-to-interface map again every 30 seconds in case it was read while
a reload was still running.

The rules, and the address groups they use, are saved, because a
reconnect does not send them again and a reboot empties the kernel table.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.networking.acl import (
    DESTINATION_TYPES, POLICY_DENY, POLICY_PERMIT, SOURCE_TYPES, TYPE_IP_PORT_GROUP,
    TYPE_IPV6_GROUP, TYPE_IPV6_PORT_GROUP, TYPE_NETWORK, TYPE_SSID, AclRule, AclState,
)
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .nftables import replace_table_script
from .vlan_bridge import with_client_vlan_interfaces

log = logging.getLogger("open_omada.openwrt.acl")

TABLE = "openomada_acl"
CHECK_SECONDS = 1.0
# A full check (ubus and uci) even when the interfaces look the same.
RECHECK_SECONDS = 30.0
TCP = 6
UDP = 17
PORT_PROTOCOLS = (TCP, UDP)
_SECTION = re.compile(r"^openomada_(2g|5g|5g2|6g)_\d+$")
RADIO_ID_BY_BAND = {"2g": 0, "5g": 1, "5g2": 2, "6g": 3}
_UCI_SSID_ID = re.compile(r"^wireless\.([A-Za-z0-9_]+)\.openomada_ssid_id='?(-?\d+)'?$")
_IFNAME = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")

# (ssid_id, radio_id) -> interface names on this AP
SsidInterfaces = dict[tuple[int, int], tuple[str, ...]]


class AclError(ValueError):
    """A rule the agent cannot apply as the controller means it."""


def build_acl_table(state: AclState, interfaces: SsidInterfaces) -> str | None:
    """The whole table, or None when no rule applies on this AP.

    Raises AclError for a rule the agent cannot apply.
    """
    devices = sorted({name for names in interfaces.values() for name in names})
    lines: list[str] = []
    for rule in state.ordered_rules():
        lines.extend(rule_lines(rule, state, interfaces, devices))
    if not lines or not devices:
        return None
    quoted = ", ".join(f'"{device}"' for device in devices)
    return "\n".join(
        [
            f"table netdev {TABLE} {{",
            "  chain acl {",
            f"    type filter hook ingress devices = {{ {quoted} }} priority -150; policy accept;",
            *(f"    {line}" for line in lines),
            "  }",
            "}",
            "",
        ]
    )


def check_rules(state: AclState) -> list[str]:
    """Errors for rules the agent cannot apply (empty when all are fine)."""
    errors = []
    for rule in state.ordered_rules():
        try:
            rule_lines(rule, state, {}, [])
        except AclError as exc:
            errors.append(f"ACL rule {rule.rule_id}: {exc}")
    return errors


def rule_lines(
    rule: AclRule, state: AclState, interfaces: SsidInterfaces, devices: list[str]
) -> list[str]:
    """nft rule lines for one ACL rule (one per address family it covers)."""
    if rule.policy not in (POLICY_DENY, POLICY_PERMIT):
        raise AclError(f"unknown policy {rule.policy}")
    if rule.src_type not in SOURCE_TYPES:
        raise AclError(f"source type {rule.src_type} is not supported")
    if rule.dst_type not in DESTINATION_TYPES:
        raise AclError(f"destination type {rule.dst_type} is not supported")
    sources = _sides(rule.src_type, rule.sources, rule.sources_ipv6, state)
    destinations = _sides(rule.dst_type, rule.destinations, rule.destinations_ipv6, state)
    has_ports = any(side.ports for side in (*sources, *destinations))
    protocols = _protocols(rule, has_ports)

    if rule.src_type == TYPE_SSID:
        names = sorted({name for ref in rule.ssids for name in interfaces.get((ref.ssid_id, ref.radio_id), ())})
    else:
        names = list(devices)
    if not names or protocols == ():
        # No SSID of the rule on this AP, or ports with no TCP/UDP: nothing
        # can match.
        return []
    verdict = "accept" if rule.policy == POLICY_PERMIT else "drop"
    lines = []
    # A port group's ports belong to its own addresses, so each port group
    # gets its own line: one set for all groups would also match an address
    # of one group with a port of another.
    for source in sources:
        for destination in destinations:
            for family in ("ip", "ip6"):
                src = source.subnets.get(family)
                dst = destination.subnets.get(family)
                if src is None or dst is None:
                    continue
                parts = [f"iifname {_set(_quote(name) for name in names)}", f"meta protocol {family}"]
                if src:
                    parts.append(f"{family} saddr {_set(src)}")
                if dst:
                    parts.append(f"{family} daddr {_set(dst)}")
                if protocols is not None:
                    parts.append(f"meta l4proto {_set(str(value) for value in protocols)}")
                if source.ports:
                    parts.append(f"th sport {_set(_span(span) for span in source.ports)}")
                if destination.ports:
                    parts.append(f"th dport {_set(_span(span) for span in destination.ports)}")
                parts.append(verdict)
                lines.append(" ".join(parts))
    return lines


class _Side:
    def __init__(self, subnets: dict[str, list[str]], ports: tuple[tuple[int, int], ...] = ()) -> None:
        # family -> subnets; an empty list matches any address of the family
        self.subnets = subnets
        self.ports = ports


def _sides(kind: int, values: tuple[Any, ...], ipv6_values: tuple[str, ...], state: AclState) -> list[_Side]:
    """What one side of a rule matches: one entry, or one per port group."""
    if kind == TYPE_SSID:
        return [_Side({"ip": [], "ip6": []})]
    if kind == TYPE_NETWORK:
        subnets: dict[str, list[str]] = {}
        if values:
            subnets["ip"] = _subnets(values, 4)
        if ipv6_values:
            subnets["ip6"] = _subnets(ipv6_values, 6)
        if not subnets:
            raise AclError("network rule has no subnet")
        return [_Side(subnets)]
    family, version = ("ip6", 6) if kind in (TYPE_IPV6_GROUP, TYPE_IPV6_PORT_GROUP) else ("ip", 4)
    port_group = kind in (TYPE_IP_PORT_GROUP, TYPE_IPV6_PORT_GROUP)
    if not values:
        raise AclError("rule names no group")
    groups = []
    for group_id in values:
        group = state.group(kind, group_id)
        if group is None:
            raise AclError(f"group {group_id} is unknown")
        if group.port_masks:
            raise AclError(f"group {group_id} uses port masks")
        if port_group and not group.ports:
            raise AclError(f"port group {group_id} has no port")
        for first, last in group.ports:
            if not 0 <= first <= last <= 65535:
                raise AclError(f"bad port range {first}-{last}")
        groups.append(group)
    if port_group:
        return [_side_of(family, version, group.subnets, list(group.ports)) for group in groups]
    return [_side_of(family, version, [subnet for group in groups for subnet in group.subnets], [])]


def _side_of(family: str, version: int, subnets: Iterable[Any], ports: list[tuple[int, int]]) -> _Side:
    addresses = _subnets(subnets, version)
    if addresses in (["0.0.0.0/0"], ["::/0"]):
        addresses = []
    return _Side({family: addresses}, _merge_ports(ports))


def _merge_ports(ports: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Join overlapping or touching ranges: nft refuses overlaps in a set."""
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ports):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return tuple(merged)


def _subnets(values: Iterable[Any], version: int) -> list[str]:
    result = []
    for value in values:
        try:
            network = ipaddress.ip_network(str(value).strip(), strict=False)
        except ValueError as exc:
            raise AclError(f"bad subnet {value!r}") from exc
        if network.version != version:
            raise AclError(f"subnet {value!r} is not IPv{version}")
        result.append(network)
    if not result:
        raise AclError("group has no subnet")
    # nft refuses overlapping elements in one set.
    return [str(network) for network in ipaddress.collapse_addresses(result)]


def _protocols(rule: AclRule, has_ports: bool) -> tuple[int, ...] | None:
    """None for any protocol; () when the rule cannot match."""
    if rule.all_services:
        return PORT_PROTOCOLS if has_ports else None
    values = sorted({value for value in rule.services if 0 <= value <= 255})
    if len(values) != len(set(rule.services)):
        raise AclError(f"bad protocol in {list(rule.services)}")
    if has_ports:
        return tuple(value for value in values if value in PORT_PROTOCOLS)
    return tuple(values)


def _set(values: Iterable[str]) -> str:
    items = list(values)
    return items[0] if len(items) == 1 else "{ " + ", ".join(items) + " }"


def _quote(name: str) -> str:
    return f'"{name}"'


def _span(span: tuple[int, int]) -> str:
    first, last = span
    return str(first) if first == last else f"{first}-{last}"


def parse_ssid_interfaces(status_json: str, uci_show: str) -> SsidInterfaces:
    """(SSID id, radio id) -> interface names, from ``ubus call
    network.wireless status`` and ``uci show wireless``."""
    ids: dict[str, int] = {}
    for line in uci_show.splitlines():
        match = _UCI_SSID_ID.match(line.strip())
        if match:
            ids[match.group(1)] = int(match.group(2))
    try:
        status = json.loads(status_json)
    except ValueError:
        return {}
    found: dict[tuple[int, int], list[str]] = {}
    if not isinstance(status, Mapping):
        return {}
    for radio in status.values():
        if not isinstance(radio, Mapping):
            continue
        for interface in radio.get("interfaces") or []:
            if not isinstance(interface, Mapping):
                continue
            section = str(interface.get("section") or "")
            ifname = str(interface.get("ifname") or "")
            match = _SECTION.match(section)
            if not match or section not in ids or not _IFNAME.match(ifname):
                continue
            key = (ids[section], RADIO_ID_BY_BAND[match.group(1)])
            found.setdefault(key, []).append(ifname)
    return {key: tuple(sorted(names)) for key, names in found.items()}


def wifi_devices(sys_net: Path = Path("/sys/class/net")) -> tuple[tuple[str, str], ...]:
    """(name, ifindex) of every Wi-Fi interface that exists now."""
    found = []
    try:
        entries = sorted(sys_net.iterdir())
    except OSError:
        return ()
    for entry in entries:
        if not (entry / "phy80211").exists():
            continue
        try:
            index = (entry / "ifindex").read_text().strip()
        except OSError:
            continue
        found.append((entry.name, index))
    return tuple(found)


class OpenWrtAcl:
    """Applies EAP ACL rules and keeps them loaded across Wi-Fi reloads."""

    def __init__(
        self,
        state_file: str | Path | None = None,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._clock = clock
        self._state_file = Path(state_file).expanduser() if state_file else None
        self._state = self._load()
        self._enabled = False
        self._devices: tuple[tuple[str, str], ...] | None = None
        self._checked_at = 0.0
        self._loaded: str | None = None
        # The interfaces when the table was loaded. The kernel drops a
        # netdev chain's hook when its interface goes away and does not add
        # it back when a Wi-Fi reload makes it again (Observed: Jio, Linux
        # 6.12), so a new interface list means loading the same table again.
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        # The table nft last refused, with the error: not tried again until
        # the rules or the interfaces change.
        self._failed: tuple[str, str] | None = None
        self._lock = threading.Lock()

    @property
    def state(self) -> AclState:
        return self._state

    def reconcile(
        self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities
    ) -> ReconciliationResult:
        change = update.acl
        if change is None:
            return ReconciliationResult(applied=True, changed=False)
        new_state = self._state.apply(change)
        if change.touches_rules and new_state.rules and not capabilities.supports_acl:
            return ReconciliationResult(applied=False, changed=False, error="EAP ACL is not supported")
        errors = check_rules(new_state) if capabilities.supports_acl else []
        if errors:
            for error in errors:
                log.warning("%s", error)
            return ReconciliationResult(applied=False, changed=False, error="; ".join(errors))
        with self._lock:
            self._enabled = capabilities.supports_acl
            if new_state != self._state:
                self._state = new_state
                self._save()
            ok, changed, error = self._sync_locked(wifi_devices(self._sys_net))
        if not ok:
            return ReconciliationResult(applied=False, changed=changed, error=error)
        return ReconciliationResult(applied=True, changed=changed)

    def start(self, enabled: bool, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        """Load the saved rules and follow Wi-Fi reloads in the background."""
        self._enabled = enabled

        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="acl-filter", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Rebuild the table if the Wi-Fi interfaces changed, or every
        ``RECHECK_SECONDS`` in case ubus listed them late. Never raises."""
        try:
            with self._lock:
                devices = wifi_devices(self._sys_net)
                due = self._clock() - self._checked_at >= RECHECK_SECONDS
                if devices == self._devices and not due:
                    return False
                ok, changed, _ = self._sync_locked(devices)
                return ok and changed
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("ACL sync failed")
            return False

    def _sync_locked(self, devices: tuple[tuple[str, str], ...]) -> tuple[bool, bool, str]:
        self._checked_at = self._clock()
        table = None
        if self._enabled and self._state.rules:
            interfaces = self._interfaces()
            if interfaces is None:
                # Leave the devices unmarked so the next check tries again.
                self._devices = None
                return False, False, "could not read the Wi-Fi interfaces"
            names = {name for name, _ in devices}
            if any(name not in names for found in interfaces.values() for name in found):
                # ubus lists an interface sysfs does not have yet (a reload
                # is still running): try again on the next check.
                self._devices = None
                return False, False, "Wi-Fi interfaces are changing"
            try:
                table = build_acl_table(self._state, interfaces)
            except AclError as exc:
                self._devices = devices
                return False, False, str(exc)
        self._devices = devices
        if table == self._loaded and (table is None or devices == self._loaded_devices):
            return True, False, ""
        if self._failed is not None and self._failed[0] == (table or ""):
            return False, False, self._failed[1]
        if table is None:
            script = f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"
        else:
            script = replace_table_script("netdev", TABLE, table)
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            # Not tried again until the rules or interfaces change, so a
            # table the kernel refuses is not loaded and logged every second.
            error = (result.stderr or result.stdout or "nft failed").strip()
            log.warning("ACL table not loaded: %s", error)
            self._failed = (table or "", error)
            return False, False, error
        self._failed = None
        self._loaded = table
        self._loaded_devices = devices
        if table is None:
            log.info("ACL table removed (no rule for this AP)")
        else:
            count = sum(1 for line in table.splitlines() if line.endswith((" accept", " drop")))
            log.info("ACL table loaded: %d rule lines", count)
        return True, True, ""

    def _interfaces(self) -> SsidInterfaces | None:
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        if status.returncode != 0 or uci.returncode != 0:
            log.warning("ACL: could not read the Wi-Fi interfaces")
            return None
        return {
            source: with_client_vlan_interfaces(names, self._sys_net)
            for source, names in parse_ssid_interfaces(status.stdout, uci.stdout).items()
        }

    def _load(self) -> AclState:
        if self._state_file is None or not self._state_file.exists():
            return AclState()
        try:
            return AclState.from_dict(json.loads(self._state_file.read_text()))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Ignoring unreadable ACL state %s: %s", self._state_file, exc)
            return AclState()

    def _save(self) -> None:
        if self._state_file is None:
            return
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp.write_text(json.dumps(self._state.to_dict(), sort_keys=True) + "\n")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            log.warning("Could not save ACL state to %s: %s", self._state_file, exc)
