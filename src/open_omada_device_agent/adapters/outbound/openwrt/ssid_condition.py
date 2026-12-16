"""Conditional SSID Broadcast Control (SSID item ``ssidCondCtrl``).

The controller's tooltip: the AP pauses the SSID after connectivity to the
uplink gateway or the internet fails, and resumes it once the link has been
stable for the Up Delay (Observed: lab UI, 6.3.0.112). The agent checks,
every 5 seconds:

- Both modes count as up while the controller session is up, with no ping.
- Otherwise, Uplink (0) pings the default IPv4 gateway, and Internet (1)
  pings 1.1.1.1 or 8.8.8.8, where either answer is enough.

An EAP225 kept the SSID on in both modes with the gateway or internet cut
while it reached its controller, and turned it off once the controller
stopped too. With Internet, it also kept the SSID on with the controller
stopped while it had the internet (Observed: lab, 2026-12-13). But it does
the same for SSIDs without this option, which it does not support (Observed:
lab, 2026-12-16). How an EAP with this option behaves is Unknown.

The SSID writer keeps the settings in the SSID's wifi-iface section. A
paused SSID gets ``disabled`` 1 and the ``openomada_cond_off`` marker, as the
WLAN schedule does, followed by ``wifi reload``. OpenWrt cannot stop one SSID
without a reload: after ``ip link set down`` and ``up`` the SSID stayed off
(Observed: lab Jio, OpenWrt 25.12). The check runs while the controller is
away too, which is when it matters.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import SSID_TRACK_INTERNET, SSID_TRACK_UPLINK, SsidCondition
from .command_runner import CommandRunner, SubprocessRunner
from .uci_syntax import _set

log = logging.getLogger("open_omada.ssid_condition")

COND_TRACK_OPTION = "openomada_cond_track"
COND_UP_OPTION = "openomada_cond_up"
COND_DOWN_OPTION = "openomada_cond_down"
COND_OFF_OPTION = "openomada_cond_off"
CHECK_SECONDS = 5.0
DELAY_RANGE = range(10, 301)
INTERNET_HOSTS = ("1.1.1.1", "8.8.8.8")
_GATEWAY = re.compile(r"^default via (\d{1,3}(?:\.\d{1,3}){3})\b", re.MULTILINE)


def ssid_condition_errors(condition: SsidCondition | None, capabilities: PlatformCapabilities) -> list[str]:
    if condition is None:
        return []
    if not capabilities.supports_ssid_condition:
        # The controller shows the option for every SSID and sends it also to
        # an EAP that does not support it. That EAP applies the rest and
        # answers error 0 (Observed: lab EAP225-Outdoor v3), so do the same.
        log.info("Conditional SSID Broadcast ignored: it is off on this AP (OMADA_CAP_SSID_CONDITION)")
        return []
    errors = []
    if condition.track not in (SSID_TRACK_UPLINK, SSID_TRACK_INTERNET):
        errors.append(f"unsupported ssidCondCtrl uplinkTrackType {condition.track}")
    if condition.up_delay not in DELAY_RANGE or condition.down_delay not in DELAY_RANGE:
        errors.append("ssidCondCtrl delays must be 10 to 300 seconds")
    return errors


def ssid_condition_lines(section: str, condition: SsidCondition | None) -> tuple[str, ...]:
    """Lines for a freshly rebuilt SSID section."""
    if condition is None:
        return ()
    return (
        _set("wireless", section, COND_TRACK_OPTION, str(condition.track)),
        _set("wireless", section, COND_UP_OPTION, str(condition.up_delay)),
        _set("wireless", section, COND_DOWN_OPTION, str(condition.down_delay)),
    )


def condition_from_options(options: Mapping[str, str]) -> SsidCondition | None:
    try:
        return SsidCondition(
            track=int(options[COND_TRACK_OPTION]),
            up_delay=int(options[COND_UP_OPTION]),
            down_delay=int(options[COND_DOWN_OPTION]),
        )
    except (KeyError, ValueError):
        return None


def condition_pause_lines(
    section: str, options: Mapping[str, str], paused: bool, other_markers: tuple[str, ...]
) -> tuple[str, ...]:
    """Pause or resume one SSID; another pause (the schedule) keeps it off."""
    marked = options.get(COND_OFF_OPTION) == "1"
    if paused and not marked:
        return (_set("wireless", section, "disabled", "1"), _set("wireless", section, COND_OFF_OPTION, "1"))
    if not paused and marked:
        lines = [f"delete wireless.{section}.{COND_OFF_OPTION}"]
        if not any(options.get(marker) == "1" for marker in other_markers):
            lines.append(f"delete wireless.{section}.disabled")
        return tuple(lines)
    return ()


@dataclass
class _LinkState:
    paused: bool
    changed_at: float | None = None

    def update(self, up: bool, now: float, condition: SsidCondition) -> bool:
        """Follow the link with the delays; True while the SSID is paused."""
        if up != self.paused:
            # The link agrees with the current state: restart the clock.
            self.changed_at = None
            return self.paused
        if self.changed_at is None:
            self.changed_at = now
        delay = condition.up_delay if self.paused else condition.down_delay
        if now - self.changed_at >= delay:
            self.paused = not self.paused
            self.changed_at = None
        return self.paused


class LinkProbe:
    """One check of the uplink gateway or the internet."""

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def up(self, track: int) -> bool:
        if track == SSID_TRACK_UPLINK:
            route = self._runner.run(["ip", "-4", "route", "show", "default"])
            match = _GATEWAY.search(route.stdout) if route.returncode == 0 else None
            return match is not None and self._ping(match.group(1))
        return any(self._ping(host) for host in INTERNET_HOSTS)

    def _ping(self, host: str) -> bool:
        return self._runner.run(["ping", "-c", "1", "-W", "1", host]).returncode == 0


class SsidConditionWatch:
    """Pauses and resumes SSIDs that have Conditional SSID Broadcast on."""

    def __init__(
        self,
        apply: Callable[[Callable[[str, Mapping[str, str]], bool | None]], bool],
        *,
        runner: CommandRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
        controller_up: Callable[[], bool] = lambda: False,
    ) -> None:
        self._apply = apply
        self._controller_up = controller_up
        self._probe = LinkProbe(runner or SubprocessRunner())
        self._clock = clock
        self._states: dict[str, _LinkState] = {}
        self._links: dict[int, bool] = {}
        self._tracks = set()

    def start(self, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        def run() -> None:
            while True:
                self.check()
                sleep(interval)

        thread = threading.Thread(target=run, name="ssid-condition", daemon=True)
        thread.start()
        return thread

    def check(self) -> bool:
        """One round. Never raises.

        The pings run between two passes, not inside one, so a SET never
        waits for them: ``apply`` holds the wireless lock while it runs.
        """
        try:
            self._tracks: set[int] = set()
            self._apply(self._collect)
            self._links = {track: self._link_up(track) for track in sorted(self._tracks)}
            return self._apply(self._decide)
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("Conditional SSID Broadcast check failed")
            return False

    def _link_up(self, track: int) -> bool:
        if self._controller_up():
            return True  # no ping needed while the controller answers
        return self._probe.up(track)

    def _collect(self, section: str, options: Mapping[str, str]) -> None:
        """First pass: note which links to check, change nothing."""
        condition = condition_from_options(options)
        if condition is not None:
            self._tracks.add(condition.track)

    def _decide(self, section: str, options: Mapping[str, str]) -> bool | None:
        """True to pause the section, False to resume it, None to leave it."""
        condition = condition_from_options(options)
        if condition is None:
            self._states.pop(section, None)
            # Settings gone but the marker left: resume it.
            return False if options.get(COND_OFF_OPTION) == "1" else None
        if condition.track not in self._links:
            # Turned on between the two passes: check it next round.
            return None
        up = self._links[condition.track]
        state = self._states.get(section)
        if state is None:
            # After a restart, start from what the section shows.
            state = self._states[section] = _LinkState(paused=options.get(COND_OFF_OPTION) == "1")
        was = state.paused
        paused = state.update(up, self._clock(), condition)
        if paused != was:
            log.info(
                "Conditional SSID Broadcast: SSID section %s %s (%s %s)",
                section,
                "paused" if paused else "resumed",
                "uplink" if condition.track == SSID_TRACK_UPLINK else "internet",
                "up" if up else "down",
            )
        return paused
