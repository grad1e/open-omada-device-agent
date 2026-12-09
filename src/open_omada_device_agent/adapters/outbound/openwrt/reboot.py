"""Reboot the AP when the controller asks (SET key ``system``).

The device list's Reboot sends ``{"action": 0}``. A Reboot Schedule sends
``{"action": 2, "param": {"rebootDelay": 60000}}`` a minute before its time
(Observed: lab, Controller 6.3.0.112). Other actions are Unknown and refused.

The agent answers the SET first and reboots a few seconds later, so the
controller gets the answer before the AP goes down.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.device.domain import SYSTEM_ACTION_DELAYED_REBOOT, SYSTEM_ACTION_REBOOT
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner

log = logging.getLogger(__name__)

# Time for the SET answer to leave before the AP goes down.
MIN_REBOOT_DELAY_SECONDS = 3.0
# A scheduled reboot comes 60 s early (Observed). Refuse delays far beyond
# that rather than keep a timer for days.
MAX_REBOOT_DELAY_SECONDS = 3600.0


def _start_timer(delay: float, target: Callable[[], None]) -> None:
    timer = threading.Timer(delay, target)
    timer.name = "reboot"
    timer.daemon = True
    timer.start()


class OpenWrtReboot:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        schedule: Callable[[float, Callable[[], None]], None] = _start_timer,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._schedule = schedule
        self._lock = threading.Lock()
        self._pending = False

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        command = update.system
        if command is None:
            return ReconciliationResult(applied=True, changed=False)
        if command.action not in (SYSTEM_ACTION_REBOOT, SYSTEM_ACTION_DELAYED_REBOOT):
            return ReconciliationResult(
                applied=False, changed=False, error=f"unsupported system action {command.action}"
            )
        if not capabilities.supports_reboot:
            return ReconciliationResult(
                applied=False, changed=False, error="reboot requested but the reboot capability is disabled"
            )
        delay = MIN_REBOOT_DELAY_SECONDS
        if command.action == SYSTEM_ACTION_DELAYED_REBOOT and command.reboot_delay_ms:
            delay = max(delay, command.reboot_delay_ms / 1000)
        if delay > MAX_REBOOT_DELAY_SECONDS:
            return ReconciliationResult(
                applied=False, changed=False, error=f"reboot delay {delay:.0f} s is too long"
            )
        with self._lock:
            if self._pending:
                log.info("Reboot already scheduled; ignoring the new request")
                return ReconciliationResult(applied=True, changed=False)
            self._pending = True
        log.warning("Controller asked for a reboot (action %s): rebooting in %.0f s", command.action, delay)
        self._schedule(delay, self._reboot)
        return ReconciliationResult(applied=True, changed=True)

    def _reboot(self) -> None:
        result = self._runner.run(["reboot"])
        if result.returncode != 0:
            log.error("Reboot failed: %s", (result.stderr or result.stdout or "").strip())
            with self._lock:
                self._pending = False
