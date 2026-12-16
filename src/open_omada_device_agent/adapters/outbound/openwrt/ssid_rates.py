"""SSID rate limits in the netdev table ``openomada_ssid_rates``.

The Client Rate Limit (``limitType`` 0) gives each client of the SSID its
own limit, with a per-client meter, as the PPSK v3 limits do
(ppsk_profiles.py). The SSID Rate Limit (``limitType`` 1) is one limit for
all clients of the SSID on that band of this AP. Upload is counted on
ingress, download on egress. Broadcast and multicast frames are not
limited.

The SSID's interfaces come from its UCI section (``openomada_ssid_id`` and
the band in the section name) and ``ubus call network.wireless status``.
Per-VLAN interfaces hostapd adds (``phy1-ap0.20``) count too.

The limits are saved to a file: an SSID edit sends only that SSID, and an
agent restart is not always followed by a full sync.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.ssid_rate_limit import PER_CLIENT, SsidLimits, merge_ssid_limits
from .acl import CHECK_SECONDS, RECHECK_SECONDS
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .nftables import FailedLoad, replace_table_script
from .ppsk_profiles import METER_TIMEOUT, kbps_to_bytes_per_second, net_devices, section_ifnames

log = logging.getLogger("open_omada.openwrt.ssid_rates")

RATE_TABLE = "openomada_ssid_rates"
_UCI_SSID_ID = re.compile(r"^wireless\.(openomada_([a-z0-9]+)_[A-Za-z0-9_]+)\.openomada_ssid_id='?(-?\d+)'?$")
_IFNAME = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
_UNICAST = "& 01:00:00:00:00:00 == 00:00:00:00:00:00"


def ssid_interfaces(status_json: str, uci_show: str, devices: Iterable[str]) -> dict[tuple[str, int], tuple[str, ...]]:
    """(band, SSID id) -> interfaces of the agent's SSID sections."""
    sections: dict[str, tuple[str, int]] = {}
    for line in uci_show.splitlines():
        match = _UCI_SSID_ID.match(line.strip())
        if match:
            sections[match.group(1)] = (match.group(2), int(match.group(3)))
    present = tuple(devices)
    found: dict[tuple[str, int], set[str]] = {}
    for section, names in section_ifnames(status_json).items():
        key = sections.get(section)
        if key is None:
            continue
        for name in names:
            if not _IFNAME.match(name):
                continue
            found.setdefault(key, set()).add(name)
            found[key].update(
                other for other in present
                if other.startswith(name + ".") and other[len(name) + 1:].isdigit() and _IFNAME.match(other)
            )
    return {key: tuple(sorted(names)) for key, names in found.items()}


def build_ssid_rate_table(
    limits: Mapping[tuple[str, int, int], tuple[int, int]],
    interfaces: Mapping[tuple[str, int], tuple[str, ...]],
) -> str | None:
    """The netdev table for the limits, or None when nothing is limited here."""
    lines: list[str] = []
    for (band, ssid_id, limit_type), (down, up) in sorted(limits.items()):
        names = interfaces.get((band, ssid_id), ())
        if not names:
            continue
        devices = ", ".join(f'"{name}"' for name in names)
        kind = "client" if limit_type == PER_CLIENT else "ssid"
        tag = f"{band}_{ssid_id}".replace("-", "n")
        for direction, kbps, hook, field in (
            ("up", up, "ingress", "saddr"),
            ("down", down, "egress", "daddr"),
        ):
            if kbps <= 0:
                continue
            name = f"{kind}_{direction}_{tag}"
            rate = kbps_to_bytes_per_second(kbps)
            if limit_type == PER_CLIENT:
                lines.append(f"  set {name} {{ type ether_addr; flags dynamic; timeout {METER_TIMEOUT}; }}")
                rule = (
                    f"    ether {field} {_UNICAST}"
                    f" update @{name} {{ ether {field} limit rate over {rate} bytes/second }} drop"
                )
            else:
                rule = f"    ether {field} {_UNICAST} limit rate over {rate} bytes/second drop"
            lines.extend(
                (
                    f"  chain {name} {{",
                    f"    type filter hook {hook} devices = {{ {devices} }} priority -148; policy accept;",
                    rule,
                    "  }",
                )
            )
    if not lines:
        return None
    return "\n".join([f"table netdev {RATE_TABLE} {{", *lines, "}"]) + "\n"


class OpenWrtSsidRateLimits:
    """Saves the SSID rate limits and keeps their table loaded across Wi-Fi reloads."""

    def __init__(
        self,
        state_file: Path | str,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state_file = Path(state_file)
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._clock = clock
        self._limits: SsidLimits = self._read()
        self._enabled = False
        self._devices: tuple[tuple[str, str], ...] | None = None
        self._checked_at = 0.0
        self._loaded: str | None = None
        # The kernel drops a netdev chain's hook when its interface goes away
        # (see PpskRateLimits), so a new interface list loads the table again.
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        self._failed = FailedLoad(clock)
        self._lock = threading.Lock()

    @property
    def limits(self) -> SsidLimits:
        return dict(self._limits)

    def reconcile(
        self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities
    ) -> ReconciliationResult:
        change = update.ssid_rate_limits
        if change is None:
            return ReconciliationResult(applied=True, changed=False)
        merged = merge_ssid_limits(self._limits, change)
        if merged and not capabilities.supports_ssid_rate_limits:
            return ReconciliationResult(applied=False, changed=False, error="SSID rate limits are not supported")
        with self._lock:
            self._enabled = capabilities.supports_ssid_rate_limits
            if merged != self._limits:
                self._limits = merged
                self._write()
            # Read the interfaces again now: the same SET may have rebuilt the SSIDs.
            self._devices = None
            self._failed.retry_now()
            ok, changed, error = self._sync_locked(net_devices(self._sys_net))
        if not ok:
            return ReconciliationResult(applied=False, changed=changed, error=error)
        return ReconciliationResult(applied=True, changed=changed)

    def start(self, enabled: bool, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        self._enabled = enabled

        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="ssid-rates", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Rebuild the table when the interfaces change. Never raises."""
        try:
            with self._lock:
                devices = net_devices(self._sys_net)
                due = self._clock() - self._checked_at >= RECHECK_SECONDS
                if devices == self._devices and not due:
                    return False
                ok, changed, _ = self._sync_locked(devices)
                return ok and changed
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("SSID rate sync failed")
            return False

    def _sync_locked(self, devices: tuple[tuple[str, str], ...]) -> tuple[bool, bool, str]:
        self._checked_at = self._clock()
        table = None
        if self._enabled and self._limits:
            names = [name for name, _ in devices]
            interfaces = self._interfaces(names)
            if interfaces is None:
                self._devices = None
                return False, False, "could not read the Wi-Fi interfaces"
            if any(name not in names for found in interfaces.values() for name in found):
                # An interface is not up yet: try again on the next round.
                self._devices = None
                return True, False, ""
            table = build_ssid_rate_table(self._limits, interfaces)
        self._devices = devices
        if table == self._loaded and (table is None or devices == self._loaded_devices):
            return True, False, ""
        if self._failed.holds_back(table, devices):
            return False, False, self._failed.error
        if table is None:
            script = f"table netdev {RATE_TABLE} {{}}\ndelete table netdev {RATE_TABLE}\n"
        else:
            script = replace_table_script("netdev", RATE_TABLE, table)
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            error = (result.stderr or result.stdout or "nft failed").strip()
            log.warning("SSID rate table not loaded: %s", error)
            self._failed.record(error, table, devices)
            return False, False, error
        self._failed.clear()
        self._loaded = table
        self._loaded_devices = devices
        if table is None:
            log.info("SSID rate table removed")
        else:
            log.info("SSID rate table loaded for %d limit(s)", len(self._limits))
        return True, True, ""

    def _interfaces(self, devices: list[str]) -> dict[tuple[str, int], tuple[str, ...]] | None:
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        if status.returncode != 0 or uci.returncode != 0:
            log.warning("SSID rates: could not read the Wi-Fi interfaces")
            return None
        return ssid_interfaces(status.stdout, uci.stdout, devices)

    def _read(self) -> SsidLimits:
        try:
            data = json.loads(self._state_file.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable SSID rate limits %s: %s", self._state_file, exc)
            return {}
        limits: SsidLimits = {}
        if not isinstance(data, list):
            return limits
        for item in data:
            try:
                band, ssid_id, limit_type, down, up = item
                key = (str(band), int(ssid_id), int(limit_type))
                value = (max(0, int(down)), max(0, int(up)))
            except (TypeError, ValueError):
                continue
            if value != (0, 0):
                limits[key] = value
        return limits

    def _write(self) -> None:
        try:
            tmp = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp.write_text(json.dumps([[*key, *value] for key, value in sorted(self._limits.items())]))
            tmp.replace(self._state_file)
        except OSError as exc:
            # Applied now; only a restart would forget it.
            log.warning("Could not save SSID rate limits to %s: %s", self._state_file, exc)
