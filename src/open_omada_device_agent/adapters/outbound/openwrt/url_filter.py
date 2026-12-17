"""EAP URL filtering on OpenWrt, by answering the SSID's DNS queries.

How it works (see url_filter_rules.py for the matching):

1. One dnsmasq instance per set of domain rules, on port 5354 and up, on the
   AP's LAN bridge. It answers 0.0.0.0 and :: for a blocked domain and
   forwards everything else to the AP's own upstream DNS servers.
2. An nftables netdev table on each filtered SSID interface. It takes DNS
   queries (port 53) from the clients, gives them the bridge's MAC and marks
   them, so the bridge hands them to the AP itself.
3. An inet table redirects marked queries to the instance's port.
   Conntrack puts the original DNS server back as the source of the answer.

Limits:

- Only SSIDs bridged into the AP's LAN bridge are filtered. An SSID on a
  VLAN bridge without an address on the AP is skipped with a warning.
- DNS over TLS (port 853) from a filtered SSID is dropped, so clients that
  try it first fall back to plain DNS. DNS over HTTPS, a resolver on another
  port, or a cached answer is not filtered.
- When an instance does not start, its SSIDs are not redirected, so their
  DNS keeps working.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.networking.url_filter import URL_POLICY_DENY, URL_POLICY_PERMIT, UrlFilterState
from .acl import parse_ssid_interfaces, wifi_devices
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .url_filter_rules import dnsmasq_options, interface_groups, url_host

log = logging.getLogger("open_omada.url_filter")

TABLE = "openomada_urlf"
BRIDGE = "br-lan"
FIRST_PORT = 5354
MARK_BASE = 0x4F550000
CHECK_SECONDS = 5.0
# Read ubus and UCI again this often even when no interface changed, in
# case ubus listed an interface late, and retry what failed.
RECHECK_SECONDS = 30.0
RESOLV_FILE = "/tmp/resolv.conf.d/resolv.conf.auto"


def dnsmasq_command(
    port: int, options: tuple[str, ...], bridge: str = BRIDGE, resolv_file: str = RESOLV_FILE
) -> tuple[str, ...]:
    return (
        "dnsmasq",
        "--keep-in-foreground",
        "--conf-file=/dev/null",
        f"--port={port}",
        f"--interface={bridge}",
        "--bind-dynamic",
        "--no-hosts",
        "--pid-file=",
        f"--no-dhcp-interface={bridge}",
        f"--resolv-file={resolv_file}",
        *options,
    )


def build_url_filter_tables(
    redirects: Mapping[str, tuple[int, int]], bridge_mac: str, bridge: str = BRIDGE
) -> str | None:
    """Both tables for {ifname: (mark, port)}, or None."""
    if not redirects:
        return None
    ingress = []
    for index, (ifname, (mark, _port)) in enumerate(sorted(redirects.items())):
        ingress.append(
            f"\tchain ssid_{index} {{\n"
            f'\t\ttype filter hook ingress device "{ifname}" priority -150; policy accept;\n'
            f"\t\tmeta l4proto {{ tcp, udp }} th dport 53 ether daddr set {bridge_mac} "
            f"meta pkttype set host meta mark set {mark:#x}\n"
            # DNS over TLS would go around the filter. Android's automatic
            # Private DNS falls back to port 53 when 853 fails (Observed:
            # lab phones sent only port 853 until it was dropped).
            "\t\tmeta l4proto { tcp, udp } th dport 853 drop\n"
            "\t}\n"
        )
    ports = sorted({value for value in redirects.values()})
    nat = "".join(
        f'\t\tiifname "{bridge}" meta mark {mark:#x} meta l4proto {{ tcp, udp }} th dport 53 redirect to :{port}\n'
        for mark, port in ports
    )
    return (
        f"table netdev {TABLE} {{\n{''.join(ingress)}}}\n"
        f"table inet {TABLE} {{\n\tchain prerouting {{\n"
        "\t\ttype nat hook prerouting priority dstnat - 5; policy accept;\n"
        f"{nat}\t}}\n}}\n"
    )


def check_url_rules(state: UrlFilterState) -> list[str]:
    errors = []
    for rule in state.rules.values():
        if rule.policy not in (URL_POLICY_DENY, URL_POLICY_PERMIT):
            errors.append(f"unsupported urlFiltering policy {rule.policy}")
        for url in rule.urls:
            if url_host(url) is None:
                log.warning("URL filter rule %s: no host name in %r; skipped", rule.rule_id, url)
    return errors


class OpenWrtUrlFilter:
    """Applies EAP URL filtering rules and keeps them working across Wi-Fi reloads."""

    def __init__(
        self,
        state_file: str | Path | None = None,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        spawn: Callable[[tuple[str, ...]], Any] | None = None,
        proc: Path = Path("/proc"),
        clock: Callable[[], float] = time.monotonic,
        bridge: str = BRIDGE,
        resolv_file: Path | None = None,
    ) -> None:
        self._bridge = bridge
        self._resolv_file = resolv_file
        self._warned: set[str] = set()
        self._proc = proc
        self._clock = clock
        self._checked_at = 0.0
        # Wi-Fi interfaces at the last full check; None forces the next one.
        self._devices: tuple[tuple[str, str], ...] | None = None
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._spawn = spawn or _spawn
        self._state_file = Path(state_file).expanduser() if state_file else None
        self._state = self._load()
        self._enabled = False
        # options -> (port, process) of the running dnsmasq instances.
        self._instances: dict[tuple[str, ...], tuple[int, Any]] = {}
        self._loaded: str | None = ""
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        self._lock = threading.Lock()
        # Instances an earlier agent run left: pid -> (port, start time).
        # None: not looked for yet. They stay until nothing is redirected to them.
        self._stale: dict[int, tuple[int, str]] | None = None

    @property
    def state(self) -> UrlFilterState:
        return self._state

    def reconcile(
        self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities
    ) -> ReconciliationResult:
        change = update.url_filter
        if change is None:
            return ReconciliationResult(applied=True, changed=False)
        new_state = self._state.apply(change)
        if change.rules and new_state.rules and not capabilities.supports_url_filter:
            return ReconciliationResult(applied=False, changed=False, error="URL filtering is not supported")
        errors = check_url_rules(new_state)
        if errors:
            return ReconciliationResult(applied=False, changed=False, error="; ".join(errors))
        with self._lock:
            self._enabled = capabilities.supports_url_filter
            if new_state != self._state:
                self._state = new_state
                self._save()
            ok, changed, error = self._sync_locked()
        if not ok:
            return ReconciliationResult(applied=False, changed=changed, error=error)
        return ReconciliationResult(applied=True, changed=changed)

    def start(self, enabled: bool, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        self._enabled = enabled

        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="url-filter", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Follow Wi-Fi reloads and restart a stopped instance. Never raises.

        Reads ubus and UCI only when an interface changed, an instance
        stopped, or ``RECHECK_SECONDS`` passed. Otherwise a round only lists
        /sys/class/net.
        """
        try:
            with self._lock:
                stopped = any(process.poll() is not None for _, process in self._instances.values())
                due = self._clock() - self._checked_at >= RECHECK_SECONDS
                if not stopped and not due and wifi_devices(self._sys_net) == self._devices:
                    return False
                ok, changed, _ = self._sync_locked()
                return ok and changed
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("URL filter sync failed")
            return False

    def _sync_locked(self) -> tuple[bool, bool, str]:
        self._checked_at = self._clock()
        devices = wifi_devices(self._sys_net)
        self._devices = devices
        groups: dict[tuple[str, ...], tuple[str, ...]] = {}
        error = ""
        if self._enabled and self._state.rules:
            interfaces = self._interfaces()
            if interfaces is None:
                self._devices = None
                return False, False, "could not read the Wi-Fi interfaces"
            names = {name for name, _ in devices}
            if any(name not in names for name in interfaces):
                # ubus lists an interface sysfs does not have yet (a reload
                # is still running): try again on the next round.
                self._devices = None
                return False, False, "Wi-Fi interfaces are changing"
            bridged = {name: source for name, source in interfaces.items() if self._bridge_of(name) == self._bridge}
            for name in sorted(set(interfaces) - set(bridged)):
                self._warn_once(name, "URL filter: %s is not on %s; not filtered", name, self._bridge)
            if not self._has_upstream():
                # Redirected queries would have nowhere to go: leave DNS alone.
                self._warn_once("upstream", "URL filter: no nameserver in %s; not filtering", self._resolv_path())
                error = "no upstream DNS server for the URL filter"
            else:
                for policies, names in interface_groups(self._state.rules.values(), bridged).items():
                    groups[dnsmasq_options(policies)] = names
        changed = self._start_instances(set(groups))
        redirects: dict[str, tuple[int, int]] = {}
        for index, (options, names) in enumerate(sorted(groups.items())):
            instance = self._instances.get(options)
            if instance is None:
                error = "a DNS filter instance did not start"
                continue
            for name in names:
                redirects[name] = (MARK_BASE + index, instance[0])
        table = build_url_filter_tables(redirects, self._bridge_mac(), self._bridge) if redirects else None
        if table == self._loaded and (table is None or devices == self._loaded_devices):
            self._stop_stale()
            return not error, self._stop_unused(set(groups)) or changed, error
        # Swap both tables in one transaction (see replace_table_script).
        script = "".join(f"table {family} {TABLE} {{}}\ndelete table {family} {TABLE}\n" for family in ("netdev", "inet"))
        script += table or ""
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            message = (result.stderr or result.stdout or "nft failed").strip()
            if table is None and not self._loaded and (self._enabled or self._stale):
                # An earlier run's redirects may still be there. Tried again
                # in 30 s; the SET changed nothing, so it does not fail.
                log.warning("URL filter: old tables not cleared: %s", message)
                return not error, changed, error
            if table is None and not self._loaded:
                # Only clearing a table that may not exist (no nft, or no
                # rule ever): not worth failing the SET, nor retrying.
                log.info("URL filter: tables not cleared: %s", message)
                self._loaded = None
                self._loaded_devices = devices
                return not error, changed, error
            # The old redirects are still there, so their instances stay too:
            # without them clients would have no DNS. Tried again in 30 s.
            log.warning("URL filter table not loaded: %s", message)
            return False, changed, message
        self._loaded = table
        self._loaded_devices = devices
        self._stop_unused(set(groups))
        self._stop_stale()
        log.info("URL filter: %s", f"{len(redirects)} SSID interfaces filtered" if table else "off")
        return not error, True, error

    def _stop_unused(self, wanted: set[tuple[str, ...]]) -> bool:
        """Stop instances nothing is redirected to any more."""
        unused = [options for options in self._instances if options not in wanted]
        for options in unused:
            _stop(self._instances.pop(options)[1])
        return bool(unused)

    def remove_leftovers(self) -> None:
        """With the feature off: stop instances an earlier agent run left.

        Call it after their redirects are gone.
        """
        with self._lock:
            self._stale = stale_instances(self._proc)
            self._stop_stale()

    def _stop_stale(self) -> None:
        if self._stale:
            stop_stale_instances(self._stale, self._proc)
        self._stale = {}

    def _start_instances(self, wanted: set[tuple[str, ...]]) -> bool:
        changed = False
        if self._stale is None:
            self._stale = stale_instances(self._proc)
        for options in list(self._instances):
            if self._instances[options][1].poll() is not None:
                del self._instances[options]
                changed = True
        used = {port for port, _ in self._instances.values()} | {port for port, _ in self._stale.values()}
        for options in sorted(wanted - set(self._instances)):
            port = next(p for p in range(FIRST_PORT, FIRST_PORT + 1000) if p not in used)
            try:
                process = self._spawn(dnsmasq_command(port, options, self._bridge, str(self._resolv_path())))
            except OSError as exc:
                log.warning("URL filter: dnsmasq did not start: %s", exc)
                continue
            time.sleep(0.2)
            if process.poll() is not None:
                log.warning("URL filter: dnsmasq on port %d stopped at once", port)
                continue
            used.add(port)
            self._instances[options] = (port, process)
            changed = True
        return changed

    def _interfaces(self) -> dict[str, tuple[int, int]] | None:
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        if status.returncode != 0 or uci.returncode != 0:
            return None
        return {
            name: source
            for source, names in parse_ssid_interfaces(status.stdout, uci.stdout).items()
            for name in names
        }

    def _resolv_path(self) -> Path:
        return self._resolv_file or Path(RESOLV_FILE)

    def _has_upstream(self) -> bool:
        try:
            text = self._resolv_path().read_text()
        except OSError:
            return False
        return any(line.split()[:1] == ["nameserver"] for line in text.splitlines())

    def _warn_once(self, key: str, message: str, *args: object) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message, *args)

    def _bridge_of(self, ifname: str) -> str | None:
        try:
            return os.path.basename(os.readlink(self._sys_net / ifname / "master"))
        except OSError:
            return None

    def _bridge_mac(self) -> str:
        try:
            return (self._sys_net / self._bridge / "address").read_text().strip()
        except OSError:
            return "00:00:00:00:00:00"

    def _load(self) -> UrlFilterState:
        if self._state_file is None or not self._state_file.exists():
            return UrlFilterState()
        try:
            return UrlFilterState.from_dict(json.loads(self._state_file.read_text()))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Ignoring unreadable URL filter state %s: %s", self._state_file, exc)
            return UrlFilterState()

    def _save(self) -> None:
        if self._state_file is None:
            return
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp.write_text(json.dumps(self._state.to_dict(), sort_keys=True) + "\n")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            log.warning("Could not save URL filter state to %s: %s", self._state_file, exc)


def stale_instances(proc: Path = Path("/proc")) -> dict[int, tuple[int, str]]:
    """dnsmasq instances an earlier agent run started: pid -> (port, start time)."""
    found: dict[int, tuple[int, str]] = {}
    signature = tuple(part.encode() for part in dnsmasq_command(0, ())[:3])
    for entry in proc.iterdir() if proc.is_dir() else ():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if tuple(argv[:3]) == signature:
            port = argv[3].removeprefix(b"--port=") if len(argv) > 3 else b""
            found[int(entry.name)] = (int(port) if port.isdigit() else 0, _start_time(entry))
    return found


def _start_time(entry: Path) -> str:
    """When the process started, in clock ticks since boot (proc(5), field 22)."""
    try:
        return (entry / "stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""


def stop_stale_instances(stale: dict[int, tuple[int, str]], proc: Path = Path("/proc")) -> int:
    """Stop these instances (BusyBox has no pkill).

    One may have ended since it was found, and another process may have its
    pid now. So each is looked up again first.
    """
    stopped = 0
    killed: list[str] = []
    running = stale_instances(proc)
    for pid in (pid for pid, found in stale.items() if running.get(pid) == found):
        try:
            os.kill(pid, signal.SIGTERM)
            stopped += 1
            killed.append(str(pid))
        except OSError:
            pass
    if stopped:
        log.info("URL filter: stopped %d DNS filter instance(s) left by an earlier run", stopped)
    # Wait for them to free their ports for later instances.
    deadline = time.monotonic() + 2.0
    while killed and time.monotonic() < deadline:
        killed = [pid for pid in killed if (proc / pid).exists()]
        if killed:
            time.sleep(0.1)
    return stopped


def _stop(process: Any) -> None:
    """Stop an instance and wait, so its port is free for the next one."""
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def _spawn(command: tuple[str, ...]) -> subprocess.Popen:
    return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
