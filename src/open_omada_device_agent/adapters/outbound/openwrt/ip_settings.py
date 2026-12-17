"""Device Config -> IP Settings: DHCP or a static LAN address on OpenWrt.

SET key ``lanSetting`` (connType 0 static, 1 DHCP) is applied to the UCI
``network.<lan>`` interface. A wrong address cuts the AP off from the
controller, so every change is guarded:

1. The SET is answered first; the network changes a moment later.
2. ``/etc/config/network`` is copied and a detached watchdog shell starts, both
   before the change is committed. The watchdog restores the copy and reloads
   the network unless the change is confirmed in time, even if the agent
   itself dies.
3. The agent confirms once the reload worked, netifd runs the new settings, and
   it can open a TCP connection to the controller's manage port.
4. After a rollback the controller still holds the bad setting and may send it
   again on the next full sync. The watchdog records it, and the agent does not
   apply that same change again until the AP reboots.
5. The copy and a ``pending`` note live on flash, because the new config is
   committed to flash at once. If the AP reboots before the change is
   confirmed, the watchdog is gone. When the agent starts and finds a note with
   no watchdog running, it guards the change again: a new watchdog and a new
   confirm window, then the same rollback.
   The agent and the watchdog decide by renaming the same note, so only one
   of them can. After a rollback the agent takes no other change until the
   watchdog has ended. A rollback that was cut off, or a change that was not
   saved completely, is always undone, also when the controller answers.
6. If only the agent restarted, the watchdog still runs. The agent goes on
   checking that change, and takes no other one until it is kept or undone.

The Management VLAN (management_vlan.py) runs through the same steps, in
the same batch when one SET carries both.

In DHCP mode the controller's fallback address is stored in the interface
(``openomada_fallback``, ``openomada_fallback_gateway``) and added by
``dhcp_fallback.DhcpFallback`` while DHCP gets no lease.
"""
from __future__ import annotations

import filecmp
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.networking.domain import LanIpSetting
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .owed_reload import OwedReloadNote
from .private_dir import private_dir, read_private
from .uci_batch import run_uci_batch
from .management_vlan import build_management_vlan_batch, moves_lan
from .uci_syntax import parse_uci_show, uci_quote
from .vlan_bridge import LAN_BRIDGE, release_vlan_bridges

log = logging.getLogger("open_omada.ip_settings")

APPLY_DELAY = 2.0  # let SET_RESPONSE reach the controller first
CONFIRM_TIMEOUT = 180.0
CONFIRM_INTERVAL = 5.0
# How long the watchdog waits for one reload, and for a uci it stopped (seconds).
RELOAD_TIMEOUT = 90
WRITER_TIMEOUT = 30
# The files of one change in the state directory, each named <kind>.<id>.
FILES = ("pending", "rolling", "confirmed", "committed", "commit", "network", "wireless")
ROLLBACK_SETTLE = 15.0  # after the watchdog restored the config and reloaded
RETRY_INTERVAL = 30.0  # for a rollback that did not work

FALLBACK_OPTION = "openomada_fallback"
FALLBACK_GATEWAY_OPTION = "openomada_fallback_gateway"

Endpoint = Callable[[], tuple[str, int] | None]
Connect = Callable[[str, int], bool]


def _address_error(kind: str, address: str | None, netmask: str | None, gateway: str | None) -> str | None:
    if not address or not netmask:
        return f"{kind} IP Settings need an IP address and a netmask"
    try:
        interface = ipaddress.IPv4Interface(f"{address}/{netmask}")
    except ValueError as exc:
        return f"invalid {kind} IP address or netmask: {exc}"
    network = interface.network
    if network.prefixlen < 31 and interface.ip in (network.network_address, network.broadcast_address):
        return f"{interface.ip} is the network or broadcast address of {network}"
    if gateway:
        try:
            gateway_ip = ipaddress.IPv4Address(gateway)
        except ValueError:
            return f"invalid {kind} gateway {gateway}"
        if gateway_ip not in network or gateway_ip == interface.ip:
            return f"{kind} gateway {gateway_ip} is not another address in {network}"
    return None


def validate_lan_setting(setting: LanIpSetting) -> str | None:
    if setting.mode == "dhcp":
        if not setting.fallback_enabled:
            return None
        return _address_error(
            "fallback", setting.fallback_ip, setting.fallback_netmask, setting.fallback_gateway
        )
    error = _address_error("static", setting.ip_address, setting.netmask, setting.gateway)
    if error:
        return error
    for server in setting.dns:
        # ip_address() takes any text after "%" as an IPv6 zone id, so a
        # scoped address is refused: a DNS server must be a plain address.
        try:
            ipaddress.ip_address(server)
        except ValueError:
            return f"invalid DNS server {server!r}"
        if "%" in server:
            return f"invalid DNS server {server!r}"
    return None


def static_cidr(setting: LanIpSetting) -> str:
    interface = ipaddress.IPv4Interface(f"{setting.ip_address}/{setting.netmask}")
    return f"{interface.ip}/{interface.network.prefixlen}"


def fallback_cidr(setting: LanIpSetting) -> str | None:
    """The DHCP fallback address as ``a.b.c.d/len``, or None when it is off."""
    if setting.mode != "dhcp" or not setting.fallback_enabled:
        return None
    interface = ipaddress.IPv4Interface(f"{setting.fallback_ip}/{setting.fallback_netmask}")
    return f"{interface.ip}/{interface.network.prefixlen}"


def parse_interface_show(text: str, interface: str) -> dict[str, Any]:
    """Parse ``uci show network.<iface>``; list options become tuples."""
    options: dict[str, Any] = {}
    pattern = re.compile(rf"^network\.{re.escape(interface)}\.([^=]+)=(.*)$")
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if match is None:
            continue
        name, raw = match.groups()
        values = re.findall(r"'((?:[^']|'\\'')*)'", raw) or [raw]
        values = [value.replace("'\\''", "'") for value in values]
        options[name] = values[0] if len(values) == 1 and name != "dns" else tuple(values)
    return options


def current_lan_setting(options: dict[str, Any]) -> LanIpSetting | None:
    """What the AP runs now, as Omada sees it (``None`` for other protocols)."""
    proto = options.get("proto")
    dns = tuple(options.get("dns", ()))
    if proto == "dhcp":
        try:
            fallback = ipaddress.IPv4Interface(options.get(FALLBACK_OPTION) or "")
        except ValueError:
            return LanIpSetting(mode="dhcp", dns=dns)
        return LanIpSetting(
            mode="dhcp",
            dns=dns,
            fallback_enabled=True,
            fallback_ip=str(fallback.ip),
            fallback_netmask=str(fallback.netmask),
            fallback_gateway=options.get(FALLBACK_GATEWAY_OPTION) or None,
        )
    if proto != "static":
        return None
    raw = options.get("ipaddr")
    raw = raw[0] if isinstance(raw, tuple) else raw
    if not raw:
        return None
    try:
        if "/" in raw:
            interface = ipaddress.IPv4Interface(raw)
        else:
            interface = ipaddress.IPv4Interface(f"{raw}/{options.get('netmask', '255.255.255.0')}")
    except ValueError:
        return None
    return LanIpSetting(
        mode="static",
        ip_address=str(interface.ip),
        netmask=str(interface.netmask),
        gateway=options.get("gateway") or None,
        dns=dns,
    )


def build_ip_batch(setting: LanIpSetting, options: dict[str, Any], interface: str) -> list[str]:
    """``uci batch`` lines that move ``network.<iface>`` to ``setting``."""
    section = f"network.{interface}"
    current = current_lan_setting(options)
    lines: list[str] = []
    fallback = fallback_cidr(setting)
    fallback_gateway = setting.fallback_gateway if fallback else None
    if setting.mode == "dhcp":
        if (
            current is not None
            and current.mode == "dhcp"
            and not any(key in options for key in ("ipaddr", "netmask", "gateway"))
            and options.get(FALLBACK_OPTION) == fallback
            and options.get(FALLBACK_GATEWAY_OPTION) == fallback_gateway
        ):
            return []
        lines.append(f"set {section}.proto='dhcp'")
        for option in ("ipaddr", "netmask", "gateway", "dns"):
            if option in options:
                lines.append(f"delete {section}.{option}")
        lines.extend(_set_or_delete(section, FALLBACK_OPTION, fallback, options))
        lines.extend(_set_or_delete(section, FALLBACK_GATEWAY_OPTION, fallback_gateway, options))
        return lines

    wanted = LanIpSetting(
        mode="static",
        ip_address=setting.ip_address,
        netmask=str(ipaddress.IPv4Interface(static_cidr(setting)).netmask),
        gateway=setting.gateway,
        dns=setting.dns,
    )
    stale = [o for o in ("netmask", FALLBACK_OPTION, FALLBACK_GATEWAY_OPTION) if o in options]
    if current == wanted and not stale:
        return []
    lines.append(f"set {section}.proto='static'")
    lines.append(f"set {section}.ipaddr='{uci_quote(static_cidr(setting))}'")
    if "netmask" in options:
        lines.append(f"delete {section}.netmask")
    if setting.gateway:
        lines.append(f"set {section}.gateway='{uci_quote(setting.gateway)}'")
    elif "gateway" in options:
        lines.append(f"delete {section}.gateway")
    if "dns" in options:
        lines.append(f"delete {section}.dns")
    for server in setting.dns:
        lines.append(f"add_list {section}.dns='{uci_quote(server)}'")
    for option in (FALLBACK_OPTION, FALLBACK_GATEWAY_OPTION):
        if option in options:
            lines.append(f"delete {section}.{option}")
    return lines


def _set_or_delete(section: str, option: str, value: str | None, options: dict[str, Any]) -> list[str]:
    if value:
        return [f"set {section}.{option}='{uci_quote(value)}'"] if options.get(option) != value else []
    return [f"delete {section}.{option}"] if option in options else []


def lan_setting_report(setting: LanIpSetting | None) -> dict[str, Any] | None:
    """``lanSetting`` for DEVICE_NEGOTIATION (ReportedLanSetting)."""
    if setting is None:
        return None
    if setting.mode == "dhcp":
        if not setting.fallback_enabled:
            return {"connType": 1, "useFallBack": False}
        report = {
            "connType": 1,
            "useFallBack": True,
            "fallBackIp": setting.fallback_ip,
            "fallBackMask": setting.fallback_netmask,
        }
        if setting.fallback_gateway:
            report["fallbackGateway"] = setting.fallback_gateway
        return report
    report: dict[str, Any] = {
        "connType": 0,
        "ipAddr": setting.ip_address,
        "netMask": setting.netmask,
    }
    if setting.gateway:
        report["gateway"] = setting.gateway
    if setting.dns:
        report["preferredDNS"] = setting.dns[0]
    if len(setting.dns) > 1:
        report["alternateDNS"] = setting.dns[1]
    return report


class OpenWrtIpSettings:
    """Command port for SET key ``lanSetting``, plus the adoption report."""

    def __init__(
        self,
        *,
        interface: str = "lan",
        lan_bridge: str = LAN_BRIDGE,
        runner: CommandRunner | None = None,
        controller_endpoint: Endpoint = lambda: None,
        connect: Connect | None = None,
        schedule: Callable[[Callable[[], None]], None] | None = None,
        spawn: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        network_config: Path = Path("/etc/config/network"),
        wireless_config: Path = Path("/etc/config/wireless"),
        state_dir: Path = Path("/etc/open-omada/ip-rollback"),
        runtime_dir: Path = Path("/tmp/open-omada-ip-settings"),
        boot_id: Callable[[], str] | None = None,
        watchdog_alive: Callable[[str], bool] | None = None,
        confirm_timeout: float = CONFIRM_TIMEOUT,
        on_address_changed: Callable[[], None] = lambda: None,
    ) -> None:
        self._interface = interface
        self._lan_bridge = lan_bridge
        self._runner = runner or SubprocessRunner()
        self._endpoint = controller_endpoint
        self._connect = connect or _tcp_reachable
        self._schedule = schedule or _delayed_thread
        self._spawn = spawn or _spawn_detached
        self._sleep = sleep
        self._clock = clock
        self._network_config = network_config
        self._wireless_config = wireless_config
        self._state_dir = state_dir  # flash: survives a reboot
        self._runtime_dir = runtime_dir  # RAM: forgotten at a reboot
        self._boot_id = boot_id or _read_boot_id
        self._watchdog_alive = watchdog_alive or _watchdog_running
        self._confirm_timeout = confirm_timeout
        self._on_address_changed = on_address_changed
        self._busy = threading.Lock()  # held from scheduling until confirm or rollback
        self._pending = ""  # fingerprint of the change that holds the lock
        # A reload that is due after the old config was put back.
        self._owed = OwedReloadNote(runtime_dir / "reload.json")
        self._reload_due: dict[str, Any] = {}

    def current(self) -> LanIpSetting | None:
        shown = self._runner.run(["uci", "-q", "show", f"network.{self._interface}"])
        if shown.returncode != 0:
            return None
        return current_lan_setting(parse_interface_show(shown.stdout, self._interface))

    def report(self) -> dict[str, Any] | None:
        return lan_setting_report(self.current())

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        batch: list[str] = []
        moved = False
        setting = update.lan_ip
        if setting is not None and not capabilities.supports_ip_settings:
            log.info("IP Settings received; not applied (OMADA_CAP_IP_SETTINGS=false or no uci)")
        elif setting is not None:
            error = validate_lan_setting(setting)
            if error:
                return ReconciliationResult(applied=False, changed=False, error=error)
            shown = self._runner.run(["uci", "-q", "show", f"network.{self._interface}"])
            options = parse_interface_show(shown.stdout, self._interface)
            if not options:
                return ReconciliationResult(
                    applied=False, changed=False, error=f"network.{self._interface} not found"
                )
            ip_lines = build_ip_batch(setting, options, self._interface)
            batch += ip_lines
            moved = bool(ip_lines) and _address_changes(current_lan_setting(options), setting)
        vlan = update.management_vlan
        if vlan is not None and vlan.enabled and not capabilities.supports_management_vlan:
            return ReconciliationResult(
                applied=False, changed=False,
                error="management VLAN requested but platform capability is disabled",
            )
        if vlan is not None and capabilities.supports_management_vlan:
            network = self._runner.run(["uci", "-q", "show", "network"])
            wireless = self._runner.run(["uci", "-q", "show", "wireless"])
            if network.returncode != 0 or wireless.returncode != 0:
                return ReconciliationResult(
                    applied=False, changed=False,
                    error="cannot read the network or wireless config for the management VLAN",
                )
            vlan_lines, error = build_management_vlan_batch(
                vlan,
                parse_uci_show(network.stdout, "network"),
                parse_uci_show(wireless.stdout),
                interface=self._interface,
                lan_bridge=self._lan_bridge,
            )
            if error:
                return ReconciliationResult(applied=False, changed=False, error=error)
            if vlan_lines:
                log.info("Management VLAN: %s in %.0fs", "on " + str(vlan.vlan_id) if vlan.enabled else "off", APPLY_DELAY)
            batch += vlan_lines
            # The address moves to another VLAN; the session is bound to the old one.
            moved = moved or moves_lan(vlan_lines, self._interface)
        if not batch:
            return ReconciliationResult(applied=True, changed=False)
        if self._rolled_back(_fingerprint(batch)):
            log.warning(
                "IP Settings: not applied; this change was rolled back earlier because the "
                "controller was unreachable. Correct the IP Settings in the controller."
            )
            return ReconciliationResult(applied=True, changed=False)
        # One change at a time: a second apply started before the first is
        # confirmed would snapshot the new config as its rollback and undo the
        # first watchdog's rollback.
        if not self._busy.acquire(blocking=False):
            if self._pending == _fingerprint(batch):
                log.info("IP Settings: this change is already being applied")
                return ReconciliationResult(applied=True, changed=False)
            return ReconciliationResult(
                applied=False, changed=False,
                error="another IP or management VLAN change is still being checked; "
                f"send this one again in {self._confirm_timeout:.0f}s",
            )
        log.info(
            "IP Settings: changing %s in %.0fs (rollback after %.0fs without the controller)",
            self._interface,
            APPLY_DELAY,
            self._confirm_timeout,
        )
        self._pending = _fingerprint(batch)

        def job() -> None:
            try:
                self._apply(batch, moved=moved)
            finally:
                self._busy.release()

        try:
            self._schedule(job)
        except BaseException:
            self._busy.release()
            raise
        return ReconciliationResult(applied=True, changed=True, command_count=len(batch))

    @property
    def _rejected_file(self) -> Path:
        # In RAM, so a reboot forgets it, as the module docstring says.
        return self._runtime_dir / "rolled-back"

    def recover_after_reboot(self) -> int:
        """Go on with a change an earlier agent run left unconfirmed.

        Without a watchdog (the AP rebooted, or the old config could not be
        put back) it is guarded again. With one, only the checks go on.

        Returns how many changes are guarded. Call it once at startup.
        """
        self._make_private()
        if due := self._owed.load():
            self._owe_reload(due)
        try:
            files = [(kind, path.name.split(".", 1)[1]) for kind in FILES for path in self._state_dir.glob(f"{kind}.*")]
        except OSError:
            return 0
        boot = self._boot_id()
        tokens = sorted({token for kind, token in files if kind in ("pending", "rolling", "confirmed")})
        for token in {token for _, token in files} - set(tokens):
            self._forget(token)  # left from before the change began, or after it ended
        for token in tokens:
            if (self._state_dir / f"confirmed.{token}").exists():
                self._forget(token)
                continue
            # Asked before the note is read: the watchdog may take it.
            running = self._watchdog_alive(token)
            fields = _read_note(self._state_dir / f"pending.{token}") or _read_note(self._state_dir / f"rolling.{token}")
            wireless = fields.get("wireless") == "1"
            # A change that was not saved completely, such as the network
            # without the wireless config, must not be kept.
            complete = fields.get("steps") != "1" or (self._state_dir / f"committed.{token}").exists()
            if not running and not self._copies_exist(token, wireless=wireless):
                log.error(
                    "IP Settings: an unconfirmed change was found, but its "
                    "rollback copy is missing; the current network config is kept"
                )
                self._forget(token)
                continue
            if not self._busy.acquire(blocking=False):
                return 0
            started: float | None = None
            # After a reboot the AP already runs the new config. In the same
            # boot the agent may have stopped before it reloaded the network.
            reload = not boot or fields.get("boot") == boot
            if running:
                try:
                    # The monotonic clock is the same for every process in one boot.
                    started = float(fields["started"])
                    # Its timer may be of another length than this version's.
                    started += float(fields["timeout"]) - self._confirm_timeout
                except (KeyError, ValueError):
                    # A note from an older version: when the watchdog acts is
                    # unknown, so the agent only waits for it.
                    started = None
                log.warning("IP Settings: found a change that is still being checked; its rollback timer runs")
            elif not complete or (self._state_dir / f"rolling.{token}").exists():
                log.warning("IP Settings: found a change that was not undone completely; putting the old config back")
            else:
                log.warning(
                    "IP Settings: found a change that was never confirmed; "
                    "rolling back in %.0fs unless the controller is reachable",
                    self._confirm_timeout,
                )
            self._pending = fields.get("fingerprint", "")

            def job(token: str = token, fields: dict[str, str] = fields, started: float | None = started,
                    reload: bool = reload, wireless: bool = wireless, complete: bool = complete) -> None:
                try:
                    self._see_through(
                        token, started=started, reload=reload, wireless=wireless,
                        moved=fields.get("moved") == "1", fingerprint=fields.get("fingerprint", ""),
                        may_keep=complete,
                    )
                finally:
                    self._busy.release()

            try:
                self._schedule(job)
            except BaseException:
                self._busy.release()
                raise
            return 1  # one change at a time, like reconcile()
        return 0

    def _make_private(self) -> None:
        """Copies an older version made were readable by every user."""
        try:
            if self._state_dir.is_dir():
                self._state_dir.chmod(0o700)
                for path in self._state_dir.iterdir():
                    path.chmod(0o600)
        except OSError as exc:
            log.warning("IP Settings: could not restrict %s: %s", self._state_dir, exc)

    def _forget(self, token: str) -> None:
        for name in FILES:
            (self._state_dir / f"{name}.{token}").unlink(missing_ok=True)

    def _copies_exist(self, token: str, *, wireless: bool) -> bool:
        names = ("network", "wireless") if wireless else ("network",)
        return all((self._state_dir / f"{name}.{token}").exists() for name in names)

    def _rolled_back(self, fingerprint: str) -> bool:
        return bool(fingerprint) and (read_private(self._rejected_file) or "").strip() == fingerprint

    def _apply(self, batch: list[str], *, moved: bool = True) -> None:
        token = uuid.uuid4().hex[:12]
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._state_dir.chmod(0o700)  # the wireless copy holds Wi-Fi keys
        rollback = self._state_dir / f"network.{token}"
        wireless_rollback = self._state_dir / f"wireless.{token}"
        note = self._state_dir / f"pending.{token}"
        wireless = any(line.startswith(("set wireless.", "delete wireless.")) for line in batch)
        fingerprint = _fingerprint(batch)
        # On flash, and synced before uci commits the new config, so a power
        # cut at any point leaves either the old config or a way back to it.
        _durable_copy(self._network_config, rollback)
        if wireless:
            _durable_copy(self._wireless_config, wireless_rollback)
        _write_note(note, {
            "fingerprint": fingerprint,
            "boot": self._boot_id(),
            "wireless": "1" if wireless else "0",
            "moved": "1" if moved else "0",
            "started": repr(self._clock()),
            "timeout": repr(self._confirm_timeout),
            "steps": "1",  # ``committed`` says when the change is saved completely
        })
        commits = ["commit network", *(["commit wireless"] if wireless else [])]
        # The watchdog removes this file and stops the uci that reads it, so
        # nothing is committed after it puts the old config back.
        commit_file = self._state_dir / f"commit.{token}"
        # Started before the commit: if the agent stops at any point after it,
        # the old config still goes back. Without a note it does nothing.
        try:
            with open(os.open(commit_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
                handle.write("\n".join([*batch, *commits]) + "\n")
            started = self._start_watchdog(token, wireless=wireless, fingerprint=fingerprint)
        except BaseException:
            self._forget(token)
            raise

        result = run_uci_batch(self._runner, [*batch, *commits], file=commit_file)
        commit_file.unlink(missing_ok=True)
        if result.returncode != 0:
            copies = [(rollback, self._network_config), *([(wireless_rollback, self._wireless_config)] if wireless else [])]
            # Something still staged would be saved by the next commit.
            staged = [self._runner.run(["uci", "changes", config.name]) for _, config in copies]
            if (
                all(_same_file(copy, config) for copy, config in copies)
                and all(result.returncode == 0 and not result.stdout.strip() for result in staged)
                and self._keep(token)
            ):
                log.warning("IP Settings: uci batch failed; nothing changed")
                return
            # A part may be saved. Only the watchdog puts files back, so that
            # two of them never do it at once. It does it now: meanwhile a Wi-Fi
            # change from the controller would be lost.
            log.error("IP Settings: uci batch failed; the old config goes back")
            try:
                os.rename(self._state_dir / f"pending.{token}", self._state_dir / f"rolling.{token}")
            except OSError:
                pass  # the watchdog has it, or does it when the timer is up
            self._see_through(
                token, started=started, reload=True, wireless=wireless, moved=moved,
                fingerprint=fingerprint, may_keep=False,
            )
            # The setting itself was not tried, so it may come again.
            self._rejected_file.unlink(missing_ok=True)
            return
        try:
            (self._state_dir / f"committed.{token}").touch(mode=0o600)
            _sync_dir(self._state_dir)
        except OSError as exc:
            log.warning("IP Settings: could not note that the change is saved: %s", exc)
        release_vlan_bridges(self._runner, batch)
        self._see_through(
            token, started=started, reload=True, wireless=wireless, moved=moved, fingerprint=fingerprint
        )

    def _see_through(
        self,
        token: str,
        *,
        started: float | None,
        reload: bool,
        wireless: bool,
        moved: bool,
        fingerprint: str,
        may_keep: bool = True,
    ) -> None:
        """Check a change until it is kept or undone.

        ``started`` is when its watchdog started, or None when there is none
        or that is unknown. The caller holds the lock until this returns: a
        change made before that would take the config that failed as its
        rollback copy.
        """
        note = self._state_dir / f"pending.{token}"
        rolling = self._state_dir / f"rolling.{token}"
        undo = not may_keep
        tries = 0
        while True:
            # Once an undo began, a part of the old config may be back. Such a
            # mix is never kept, also when the controller answers.
            undo = undo or rolling.exists()
            if not undo and started is not None and self._confirm(
                token, started, wireless=wireless, moved=moved, reload=reload
            ):
                return
            while self._watchdog_alive(token):
                self._sleep(CONFIRM_INTERVAL)
            undo = undo or rolling.exists()
            if not note.exists() and not rolling.exists():
                self._forget(token)  # a marker this process wrote late
                break  # undone
            if not self._copies_exist(token, wireless=wireless):
                if not rolling.exists():  # else it was about to remove its note too
                    log.error("IP Settings: the rollback copy is missing; the current network config is kept")
                self._forget(token)
                break
            if undo and self._rolled_back(fingerprint):
                # The old config is back on flash, only its reload failed. That
                # must not keep a better setting from the controller away.
                self._owe_reload({"network": True, "wifi": wireless, "moved": moved})
                self._forget(token)
                return
            if started is not None:
                log.error("IP Settings: the rollback did not work; trying again")
                reload = True
            if undo and tries:
                self._sleep(RETRY_INTERVAL)
            tries += 1
            try:
                started = self._clock()
                if not undo:
                    self._note_start(note, started)
                self._start_watchdog(
                    token, wireless=wireless, fingerprint=fingerprint, timeout=0 if undo else self._confirm_timeout
                )
            except OSError as exc:
                log.error("IP Settings: the rollback timer did not start: %s", exc)
                self._sleep(RETRY_INTERVAL)
        if moved:
            # The controller session has to use the old address again.
            self._sleep(ROLLBACK_SETTLE)
            self._on_address_changed()

    def _owe_reload(self, due: dict[str, Any]) -> None:
        """Reload in the background until it works. It does not hold the lock."""
        running = bool(self._reload_due)
        self._reload_due = {
            key: bool(due.get(key) or self._reload_due.get(key)) for key in ("network", "wifi", "moved")
        }
        self._owed.save(self._reload_due)
        if not running:
            self._schedule(self._retry_reload)

    def _retry_reload(self) -> None:
        while (due := self._reload_due) and (due.get("network") or due.get("wifi")):
            commands = _reload_commands(bool(due.get("wifi")), network=bool(due.get("network")))
            # A change that is being checked reloads the network itself.
            if not self._busy.locked() and not self._run_reloads(commands):
                log.warning("IP Settings: the reload after the rollback worked now")
                if due.get("moved"):
                    self._sleep(ROLLBACK_SETTLE)
                    self._on_address_changed()
                continue  # a later rollback may have added one
            self._sleep(RETRY_INTERVAL)

    def _reload_done(self, service: str) -> None:
        if self._reload_due.get(service):
            left = {**self._reload_due, service: False}
            self._reload_due = left if left.get("network") or left.get("wifi") else {}
            self._owed.save(self._reload_due)

    def _note_start(self, note: Path, started: float) -> None:
        """Tell a later agent run when the watchdog acts."""
        fields = {
            **_read_note(note), "boot": self._boot_id(),
            "started": repr(started), "timeout": repr(self._confirm_timeout),
        }
        try:
            _write_note(note, fields)
        except OSError as exc:
            log.warning("IP Settings: could not update %s: %s", note, exc)

    def _start_watchdog(
        self, token: str, *, wireless: bool, fingerprint: str, timeout: float | None = None
    ) -> float:
        """Start the watchdog shell; returns when it started."""
        rollback = self._state_dir / f"network.{token}"
        wireless_rollback = self._state_dir / f"wireless.{token}"
        confirm = self._state_dir / f"confirmed.{token}"
        started = self._clock()
        private_dir(self._runtime_dir)
        self._spawn(_watchdog_script(
            rollback=rollback,
            confirm=confirm,
            network_config=self._network_config,
            wireless=(wireless_rollback, self._wireless_config) if wireless else None,
            timeout=self._confirm_timeout if timeout is None else timeout,
            rejected=self._rejected_file,
            fingerprint=fingerprint,
            note=self._state_dir / f"pending.{token}",
            rolling=self._state_dir / f"rolling.{token}",
        ))
        return started

    def _confirm(self, token: str, started: float, *, wireless: bool, moved: bool, reload: bool) -> bool:
        """Make the change live, then keep it if the controller answers.

        True when it was kept.
        """
        deadline = started + self._confirm_timeout - CONFIRM_INTERVAL
        if self._clock() >= deadline:
            return False  # the watchdog acts now: no reload next to its own
        reloads = _reload_commands(wireless) if reload else []
        if reload:
            reloads = self._run_reloads(reloads)
            if moved:
                # The controller session is bound to the old address.
                self._on_address_changed()

        while self._clock() < deadline:
            self._sleep(CONFIRM_INTERVAL)
            # The controller may still answer on the old address, so that
            # alone does not show that the new settings work.
            if reloads:
                reloads = self._run_reloads(reloads)
                continue
            if not self._is_live():
                continue
            endpoint = self._endpoint()
            # The checks take time, and the watchdog may act meanwhile.
            if not endpoint or not self._connect(*endpoint) or self._clock() >= deadline + CONFIRM_INTERVAL / 2:
                continue
            if self._keep(token):
                log.info("IP Settings: controller reachable at %s:%d; change kept", *endpoint)
                return True
            break
        log.warning("IP Settings: change not confirmed; the watchdog restores the previous network config")
        return False

    def _keep(self, token: str) -> bool:
        """Take the note, so the watchdog leaves the change alone.

        The watchdog takes it by a rename too. Only one of them gets it.
        """
        try:
            os.rename(self._state_dir / f"pending.{token}", self._state_dir / f"confirmed.{token}")
        except OSError as exc:
            log.warning("IP Settings: the change could not be kept: %s", exc)
            return False
        _sync_dir(self._state_dir)
        return True

    def _run_reloads(self, commands: list[list[str]]) -> list[list[str]]:
        """Run the reloads; returns the ones that failed and all after them."""
        for index, command in enumerate(commands):
            result = self._runner.run(command)
            if result.returncode != 0:
                log.warning(
                    "IP Settings: %s failed: %s", " ".join(command), (result.stderr or result.stdout or "").strip()
                )
                return commands[index:]
            self._reload_done("wifi" if command[0] == "wifi" else "network")
        return []

    def _is_live(self) -> bool:
        """Whether netifd runs the interface as UCI has it. False when unknown."""
        shown = self._runner.run(["uci", "-q", "show", f"network.{self._interface}"])
        status = self._runner.run(["ubus", "call", f"network.interface.{self._interface}", "status"])
        try:
            live = json.loads(status.stdout)
        except ValueError:
            return False
        if shown.returncode != 0 or status.returncode != 0 or not isinstance(live, dict):
            return False
        return interface_is_live(parse_interface_show(shown.stdout, self._interface), live)


def _reload_commands(wifi: bool, *, network: bool = True) -> list[list[str]]:
    return [*([["/etc/init.d/network", "reload"]] if network else []), *([["wifi", "reload"]] if wifi else [])]


def interface_is_live(options: dict[str, Any], live: dict[str, Any]) -> bool:
    """Compare the UCI interface with ``ubus call network.interface.<name> status``."""
    if not live.get("proto") or live["proto"] != options.get("proto"):
        return False
    if options.get("device") and live.get("device") and options["device"] != live["device"]:
        return False
    wanted = current_lan_setting(options)
    if wanted is None or wanted.mode != "static" or not wanted.ip_address:
        return True
    addresses = live.get("ipv4-address")
    return isinstance(addresses, list) and any(
        isinstance(item, dict) and f"{item.get('address')}/{item.get('mask')}" == static_cidr(wanted)
        for item in addresses
    )


def _address_changes(current: LanIpSetting | None, wanted: LanIpSetting) -> bool:
    if current is None or current.mode != wanted.mode:
        return True
    if wanted.mode == "dhcp":
        return False
    return static_cidr(current) != static_cidr(wanted)


def _fingerprint(batch: list[str]) -> str:
    return hashlib.sha256("\n".join(batch).encode()).hexdigest()[:16]


def _read_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _watchdog_running(token: str, proc: Path = Path("/proc")) -> bool:
    """Whether the watchdog shell of ``token`` runs: its script names the token."""
    needle = f"confirmed.{token}".encode()
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            if needle in cmdline.read_bytes():
                return True
        except OSError:
            continue  # the process ended
    return False


def _read_note(note: Path) -> dict[str, str]:
    try:
        lines = note.read_text().splitlines()
    except OSError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line)


def _write_note(note: Path, fields: dict[str, str]) -> None:
    temporary = note.with_name(note.name + ".new")
    with open(temporary, "w") as handle:
        handle.write("".join(f"{key}={value}\n" for key, value in fields.items()))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, note)
    _sync_dir(note.parent)


def _same_file(copy: Path, config: Path) -> bool:
    try:
        return filecmp.cmp(copy, config, shallow=False)
    except OSError:
        return False


def _durable_copy(source: Path, target: Path) -> None:
    """Copy in one step: ``target`` is the old or the new file, never a part.

    A new file is readable by root only. An existing one keeps its mode.
    """
    temporary = target.with_name(f".{target.name}.new")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "wb") as handle, open(source, "rb") as original:
        shutil.copyfileobj(original, handle)
        if target.exists():
            os.fchmod(handle.fileno(), target.stat().st_mode & 0o777)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    _sync_dir(target.parent)


def _sync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _watchdog_script(
    *,
    rollback: Path,
    confirm: Path,
    network_config: Path,
    timeout: float,
    rejected: Path,
    fingerprint: str,
    note: Path,
    rolling: Path,
    wireless: tuple[Path, Path] | None = None,
) -> str:
    # The watchdog and the agent decide by renaming the same note, so only one
    # of them can: to ``rolling`` (undo) here, to ``confirm`` (keep) there.
    # Once it is ``rolling``, only the undo goes on: at the next agent start too.
    # Then the uci that writes the change is stopped, so it cannot commit after
    # this. The name of its file is in quotes in two parts, so that this
    # script does not look like that uci in the process list.
    # OpenWrt has no timeout command, so ``run`` stops a reload that hangs.
    # The change is recorded as rolled back only when the old config was really
    # put back. The copies and the note stay until the reload worked too, so
    # the agent goes on at its next start, or a person can restore it.
    # Each file is written next to its copy first and then moved over the live
    # one, so a power cut leaves no half-written config.
    # The wireless copy, when there is one, goes back first: the network
    # reload then brings up SSIDs on the networks they had.
    files = [*([wireless] if wireless else []), (rollback, network_config)]
    stage = " && ".join(
        # ``cp -p`` first, to keep the mode of the live file, if there is one.
        f"{{ [ ! -e '{config}' ] || cp -p '{config}' '{copy}.new'; }} && cat '{copy}' > '{copy}.new'"
        for copy, config in files
    )
    move = " && ".join(f"mv '{copy}.new' '{config}'" for copy, config in files)
    leftover = " ".join(f"'{copy}.new'" for copy, _ in files)
    network_reload = "{ run /etc/init.d/network reload || { sleep 5; run /etc/init.d/network reload; }; }"
    reload = network_reload + (" && run wifi reload" if wireless else "")
    directory, token = rollback.parent, rollback.name.split(".", 1)[1]
    revert = "; ".join(f"run uci -q revert {config.name}" for _, config in files)
    committed = f"'{directory}/committed.{token}'"
    remove = " ".join(f"'{copy}'" for copy, _ in files)
    return (
        # The agent renames the note to ``rolling`` to have the undo now.
        f"n=0; while [ $n -lt {int(timeout)} ] && [ ! -f '{rolling}' ]; do sleep 1; n=$((n+1)); done; umask 077; "
        f"run() {{ \"$@\" & p=$!; n=0; while kill -0 $p 2>/dev/null; do "
        f"[ $n -lt {RELOAD_TIMEOUT} ] || {{ kill -9 $p; wait $p; return 1; }}; sleep 1; n=$((n+1)); done; wait $p; }}; "
        f"writers() {{ grep -l 'commit[.]{token}' /proc/[0-9]*/cmdline 2>/dev/null; }}; "
        f"if [ ! -f '{rolling}' ] && ! mv '{note}' '{rolling}' 2>/dev/null; then "
        f"if [ -f '{confirm}' ]; then rm -f {remove} {committed} '{confirm}' '{rejected}'; exit 0; fi; "
        # No note: the change was never committed, or the agent cleaned up.
        # A note that cannot be renamed (flash full) does not stop the rollback.
        f"[ -f '{note}' ] || exit 0; fi; "
        f"rm -f '{directory}/commit''.{token}'; n=0; while w=$(writers); [ -n \"$w\" ]; do "
        "for c in $w; do c=${c#/proc/}; kill -9 ${c%/cmdline} 2>/dev/null; done; "
        f"[ $n -lt {WRITER_TIMEOUT} ] || {{ logger -t open-omada 'IP Settings: uci does not stop'; exit 1; }}; "
        f"n=$((n+1)); sleep 1; done; {revert}; "
        f"if {stage} && sync && {move}; then "
        f"sync; echo {fingerprint} > '{rejected}'; "
        f"if {reload}; then rm -f {remove} {committed} '{rolling}' '{note}'; "
        "logger -t open-omada 'IP Settings rolled back: change not confirmed'; "
        "else "
        "logger -t open-omada 'IP Settings rolled back, but the reload FAILED: reboot the AP'; fi; "
        f"else rm -f {leftover}; "
        f"logger -t open-omada 'IP Settings rollback FAILED: restore {network_config} from {rollback} by hand'; "
        "fi"
    )


def _tcp_reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def _delayed_thread(target: Callable[[], None]) -> None:
    def run() -> None:
        time.sleep(APPLY_DELAY)
        try:
            target()
        except Exception:  # noqa: BLE001 - never kill the agent over this
            log.exception("IP Settings apply failed")

    threading.Thread(target=run, name="ip-settings", daemon=True).start()


def _spawn_detached(script: str) -> None:
    subprocess.Popen(
        ["/bin/sh", "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env={"PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")},
    )
