"""Run commands on the AP and report what they did."""
from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


class CommandRunner(Protocol):
    def run(self, args: Sequence[str], *, input_text: str | None = None) -> "CommandResult":
        ...


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class ReconciliationResult:
    applied: bool
    changed: bool
    error: str = ""
    command_count: int = 0


# The longest command run here is a Wi-Fi scan or an openNDS restart (a few
# seconds). Long-lived listeners use Popen directly. A command that hangs
# (ubus waiting on a dead object, a stuck tool) must not block the session.
COMMAND_TIMEOUT_SECONDS = 120.0
# ndsctl answers in well under a second, or not at all when openNDS is stuck
# (Observed: lab Jio, openNDS 10.3.1). The INFORM loop calls it, so a long
# wait stops the AP from reporting to the controller.
NDSCTL_TIMEOUT_SECONDS = 10.0
# What timeout(1) returns.
TIMED_OUT = 124
# What a shell returns for "command not found".
NOT_STARTED = 127


class SubprocessRunner:
    def __init__(self, timeout: float = COMMAND_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    def run(self, args: Sequence[str], *, input_text: str | None = None) -> CommandResult:
        timeout = self._timeout
        if args[0] == "ndsctl":
            timeout = min(timeout, NDSCTL_TIMEOUT_SECONDS)
        try:
            completed = subprocess.run(
                list(args),
                input=input_text,
                text=True,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return CommandResult(
                returncode=TIMED_OUT, stderr=f"{args[0]}: timed out after {timeout:g} s"
            )
        except OSError as exc:
            # A missing tool (no uci off OpenWrt) is a failed command. Raising
            # would end the ECSP session, which treats OSError as a lost
            # socket.
            return CommandResult(returncode=NOT_STARTED, stderr=f"{args[0]}: {exc.strerror or exc}")
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
