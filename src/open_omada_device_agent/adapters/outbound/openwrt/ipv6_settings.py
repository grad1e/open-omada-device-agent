"""Device Config -> IP Settings -> IPv6 (``lanv6Setting``) -> OpenWrt.

The controller turns IPv6 on or off per AP with ``ipv6DialEnable``. When it
is on, ``connType`` 1 (Dynamic) gets an address from router advertisements
and DHCPv6, and 0 (Static) uses ``ipv6Addr``/``prefixLen``/``gateway``.

The agent owns one interface, ``network.omada_lan6``, on the LAN bridge:
``proto dhcpv6`` (address only, no prefix request) or ``proto static``. Off
removes it. The IPv4 LAN interface is never touched, so a wrong IPv6
setting cannot cut the AP off the controller.

``ipv6List`` in deviceInfo reports the bridge's IPv6 addresses while the
interface exists, link-local first, and ``[]`` otherwise. That is what an
EAP225 sends (Observed: lab controller, 2026-12-09).
"""
from __future__ import annotations

import ipaddress
import logging
import threading
from pathlib import Path

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.networking.domain import LanIpv6Setting
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .addresses import is_plain_ip
from .owed_reload import OwedReloadNote
from .uci_batch import maybe_committed_configs, run_uci_batch
from .uci_syntax import uci_quote

log = logging.getLogger("open_omada.ipv6")

SECTION = "network.omada_lan6"
INTERFACE = "omada_lan6"

# /proc/net/if_inet6 flags: tentative and DAD-failed addresses are not usable.
IFA_F_DADFAILED = 0x08
IFA_F_TENTATIVE = 0x40
SCOPE_LINK = 0x20
SCOPE_GLOBAL = 0x00


def validate_ipv6_setting(setting: LanIpv6Setting) -> str | None:
    """An error for a setting that cannot be applied, else None."""
    if not setting.enabled:
        return None
    for server in setting.dns:
        if not _is_ipv6(server):
            return f"IPv6 DNS server {server!r} is not an IPv6 address"
    if setting.mode != "static":
        return None
    if not setting.address or not _is_ipv6(setting.address):
        return f"IPv6 address {setting.address!r} is not valid"
    if setting.prefix_len is None or not 1 <= setting.prefix_len <= 128:
        return f"IPv6 prefix length {setting.prefix_len!r} is not 1 to 128"
    if setting.gateway and not _is_ipv6(setting.gateway):
        return f"IPv6 gateway {setting.gateway!r} is not valid"
    return None


def wanted_options(setting: LanIpv6Setting, device: str) -> dict[str, str | tuple[str, ...]]:
    """The ``omada_lan6`` options for ``setting``; empty when IPv6 is off."""
    if not setting.enabled:
        return {}
    options: dict[str, str | tuple[str, ...]] = {"device": device}
    if setting.mode == "static":
        options["proto"] = "static"
        options["ip6addr"] = f"{setting.address}/{setting.prefix_len}"
        if setting.gateway:
            options["ip6gw"] = setting.gateway
    else:
        options["proto"] = "dhcpv6"
        options["reqaddress"] = "try"
        options["reqprefix"] = "no"
        if setting.dns:
            options["peerdns"] = "0"
    if setting.dns:
        options["dns"] = tuple(setting.dns)
    return options


def parse_uci_show(text: str) -> dict[str, str | tuple[str, ...]]:
    """Options of ``omada_lan6`` from ``uci -q show network.omada_lan6``."""
    options: dict[str, str | tuple[str, ...]] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key.startswith(SECTION + "."):
            continue
        name = key[len(SECTION) + 1:]
        values = tuple(part.strip("'") for part in value.split("' '")) if name == "dns" else None
        options[name] = values if values is not None else value.strip("'")
    return options


def build_batch(options: dict[str, str | tuple[str, ...]], exists: bool) -> list[str]:
    lines = [f"delete {SECTION}"] if exists else []
    if options:
        lines.append(f"set {SECTION}=interface")
        for name, value in options.items():
            if isinstance(value, tuple):
                lines.extend(f"add_list {SECTION}.{name}='{uci_quote(item)}'" for item in value)
            else:
                lines.append(f"set {SECTION}.{name}='{uci_quote(value)}'")
    lines.append("commit network")
    return lines


def read_ipv6_addresses(device: str, path: Path = Path("/proc/net/if_inet6")) -> list[str]:
    """Usable IPv6 addresses of ``device``: link-local first, then global."""
    try:
        text = path.read_text()
    except OSError:
        return []
    link: list[str] = []
    other: list[str] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) != 6 or fields[5] != device:
            continue
        try:
            scope = int(fields[3], 16)
            flags = int(fields[4], 16)
            address = str(ipaddress.IPv6Address(int(fields[0], 16)))
        except ValueError:
            continue
        if flags & (IFA_F_DADFAILED | IFA_F_TENTATIVE):
            continue
        if scope == SCOPE_LINK:
            link.append(address)
        elif scope == SCOPE_GLOBAL:
            other.append(address)
    return link + other


class OpenWrtIpv6Settings:
    """Command port for ``lanv6Setting`` and the source of ``ipv6List``."""

    def __init__(
        self,
        *,
        device: str,
        runner: CommandRunner | None = None,
        if_inet6: Path = Path("/proc/net/if_inet6"),
        reload_note: Path | None = None,
    ) -> None:
        self._device = device
        self._runner = runner or SubprocessRunner()
        self._if_inet6 = if_inet6
        self._enabled: bool | None = None
        self._note = OwedReloadNote(reload_note)
        self._reload_owed = bool(self._note.load().get("network"))
        # SETs run on the session thread, the retry on its own.
        self._lock = threading.Lock()

    def enabled(self) -> bool:
        if self._enabled is None:
            self._enabled = bool(self._current())
        return self._enabled

    def ipv6_list(self) -> list[str]:
        """``deviceInfo.ipv6List``: ``[]`` while IPv6 is off for this AP."""
        if not self.enabled():
            return []
        return read_ipv6_addresses(self._device, self._if_inet6)

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        setting = update.lan_ipv6
        if setting is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_ipv6_settings:
            log.info("IPv6 setting received; OMADA_CAP_IPV6 is off, not applied")
            return ReconciliationResult(applied=True, changed=False)
        if error := validate_ipv6_setting(setting):
            return ReconciliationResult(applied=False, changed=False, error=error)
        with self._lock:
            return self._apply(setting)

    def _apply(self, setting: LanIpv6Setting) -> ReconciliationResult:
        current = self._current()
        wanted = wanted_options(setting, self._device)
        if current == wanted:
            self._enabled = bool(wanted)
            if self._reload_owed and (error := self._reload()):
                return ReconciliationResult(applied=False, changed=False, error=error)
            return ReconciliationResult(applied=True, changed=False)
        self._note.save({"network": True})  # in case the agent stops before the reload
        result = run_uci_batch(self._runner, build_batch(wanted, bool(current)))
        if result.returncode != 0:
            self._reload_owed = self._reload_owed or "network" in maybe_committed_configs(result)
            self._note.save({"network": self._reload_owed})
            self._runner.run(["uci", "revert", "network"])
            return ReconciliationResult(
                applied=False, changed=False, error=f"IPv6 setting not saved: {result.stderr.strip()}"
            )
        self._enabled = bool(wanted)
        if error := self._reload():
            return ReconciliationResult(applied=False, changed=True, error=error, command_count=2)
        log.info("IPv6 %s", f"on ({setting.mode})" if wanted else "off")
        return ReconciliationResult(applied=True, changed=True, command_count=2)

    def tick(self) -> None:
        """Run a reload that failed again; called about once a minute."""
        with self._lock:
            if self._reload_owed:
                self._reload()

    def _reload(self) -> str:
        result = self._runner.run(["ubus", "call", "network", "reload"])
        self._reload_owed = result.returncode != 0
        self._note.save({"network": self._reload_owed})
        if not self._reload_owed:
            return ""
        error = f"IPv6: network reload failed: {(result.stderr or result.stdout).strip()}"
        log.warning("%s", error)
        return error

    def _current(self) -> dict[str, str | tuple[str, ...]]:
        result = self._runner.run(["uci", "-q", "show", SECTION])
        if result.returncode != 0:
            return {}
        options = parse_uci_show(result.stdout)
        return options


def _is_ipv6(value: str) -> bool:
    return is_plain_ip(value, 6)
