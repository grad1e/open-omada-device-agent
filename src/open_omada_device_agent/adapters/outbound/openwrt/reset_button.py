"""Disable Hardware Reset (SET key ``gpiod``).

OpenWrt runs ``/etc/rc.button/reset`` when the reset button is pressed: a
short press reboots, a press of 5 s or more resets to factory defaults. To
turn the button off, the agent keeps the original handler as
``reset.openomada-orig`` and puts a handler there that does nothing. To turn
it on again, it moves the original back.

Recovery mode at boot (failsafe, a key press during preinit) does not use
this handler, so it still works with the button off.
"""

from __future__ import annotations

import logging

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner

log = logging.getLogger("open_omada.openwrt.reset_button")

HANDLER = "/etc/rc.button/reset"
BACKUP = "/etc/rc.button/reset.openomada-orig"
MARKER = "# open-omada-agent: Disable Hardware Reset"
DISABLED_HANDLER = f"""#!/bin/sh
{MARKER}
# The controller turned the reset button off. To turn it on by hand:
#   mv {BACKUP} {HANDLER}
# Recovery mode at boot still works.
return 0
"""


class OpenWrtResetButtonAdapter:
    """Command port for SET key ``gpiod``."""

    def __init__(self, runner: CommandRunner | None = None) -> None:
        self._runner = runner or SubprocessRunner()

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        config = update.hardware_reset
        if config is None:
            return ReconciliationResult(applied=True, changed=False)
        raw = update.raw_body.get("gpiod")
        log.info("Disable Hardware Reset SET body: %s", raw)
        if not capabilities.supports_disable_hardware_reset:
            return ReconciliationResult(
                applied=False, changed=False, error="Disable Hardware Reset is not supported on this AP"
            )
        current = self._runner.run(["cat", HANDLER])
        disabled_now = current.returncode == 0 and MARKER in current.stdout
        if config.disable_reset_button:
            if disabled_now:
                return ReconciliationResult(applied=True, changed=False)
            return self._disable(current.returncode == 0)
        if not disabled_now:
            return ReconciliationResult(applied=True, changed=False)
        return self._enable()

    def _disable(self, handler_exists: bool) -> ReconciliationResult:
        commands: list[tuple[list[str], str | None]] = []
        if handler_exists:
            commands.append((["cp", "-p", HANDLER, BACKUP], None))
        commands.append((["tee", HANDLER], DISABLED_HANDLER))
        commands.append((["chmod", "0755", HANDLER], None))
        for args, text in commands:
            result = self._runner.run(args, input_text=text)
            if result.returncode != 0:
                if handler_exists and args[0] != "cp":
                    self._runner.run(["mv", BACKUP, HANDLER])
                error = (result.stderr or result.stdout or f"{args[0]} failed").strip()
                return ReconciliationResult(applied=False, changed=False, error=error)
        log.info("Reset button turned off (the original handler is %s)", BACKUP)
        return ReconciliationResult(applied=True, changed=True, command_count=len(commands))

    def _enable(self) -> ReconciliationResult:
        if self._runner.run(["test", "-f", BACKUP]).returncode == 0:
            result = self._runner.run(["mv", BACKUP, HANDLER])
        else:
            # No backup (removed by hand): take the firmware's own copy.
            result = self._runner.run(["cp", "-p", "/rom" + HANDLER, HANDLER])
        if result.returncode != 0:
            error = (result.stderr or result.stdout or "restoring the reset handler failed").strip()
            return ReconciliationResult(applied=False, changed=False, error=error)
        log.info("Reset button turned on again")
        return ReconciliationResult(applied=True, changed=True, command_count=1)
