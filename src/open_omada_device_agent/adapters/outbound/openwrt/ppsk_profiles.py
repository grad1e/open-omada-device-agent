"""PPSK v3 profiles: the saved ``ppskV3`` keys, expiry and rate limits.

With PPSK v3 an SSID names only its profile (``psksProfileId``). The agent
saves every profile it is sent and fills the SSID's keys from it before
the wireless adapter writes them (see contexts/wireless/ppsk.py for the
format). The profiles are saved to a file (mode 0600, it holds the keys,
as /etc/config/wireless does), because an SSID edit sends the SSID
without its profile, and an agent restart is not always followed by a
full sync.

Expiry: only the keys active now are written. The wireless adapter's
once-a-minute tick writes them again when that set changes. When no key
of a profile is active, the SSID keeps one random key that nobody knows,
so it stays on the air and no client can join (an empty key list would
stop hostapd from starting the SSID).

Rate limits: the profile's limit applies to each client of its SSID, by
MAC, in the netdev table ``openomada_ppsk_rates`` on the SSID interfaces.
A per-client meter (an nft dynamic set) gives each client its own limit,
so no list of clients is needed. Upload is counted on ingress, download on
egress; broadcast and multicast frames are not limited.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....contexts.wireless.domain import PpskKey
from ....contexts.wireless.ppsk import PpskExpiry, PpskProfile, PpskProfileChange, PpskProfileKey
from ....shared.domain import SecretValue
from .acl import CHECK_SECONDS, RECHECK_SECONDS
from .command_runner import CommandRunner, SubprocessRunner
from .nftables import FailedLoad, replace_table_script

log = logging.getLogger("open_omada.openwrt.ppsk")

SECURITY_PPSK_WITHOUT_RADIUS = 4
RATE_TABLE = "openomada_ppsk_rates"
# A client's meter is forgotten after this long without traffic.
METER_TIMEOUT = "5m"
NO_KEY_ACTIVE = "none"

# Profile id -> (down, up) Kbps
ProfileLimits = dict[int, tuple[int, int]]
_UCI_PROFILE = re.compile(r"^wireless\.([A-Za-z0-9_]+)\.openomada_ppsk_profile='?(\d+)'?$")
_IFNAME = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")


def active_label(profile: PpskProfile, now: datetime) -> str:
    """Which keys of the profile are active now, as ``"0,2"`` or ``"none"``."""
    numbers = [str(number) for number, key in enumerate(profile.keys) if key.expiry.active(now)]
    return ",".join(numbers) or NO_KEY_ACTIVE


class PpskProfileStore:
    def __init__(
        self,
        state_file: str | Path | None = None,
        *,
        clock: Callable[[], datetime] = datetime.now,
        rates: PpskRateLimits | None = None,
    ) -> None:
        self._state_file = Path(state_file).expanduser() if state_file else None
        self._clock = clock
        self._rates = rates
        self._profiles: dict[int, PpskProfile] = {}
        self._closed_key = ""
        self._staged = False  # taken from a SET that is not checked yet
        # While this file exists, the profiles in the state file may not be the
        # keys in the wireless config: a write was cut off, or not saved. Then
        # the agent asks the controller for a full sync, which sends them all.
        self._resync_file = self._sibling(".resync")
        self._began = False  # this run made the resync file for the current SET
        self._load()
        if not self._closed_key:
            self._closed_key = secrets.token_urlsafe(48)[:63]
        self._update_rates()

    @property
    def profiles(self) -> dict[int, PpskProfile]:
        return dict(self._profiles)

    @property
    def timed(self) -> bool:
        return any(profile.timed for profile in self._profiles.values())

    def get(self, profile_id: int) -> PpskProfile | None:
        return self._profiles.get(profile_id)

    def apply(self, change: PpskProfileChange | None, *, publish: bool = True) -> bool:
        """Take a ``ppskV3`` change; True when a profile changed.

        With ``publish`` off it is neither saved nor given to the rate limits
        yet: the SET is not checked. ``publish()`` or ``restore()`` follows.
        """
        if change is None:
            return False
        profiles = self._merged(change)
        if profiles == self._profiles:
            return False
        self._profiles = profiles
        self._staged = True
        if publish:
            self.publish()
        return True

    def _merged(self, change: PpskProfileChange) -> dict[int, PpskProfile]:
        profiles = {} if change.complete else dict(self._profiles)
        for profile in change.profiles:
            if profile.deleted:
                profiles.pop(profile.profile_id, None)
            else:
                # The operation is not saved, so a profile read back from the
                # file compares equal to the same profile sent again.
                profiles[profile.profile_id] = replace(profile, operation=None)
        return profiles

    @property
    def needs_full_sync(self) -> bool:
        return self._resync_file is not None and self._resync_file.exists()

    def begin(self) -> None:
        """Before the wireless commit of new profiles: note that they are not saved yet."""
        self._began = False
        if self._staged and self._resync_file is not None and not self._resync_file.exists():
            try:
                self._resync_file.touch(mode=0o600)
                self._began = True
            except OSError as exc:
                log.warning("Could not write %s: %s", self._resync_file, exc)

    def publish(self, *, full: bool = False) -> None:
        """Save the profiles and use their rate limits.

        ``full`` is a full sync: it holds every profile, so what is saved now
        matches the wireless config again.
        """
        staged, self._staged = self._staged, False
        if staged:
            self._update_rates()
        if not (staged or full):
            return
        if not self._save(self._state_file):
            self._mark_resync()  # a restart would use the old file
            return
        log.info("PPSK v3: %d profile(s) saved", len(self._profiles))
        if full or self._began:
            self._clear_resync()

    def restore(self, profiles: dict[int, PpskProfile], *, unknown: bool = False) -> None:
        """Put back the profiles from before a refused SET, which was not published.

        ``unknown``: its wireless commit may have happened.
        """
        self._profiles = dict(profiles)
        self._staged = False
        if unknown:
            self._mark_resync()
        elif self._began:
            self._clear_resync()

    def _mark_resync(self) -> None:
        self._began = False  # only a full sync clears it now
        if self._resync_file is not None:
            try:
                self._resync_file.touch(mode=0o600)
            except OSError as exc:
                log.warning("Could not write %s: %s", self._resync_file, exc)

    def _clear_resync(self) -> None:
        self._began = False
        if self._resync_file is not None:
            try:
                self._resync_file.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not remove %s: %s", self._resync_file, exc)

    def _sibling(self, suffix: str) -> Path | None:
        return self._state_file.with_name(self._state_file.name + suffix) if self._state_file else None

    def resolve(
        self, update: ApplyDeviceConfigurationCommand, *, publish: bool = True
    ) -> ApplyDeviceConfigurationCommand:
        """The update with each PPSK v3 SSID's active keys filled in."""
        self.apply(update.ppsk_profiles, publish=publish)
        now = self._clock()
        wlans = tuple(self._resolve_wlan(wlan, now) for wlan in update.wlans)
        if wlans == update.wlans:
            return update
        return replace(update, wlans=wlans)

    def with_all_keys(self, update: ApplyDeviceConfigurationCommand) -> ApplyDeviceConfigurationCommand:
        """The update with every key of each PPSK v3 profile, active or not.

        For the checks: a key that becomes active later is written by the
        once-a-minute expiry check, which runs no checks of its own.
        """
        wlans = []
        for wlan in update.wlans:
            profile_id = wlan.security.ppsk_profile_id
            profile = self._profiles.get(profile_id) if profile_id is not None else None
            if profile is not None and wlan.security.ppsk_active_keys is not None:
                keys = tuple(PpskKey(key=key.key, mac=key.mac, vlan=key.vlan) for key in profile.keys)
                wlan = replace(wlan, security=replace(wlan.security, ppsk_keys=keys))
            wlans.append(wlan)
        return replace(update, wlans=tuple(wlans))

    def keys(self, profile: PpskProfile | None, now: datetime) -> tuple[PpskKey, ...]:
        """The keys to write for the profile now (a random one when none is active)."""
        active = profile.active_keys(now) if profile is not None else ()
        if not active:
            return (PpskKey(key=SecretValue(self._closed_key)),)
        return tuple(PpskKey(key=key.key, mac=key.mac, vlan=key.vlan) for key in active)

    def _resolve_wlan(self, wlan: Any, now: datetime) -> Any:
        security = wlan.security
        if (
            security.security_mode != SECURITY_PPSK_WITHOUT_RADIUS
            or security.ppsk_profile_id is None
            or security.ppsk_keys
        ):
            return wlan
        profile = self._profiles.get(security.ppsk_profile_id)
        if profile is None:
            log.warning("PPSK v3: SSID %s uses profile %s, which the controller has not sent",
                        wlan.ssid_id, security.ppsk_profile_id)
            return wlan
        label = active_label(profile, now)
        if label == NO_KEY_ACTIVE:
            log.info("PPSK v3: no key of profile %s is active now; SSID %s accepts no client",
                     profile.profile_id, wlan.ssid_id)
        security = replace(security, ppsk_keys=self.keys(profile, now), ppsk_active_keys=label)
        return replace(wlan, security=security)

    def limits(self) -> ProfileLimits:
        """Limits by profile. They apply to the SSID sections the agent
        wrote with that profile, not to the profile's ``ssidId``, so an SSID
        that leaves PPSK loses the limit at once."""
        found: ProfileLimits = {}
        for profile in self._profiles.values():
            down, up = profile.limits()
            if down or up:
                found[profile.profile_id] = (down, up)
        return found

    def _update_rates(self) -> None:
        if self._rates is not None:
            self._rates.set_limits(self.limits())

    def _load(self) -> None:
        self._profiles = self._read(self._state_file) or {}
        # The journal of agent versions before this one: its change may be cut off.
        staged = self._sibling(".staged")
        if staged is not None and staged.exists():
            self._mark_resync()
            staged.unlink(missing_ok=True)

    def _read(self, path: Path | None) -> dict[int, PpskProfile] | None:
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
            profiles = [_profile_from_dict(item) for item in data.get("profiles") or []]
            self._closed_key = self._closed_key or str(data.get("closedKey") or "")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("Ignoring unreadable PPSK profiles %s: %s", path, exc)
            return None
        return {profile.profile_id: profile for profile in profiles}

    def _save(self, path: Path | None) -> bool:
        if path is None:
            return True
        data = {
            "closedKey": self._closed_key,
            "profiles": [_profile_to_dict(profile) for _, profile in sorted(self._profiles.items())],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(json.dumps(data, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("Could not save PPSK profiles to %s: %s", path, exc)
            return False
        return True


def _profile_to_dict(profile: PpskProfile) -> dict[str, Any]:
    return {
        "id": profile.profile_id,
        "ssidId": profile.ssid_id,
        "psks": [
            {
                "psk": key.key.reveal(),
                "mac": key.mac,
                "vlan": key.vlan,
                "downLimit": key.down_kbps,
                "upLimit": key.up_kbps,
                "expiration": key.expiry.to_dict(),
            }
            for key in profile.keys
        ],
    }


def _profile_from_dict(data: Mapping[str, Any]) -> PpskProfile:
    return PpskProfile(
        profile_id=int(data["id"]),
        ssid_id=int(data["ssidId"]) if data.get("ssidId") is not None else None,
        keys=tuple(
            PpskProfileKey(
                key=SecretValue(str(item["psk"])),
                mac=item.get("mac") or None,
                vlan=int(item["vlan"]) if item.get("vlan") else None,
                down_kbps=int(item.get("downLimit") or 0),
                up_kbps=int(item.get("upLimit") or 0),
                expiry=PpskExpiry.from_dict(item.get("expiration")),
            )
            for item in data.get("psks") or []
        ),
    )


def kbps_to_bytes_per_second(kbps: int) -> int:
    # Same conversion as the per-client limits (client_rates.py, Validated).
    return max(1, int(kbps) * 1000 // 8)


def build_rate_table(limits: ProfileLimits, interfaces: Mapping[int, tuple[str, ...]]) -> str | None:
    """The netdev table for the limits, or None when nothing is limited here.

    ``interfaces`` maps a profile to the interfaces of the SSIDs that use it,
    including the per-VLAN interfaces hostapd adds for keys with a VLAN.
    """
    lines: list[str] = []
    for profile_id, (down, up) in sorted(limits.items()):
        names = sorted(set(interfaces.get(profile_id, ())))
        if not names:
            continue
        devices = ", ".join(f'"{name}"' for name in names)
        for direction, kbps, hook, field in (
            ("up", up, "ingress", "saddr"),
            ("down", down, "egress", "daddr"),
        ):
            if kbps <= 0:
                continue
            name = f"{direction}_{profile_id}"
            lines.extend(
                (
                    f"  set {name} {{ type ether_addr; flags dynamic; timeout {METER_TIMEOUT}; }}",
                    f"  chain {name} {{",
                    f"    type filter hook {hook} devices = {{ {devices} }} priority -149; policy accept;",
                    f"    ether {field} & 01:00:00:00:00:00 == 00:00:00:00:00:00"
                    f" update @{name} {{ ether {field} limit rate over"
                    f" {kbps_to_bytes_per_second(kbps)} bytes/second }} drop",
                    "  }",
                )
            )
    if not lines:
        return None
    return "\n".join([f"table netdev {RATE_TABLE} {{", *lines, "}"]) + "\n"


def profile_interfaces(
    status_json: str, uci_show: str, devices: Iterable[str]
) -> dict[int, tuple[str, ...]]:
    """Profile id -> interfaces of the SSID sections that use it.

    A key with a VLAN puts its clients on a per-VLAN interface that hostapd
    adds, named ``<ifname>.<vlan>`` (Observed: ``phy1-ap1.20``). Those that
    exist now (``devices``) are added too.
    """
    profiles: dict[str, int] = {}
    for line in uci_show.splitlines():
        match = _UCI_PROFILE.match(line.strip())
        if match:
            profiles[match.group(1)] = int(match.group(2))
    present = tuple(devices)
    found: dict[int, set[str]] = {}
    for section, names in section_ifnames(status_json).items():
        profile_id = profiles.get(section)
        if profile_id is None:
            continue
        for name in names:
            if not _IFNAME.match(name):
                continue
            found.setdefault(profile_id, set()).add(name)
            found[profile_id].update(
                other for other in present
                if other.startswith(name + ".") and other[len(name) + 1:].isdigit() and _IFNAME.match(other)
            )
    return {profile_id: tuple(sorted(names)) for profile_id, names in found.items()}


def net_devices(sys_net: Path = Path("/sys/class/net")) -> tuple[tuple[str, str], ...]:
    """(name, ifindex) of every network interface that exists now."""
    found = []
    try:
        entries = sorted(sys_net.iterdir())
    except OSError:
        return ()
    for entry in entries:
        try:
            found.append((entry.name, (entry / "ifindex").read_text().strip()))
        except OSError:
            continue
    return tuple(found)


class PpskRateLimits:
    """Keeps the PPSK rate table loaded across Wi-Fi reloads (like the ACL table)."""

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._clock = clock
        self._limits: ProfileLimits = {}
        self._enabled = False
        self._devices: tuple[tuple[str, str], ...] | None = None
        self._checked_at = 0.0
        self._loaded: str | None = None
        # The interfaces when the table was loaded. The kernel drops a
        # netdev chain's hook when its interface goes away and does not add
        # it back when a Wi-Fi reload makes it again (Observed: Jio, Linux
        # 6.12), so a new interface list means loading the same table again.
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        self._failed = FailedLoad(clock)
        self._lock = threading.Lock()

    def set_limits(self, limits: ProfileLimits) -> None:
        with self._lock:
            if limits != self._limits:
                self._limits = dict(limits)
                # Check on the next sync.
                self._devices = None

    def start(self, enabled: bool, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        self._enabled = enabled

        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="ppsk-rates", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Rebuild the table when the limits, the SSID sections or the
        interfaces change. Never raises."""
        try:
            with self._lock:
                devices = net_devices(self._sys_net)
                due = self._clock() - self._checked_at >= RECHECK_SECONDS
                if devices == self._devices and not due:
                    return False
                return self._sync_locked(devices)
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("PPSK rate sync failed")
            return False

    def _sync_locked(self, devices: tuple[tuple[str, str], ...]) -> bool:
        self._checked_at = self._clock()
        table = None
        if self._enabled and self._limits:
            names = [name for name, _ in devices]
            interfaces = self._interfaces(names)
            if interfaces is None:
                self._devices = None
                return False
            if any(name not in names for found in interfaces.values() for name in found):
                self._devices = None
                return False
            table = build_rate_table(self._limits, interfaces)
        self._devices = devices
        if table == self._loaded and (table is None or devices == self._loaded_devices):
            return False
        if self._failed.holds_back(table, devices):
            return False
        if table is None:
            script = f"table netdev {RATE_TABLE} {{}}\ndelete table netdev {RATE_TABLE}\n"
        else:
            script = replace_table_script("netdev", RATE_TABLE, table)
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            error = (result.stderr or result.stdout or "nft failed").strip()
            log.warning("PPSK rate table not loaded: %s", error)
            self._failed.record(error, table, devices)
            return False
        self._failed.clear()
        self._loaded = table
        self._loaded_devices = devices
        if table is None:
            log.info("PPSK rate table removed")
        else:
            log.info("PPSK rate table loaded for %d profile(s)", len(self._limits))
        return True

    def _interfaces(self, devices: list[str]) -> dict[int, tuple[str, ...]] | None:
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        if status.returncode != 0 or uci.returncode != 0:
            log.warning("PPSK rates: could not read the Wi-Fi interfaces")
            return None
        return profile_interfaces(status.stdout, uci.stdout, devices)


def section_ifnames(status_json: str) -> dict[str, tuple[str, ...]]:
    """UCI section -> interface names, from ``ubus call network.wireless status``."""
    try:
        status = json.loads(status_json)
    except ValueError:
        return {}
    found: dict[str, list[str]] = {}
    if not isinstance(status, Mapping):
        return {}
    for radio in status.values():
        if not isinstance(radio, Mapping):
            continue
        for interface in radio.get("interfaces") or []:
            if isinstance(interface, Mapping) and interface.get("section") and interface.get("ifname"):
                found.setdefault(str(interface["section"]), []).append(str(interface["ifname"]))
    return {section: tuple(names) for section, names in found.items()}


def disconnect_clients(runner: CommandRunner, ifnames: Iterable[str]) -> int | None:
    """Disconnect every client of these interfaces; clients with a valid key join again.

    None when one client, or the list of an interface, failed.
    """
    count = 0
    failed = False
    for ifname in ifnames:
        result = runner.run(["ubus", "call", f"hostapd.{ifname}", "get_clients"])
        try:
            clients = json.loads(result.stdout).get("clients") or {} if result.returncode == 0 else None
        except (ValueError, AttributeError):
            clients = None
        if clients is None:
            failed = True
            continue
        for mac in clients:
            payload = json.dumps({"addr": mac, "reason": 2, "deauth": True, "ban_time": 0})
            if runner.run(["ubus", "call", f"hostapd.{ifname}", "del_client", payload]).returncode == 0:
                count += 1
            else:
                failed = True
    return None if failed else count
