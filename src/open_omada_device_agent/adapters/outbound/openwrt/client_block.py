"""Wi-Fi client block list kept on every hostapd interface.

Block from the controller must stop a client from joining any SSID on any
band, like a real EAP. OpenWrt's hostapd has a ban list per interface
(``del_client`` with ``ban_time``): a banned MAC gets "unable to handle new
station" for probe, authentication and association. The list is kept in
memory only, so it is lost when hostapd restarts (``wifi reload``) and every
ban ends after ``ban_time``. This module keeps the agent's own list in a
state file and puts it back on every interface from background threads:
one bans the list on each hostapd interface as soon as it starts (from
``ubus listen ubus.object.add``), and a 30 second check catches anything the
first one missed.

Limits (from OpenWrt 25.12 hostapd ``src/ap/ubus.c``):
- ``ban_time`` is in milliseconds, but hostapd multiplies it by 1000 into an
  ``int``, so values above about 2,147,000 overflow. We use 2,000,000 (about
  33 minutes) and re-apply every 10 minutes.
- ``del_client`` always sends a deauthentication to the MAC, then sets the
  ban. ``ban_time`` 0 removes a ban.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from .uci import CommandRunner, SubprocessRunner

log = logging.getLogger("open_omada.openwrt.client_block")

BAN_TIME_MS = 2_000_000
REFRESH_SECONDS = 600.0
SYNC_INTERVAL_SECONDS = 30.0
WATCH_RETRY_SECONDS = 10.0
# ubus listen ignores SIGPIPE, so a listener left behind by an agent that
# died keeps running. A time limit ends it; the watch then starts a new one.
LISTEN_SECONDS = 300
# ubus waits 30 s by default for an interface that is going down, and the
# caller holds the list lock meanwhile, which would delay the ban on a new
# interface (Observed: lab, during wifi down/up).
UBUS_CALL_TIMEOUT = "5"
# The same deauthentication reason Reconnect uses.
_DEAUTH_REASON = 5


class HostapdClientBlocklist:
    """The blocked MACs, saved to a file and applied to all hostapd interfaces."""

    def __init__(
        self,
        state_file: Path | str,
        runner: CommandRunner | None = None,
        *,
        clock=time.monotonic,
        refresh_seconds: float = REFRESH_SECONDS,
    ) -> None:
        self._state_file = Path(state_file)
        self._runner = runner or SubprocessRunner()
        self._clock = clock
        self._refresh_seconds = refresh_seconds
        self._lock = threading.Lock()
        self._blocked: set[str] = self._load()
        # None forces a full re-apply on the first sync: after a restart we
        # cannot know how long the bans hostapd still holds have left.
        self._last_refresh: float | None = None

    @property
    def blocked(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._blocked)

    def block(self, mac: str) -> tuple[bool, str]:
        """Add ``mac`` and ban it everywhere. Returns (changed, error)."""
        with self._lock:
            added = mac not in self._blocked
            if added:
                error = self._save(self._blocked | {mac})
                if error:
                    return False, error
                self._blocked.add(mac)
            # A failed interface is retried by the next sync.
            banned = [self._ban(iface, mac, BAN_TIME_MS) for iface in self._interfaces()]
            return added or any(banned), ""

    def unblock(self, mac: str) -> tuple[bool, str]:
        """Remove ``mac`` and lift its ban. Returns (changed, error)."""
        with self._lock:
            removed = mac in self._blocked
            if removed:
                error = self._save(self._blocked - {mac})
                if error:
                    return False, error
                self._blocked.discard(mac)
            lifted = False
            for iface in self._interfaces():
                # del_client also deauthenticates; only call it where the
                # MAC is banned, so a connected client is left alone. If
                # list_bans fails, lift it anyway: sync never lifts bans.
                bans = self._bans(iface)
                if bans is None or mac in bans:
                    lifted = self._ban(iface, mac, 0) or lifted
            return removed or lifted, ""

    def sync(self) -> None:
        """Put the list back on every interface. Never raises."""
        try:
            with self._lock:
                self._sync_locked()
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("client block list sync failed")

    def on_ubus_event(self, line: str) -> None:
        """Ban the list on a hostapd interface that just started. Never raises.

        ``wifi down``/``wifi up`` and a reload after an SSID change from the
        controller remove and re-add the hostapd ubus object, and the new
        one has no bans (Validated: lab). Other reloads may change a running
        interface instead (Unknown), which the 30 second check covers.
        ``ubus listen ubus.object.add`` prints one line per new object with
        its ``path``.
        """
        try:
            match = _OBJECT_PATH.search(line)
            if match is None:
                return
            iface = match.group(1)
            if not _valid_object_suffix(iface):
                return
            with self._lock:
                if not self._blocked:
                    return
                banned = sum(self._ban(iface, mac, BAN_TIME_MS) for mac in sorted(self._blocked))
            if banned:
                log.info("applied client block on new hostapd.%s (%d MAC)", iface, banned)
        except Exception:  # noqa: BLE001 - a background watch must not stop
            log.exception("client block on new hostapd interface failed")

    def watch(
        self,
        lines: Callable[[], Iterable[str]] | None = None,
        *,
        retry_seconds: float = WATCH_RETRY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        rounds: int | None = None,
    ) -> None:
        """Feed ``ubus listen`` lines to on_ubus_event; restart it if it ends.

        ``rounds`` limits the restarts (for tests); None runs forever.
        """
        source = lines or _ubus_object_add_lines
        warned = False
        done = 0
        while rounds is None or done < rounds:
            done += 1
            started = self._clock()
            error = ""
            try:
                for line in source():
                    self.on_ubus_event(line)
            except Exception as exc:  # noqa: BLE001 - keep watching
                error = str(exc)
            if not error and self._clock() - started >= retry_seconds:
                # A normal end: ubus listen runs with a time limit.
                warned = False
                continue
            if not warned:
                log.warning(
                    "hostapd start watch stopped (%s); retrying every %.0f s",
                    error or "ubus listen exited",
                    retry_seconds,
                )
                warned = True
            sleep(retry_seconds)

    def start(self, interval: float = SYNC_INTERVAL_SECONDS) -> tuple[threading.Thread, ...]:
        def run() -> None:
            while True:
                self.sync()
                time.sleep(interval)

        threads = (
            threading.Thread(target=run, name="client-block", daemon=True),
            threading.Thread(target=self.watch, name="client-block-watch", daemon=True),
        )
        for thread in threads:
            thread.start()
        return threads

    def _sync_locked(self) -> None:
        if not self._blocked:
            return
        now = self._clock()
        full = self._last_refresh is None or now - self._last_refresh >= self._refresh_seconds
        for iface in self._interfaces():
            missing = self._blocked if full else self._blocked - (self._bans(iface) or set())
            for mac in sorted(missing):
                self._ban(iface, mac, BAN_TIME_MS)
            if missing and not full:
                log.info("re-applied client block on %s (%d MAC)", iface, len(missing))
        if full:
            self._last_refresh = now

    def _interfaces(self) -> tuple[str, ...]:
        listed = self._runner.run(["ubus", "list", "hostapd.*"])
        if listed.returncode != 0:
            # "Not found" means no hostapd is running yet.
            if "Not found" not in (listed.stderr or listed.stdout or ""):
                log.warning(
                    "ubus list hostapd.* failed: %s",
                    (listed.stderr or listed.stdout or "").strip(),
                )
            return ()
        names = []
        for line in listed.stdout.splitlines():
            name = line.strip()
            if name.startswith("hostapd.") and _valid_object_suffix(name[8:]):
                names.append(name[8:])
        return tuple(names)

    def _bans(self, iface: str) -> set[str] | None:
        """The banned MACs on ``iface``, or None if they cannot be read."""
        result = self._runner.run(
            ["ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}", "list_bans"]
        )
        if result.returncode != 0:
            return None
        try:
            clients = json.loads(result.stdout or "{}").get("clients") or []
        except (ValueError, AttributeError):
            return None
        return {str(item).lower() for item in clients if isinstance(item, str)}

    def _ban(self, iface: str, mac: str, ban_time_ms: int) -> bool:
        payload = json.dumps(
            {"addr": mac, "reason": _DEAUTH_REASON, "deauth": True, "ban_time": ban_time_ms},
            separators=(",", ":"),
        )
        result = self._runner.run(
            ["ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}", "del_client", payload]
        )
        if result.returncode != 0:
            # The next sync tries again; an interface may be going down.
            log.warning(
                "client block %s on %s failed: %s",
                "set" if ban_time_ms else "lift",
                iface,
                (result.stderr or result.stdout or "").strip(),
            )
            return False
        return True

    def _load(self) -> set[str]:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return set()
        except OSError as exc:
            log.warning("cannot read client block file %s: %s", self._state_file, exc)
            return set()
        except ValueError as exc:
            # Keep the broken file, so the next Block does not overwrite it.
            aside = self._state_file.with_name(self._state_file.name + ".bad")
            log.warning(
                "unreadable client block file %s (%s); moved to %s", self._state_file, exc, aside
            )
            try:
                os.replace(self._state_file, aside)
            except OSError:
                pass
            return set()
        raw = data.get("blocked") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return set()
        macs = {str(mac).lower() for mac in raw}
        # A broadcast ban would make hostapd refuse every client.
        return {mac for mac in macs if _MAC.fullmatch(mac) and is_unicast_mac(mac)}

    def _save(self, blocked: set[str]) -> str:
        text = json.dumps({"version": 1, "blocked": sorted(blocked)}, indent=2) + "\n"
        tmp = self._state_file.with_name(self._state_file.name + ".tmp")
        try:
            if self._state_file.parent != Path():
                self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            return f"could not save client block list {self._state_file}: {exc}"
        return ""


_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
_OBJECT_PATH = re.compile(r'"path"\s*:\s*"hostapd\.([^"]+)"')


def _ubus_object_add_lines() -> Iterator[str]:
    """Lines from ``ubus listen ubus.object.add`` until it exits (after LISTEN_SECONDS)."""
    process = subprocess.Popen(
        ["ubus", "-t", str(LISTEN_SECONDS), "listen", "ubus.object.add"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert process.stdout is not None
        yield from process.stdout
    finally:
        process.kill()
        process.wait()


def is_unicast_mac(mac: str) -> bool:
    """False for broadcast and multicast MACs (low bit of the first byte set).

    A ban on ff:ff:ff:ff:ff:ff makes hostapd refuse every client.
    """
    return int(mac[:2], 16) & 1 == 0


def _valid_object_suffix(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value))
