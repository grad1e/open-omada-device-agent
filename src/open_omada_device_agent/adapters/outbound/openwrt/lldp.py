"""Config -> Services -> LLDP: run lldpd on the LAN ports and report neighbours.

The controller sends SET key ``lldp`` with ``{"enable": 1|0}``; the per-AP
and site settings are already resolved. The agent writes these options of
``lldpd.config`` (OpenWrt ``lldpd`` package) and leaves the rest alone:

- ``enable_lldp`` on and CDP, FDP, SONMP and EDP off, as on an EAP;
- ``interface``: the wired ports of the LAN bridge. lldpd on the bridge
  itself would not hear neighbours, since bridges do not pass LLDP frames up;
- ``lldp_location`` is removed. The package default ``address country EU`` is
  a placeholder LLDP-MED location (used by IP phones for emergency calls);
  the controller sends no location, so the AP should not claim one.

- ``cid_interface``: the same LAN ports, so the chassis ID is a LAN port's
  MAC (subtype MAC, as an EAP sends). Without it lldpd may pick another
  interface, such as a Jio's ``eth0`` with a random MAC;
- ``lldp_syscapabilities``: Bridge and WLAN AP, as an EAP reports.
- ``lldp_hostname``: the device's name in the controller (SET key ``common``),
  sent as the LLDP system name, as an EAP does. Without it lldpd sends the
  OpenWrt hostname. The option stays when LLDP is off, so the name is ready
  when it is turned on again.

The bridge cannot be used for the chassis ID: lldpd does not manage bridges
and falls back to the hostname, and ``configure system chassisid`` sends the
subtype "local". On a device whose LAN ports have random MACs the chassis ID
is therefore still not the device MAC.

lldpd is stopped and disabled when LLDP is off. While it runs, the inform
carries the neighbours from ``lldpcli -f json0 show neighbors`` under the
agent's LAN port name.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .uci_batch import run_uci_batch

log = logging.getLogger("open_omada.lldp")

SECTION = "config"
_OFF_PROTOCOLS = ("enable_cdp", "enable_fdp", "enable_sonmp", "enable_edp")
_REMOVED_OPTIONS = ("lldp_location",)
_LIST_OPTIONS = ("interface", "cid_interface")
_SHOW_LINE = re.compile(r"^lldpd\.config(?:\.([^=]+))?=(.*)$")
_QUOTED = re.compile(r"'((?:[^']|'\\'')*)'")
# Omada capability string: one '0'/'1' per LLDP capability, in this order.
CAPABILITY_ORDER = ("Station", "Docsis", "Telephone", "Router", "Wlan", "Bridge", "Repeater", "Other")
NEIGHBOUR_CACHE_SECONDS = 30.0
MAX_SYSTEM_NAME = 255  # the LLDP System Name TLV holds at most 255 bytes
LLDPCLI_TIMEOUT = 5.0  # informs wait for this; a stuck lldpd must not stall them


def show_neighbours(timeout: float = LLDPCLI_TIMEOUT) -> str | None:
    """``lldpcli -f json0 show neighbors`` output, or None if lldpd does not answer."""
    try:
        completed = subprocess.run(
            ["lldpcli", "-f", "json0", "show", "neighbors"],
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout if completed.returncode == 0 else None


def wired_bridge_ports(bridge: str, sys_net: Path = Path("/sys/class/net")) -> tuple[str, ...]:
    """Ports of ``bridge`` that are not Wi-Fi interfaces, sorted."""
    try:
        ports = sorted(entry.name for entry in (sys_net / bridge / "brif").iterdir())
    except OSError:
        return ()
    return tuple(
        port
        for port in ports
        if not (sys_net / port / "phy80211").exists() and not (sys_net / port / "wireless").exists()
    )


def system_name(name: str | None) -> str | None:
    """The controller's device name, safe for lldpd's config file; None if empty.

    The OpenWrt init script writes it inside double quotes to
    ``/tmp/lldpd.conf``, so quotes, backslashes and control characters are
    dropped.
    """
    if name is None:
        return None
    cleaned = "".join(ch for ch in name if ch.isprintable() and ch not in '"\\').strip()
    return cleaned[:MAX_SYSTEM_NAME] or None


def desired_options(
    interfaces: Sequence[str], hostname: str | None = None
) -> dict[str, str | tuple[str, ...]]:
    options: dict[str, str | tuple[str, ...]] = {"enable_lldp": "1"}
    options.update({name: "0" for name in _OFF_PROTOCOLS})
    options["interface"] = tuple(interfaces)
    # Take the chassis ID from the LAN ports, not from whichever interface
    # lldpd picks first (on a Jio that is eth0, with a random MAC).
    options["cid_interface"] = tuple(interfaces)
    # An EAP reports Bridge and WLAN AP (Observed: EAP650, EAP225 on an
    # SG2428P). lldpd's default adds Router when IP forwarding is on.
    options["lldp_syscapabilities"] = "bridge,wlan"
    if hostname is not None:
        options["lldp_hostname"] = hostname
    return options


def parse_lldpd_show(text: str) -> dict[str, str | tuple[str, ...]] | None:
    """Options of ``lldpd.config`` from ``uci show lldpd``; None if it is missing."""
    options: dict[str, str | tuple[str, ...]] | None = None
    for line in text.splitlines():
        match = _SHOW_LINE.match(line.strip())
        if match is None:
            continue
        option, value = match.groups()
        if option is None:
            options = {} if options is None else options
            continue
        options = {} if options is None else options
        values = tuple(_unquote(item) for item in _QUOTED.findall(value))
        options[option] = values[0] if len(values) == 1 and option not in _LIST_OPTIONS else values
    return options


def build_hostname_batch(current: Mapping[str, str | tuple[str, ...]] | None, hostname: str) -> list[str]:
    """``uci batch`` lines that set only ``lldp_hostname``; empty if it is already set."""
    if current is not None and current.get("lldp_hostname") == hostname:
        return []
    lines = [] if current is not None else [f"set lldpd.{SECTION}=lldpd"]
    lines.append(f"set lldpd.{SECTION}.lldp_hostname={_quote(hostname)}")
    return lines


def build_lldp_batch(
    current: Mapping[str, str | tuple[str, ...]] | None,
    interfaces: Sequence[str],
    hostname: str | None = None,
) -> list[str]:
    """``uci batch`` lines that make ``lldpd.config`` run LLDP on ``interfaces``."""
    lines: list[str] = []
    if current is None:
        lines.append(f"set lldpd.{SECTION}=lldpd")
        current = {}
    for option, value in desired_options(interfaces, hostname).items():
        have = current.get(option)
        if isinstance(value, tuple):
            if tuple(have or ()) != value:
                if have is not None:
                    lines.append(f"delete lldpd.{SECTION}.{option}")
                lines.extend(f"add_list lldpd.{SECTION}.{option}={_quote(item)}" for item in value)
        elif have != value:
            lines.append(f"set lldpd.{SECTION}.{option}={_quote(value)}")
    lines.extend(f"delete lldpd.{SECTION}.{option}" for option in _REMOVED_OPTIONS if option in current)
    return lines


def omada_chassis_id(id_type: str, value: str) -> str:
    """MAC chassis IDs in the AA-BB-CC-DD-EE-FF form the controller uses for devices."""
    if id_type == "mac" and re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", value):
        return value.upper().replace(":", "-")
    return value


def capability_bits(capabilities: Sequence[Mapping[str, Any]]) -> str:
    enabled = {item.get("type") for item in capabilities if item.get("enabled") is True}
    return "".join("1" if name in enabled else "0" for name in CAPABILITY_ORDER)


def parse_neighbours(text: str) -> list[dict[str, str]]:
    """Neighbours from ``lldpcli -f json0 show neighbors``."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    neighbours = []
    for block in _items(data, "lldp"):
        for interface in _items(block, "interface"):
            chassis = _first(interface, "chassis")
            port = _first(interface, "port")
            chassis_id = _first(chassis, "id")
            port_id = _first(port, "id")
            if not chassis_id:
                continue
            neighbours.append(
                {
                    "chassisId": omada_chassis_id(
                        str(chassis_id.get("type", "")), str(chassis_id.get("value", ""))
                    ),
                    "portId": str(port_id.get("value", "")),
                    "name": _value(chassis, "name"),
                    "description": _value(chassis, "descr"),
                    "capabilities": capability_bits(_items(chassis, "capability")),
                }
            )
    return neighbours


class OpenWrtLldpAdapter:
    """Command port for SET key ``lldp`` and the inform's ``lldp`` neighbours."""

    def __init__(
        self,
        *,
        bridge: str = "br-lan",
        lan_port: str = "LAN",
        runner: CommandRunner | None = None,
        init_script: str = "/etc/init.d/lldpd",
        sys_net: Path = Path("/sys/class/net"),
        clock: Callable[[], float] = time.monotonic,
        neighbours: Callable[[], str | None] = show_neighbours,
    ) -> None:
        self._bridge = bridge
        self._lan_port = lan_port
        self._runner = runner or SubprocessRunner()
        self._init_script = init_script
        self._sys_net = sys_net
        self._clock = clock
        self._neighbours = neighbours
        self._cache: tuple[float, dict[str, Any] | None] | None = None

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        config = update.lldp
        common = update.common
        hostname = system_name(common.name) if common is not None else None
        if common is not None and common.country is not None:
            log.info("Site country code %s from the controller; the Wi-Fi country is not changed", common.country)
        if config is None and hostname is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_lldp:
            if config is not None:
                log.info("LLDP setting received but lldpd is not installed; not applied")
            return ReconciliationResult(applied=True, changed=False)
        if config is None:
            return self._set_hostname(hostname)
        self._cache = None
        if not config.enabled:
            if hostname is not None:
                self._write_hostname(hostname)
            changed = self._stop()
            log.info("LLDP disabled")
            return ReconciliationResult(applied=True, changed=changed)

        interfaces = wired_bridge_ports(self._bridge, self._sys_net) or (self._bridge,)
        shown = self._runner.run(["uci", "-q", "show", "lldpd"])
        batch = build_lldp_batch(parse_lldpd_show(shown.stdout), interfaces, hostname)
        if batch:
            result = run_uci_batch(self._runner, [*batch, "commit lldpd"])
            if result.returncode != 0:
                self._runner.run(["uci", "revert", "lldpd"])
                return ReconciliationResult(
                    applied=False, changed=False, error="uci batch for lldpd failed"
                )
        changed = self._start(restart=bool(batch)) or bool(batch)
        log.info("LLDP enabled on %s", ",".join(interfaces))
        return ReconciliationResult(applied=True, changed=changed, command_count=len(batch))

    def _write_hostname(self, hostname: str) -> bool | None:
        """Write ``lldp_hostname``: True if it changed, False if not, None on error."""
        shown = self._runner.run(["uci", "-q", "show", "lldpd"])
        batch = build_hostname_batch(parse_lldpd_show(shown.stdout), hostname)
        if not batch:
            return False
        result = run_uci_batch(self._runner, [*batch, "commit lldpd"])
        if result.returncode != 0:
            self._runner.run(["uci", "revert", "lldpd"])
            return None
        log.info("LLDP system name set to %r", hostname)
        return True

    def _set_hostname(self, hostname: str) -> ReconciliationResult:
        """A SET with ``common`` but no ``lldp``: update the name, restart a running lldpd."""
        written = self._write_hostname(hostname)
        if written is None:
            return ReconciliationResult(applied=False, changed=False, error="uci batch for lldpd failed")
        if written and self._runner.run([self._init_script, "enabled"]).returncode == 0:
            self._cache = None
            self._runner.run([self._init_script, "restart"])
        return ReconciliationResult(applied=True, changed=written)

    def inform_item(self) -> dict[str, Any] | None:
        """Inform value for key ``lldp``; None while lldpd is not running.

        Only answers are cached: right after a (re)start lldpd may not answer
        yet, and the next inform should try again.
        """
        now = self._clock()
        if self._cache is not None and now - self._cache[0] < NEIGHBOUR_CACHE_SECONDS:
            return self._cache[1]
        output = self._neighbours()
        if output is None:
            self._cache = None
            return None
        item = {"lldps": [{"port": self._lan_port, "neighbors": parse_neighbours(output)}]}
        self._cache = (now, item)
        return item

    def _start(self, *, restart: bool) -> bool:
        is_enabled = self._runner.run([self._init_script, "enabled"]).returncode == 0
        if not is_enabled:
            self._runner.run([self._init_script, "enable"])
        if restart or not is_enabled:
            self._runner.run([self._init_script, "restart"])
            return True
        # Enabled but maybe not running (stopped by hand); start is a no-op
        # for a running procd service.
        self._runner.run([self._init_script, "start"])
        return False

    def _stop(self) -> bool:
        # Stop even when not enabled at boot: lldpd may have been started by hand.
        is_enabled = self._runner.run([self._init_script, "enabled"]).returncode == 0
        self._runner.run([self._init_script, "stop"])
        if is_enabled:
            self._runner.run([self._init_script, "disable"])
        return is_enabled


def _items(data: Any, key: str) -> list[Mapping[str, Any]]:
    value = data.get(key) if isinstance(data, Mapping) else None
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _first(data: Any, key: str) -> Mapping[str, Any]:
    items = _items(data, key)
    return items[0] if items else {}


def _value(data: Any, key: str) -> str:
    return str(_first(data, key).get("value", ""))


def _quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _unquote(value: str) -> str:
    return value.replace("'\\''", "'")
