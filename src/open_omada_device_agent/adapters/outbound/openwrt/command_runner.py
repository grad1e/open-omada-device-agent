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


class SubprocessRunner:
    def run(self, args: Sequence[str], *, input_text: str | None = None) -> CommandResult:
        try:
            completed = subprocess.run(
                list(args),
                input=input_text,
                text=True,
                capture_output=True,
                check=False,
            )
        except OSError as exc:
            # A missing tool (no uci off OpenWrt) is a failed command. Raising
            # would end the ECSP session, which treats OSError as a lost
            # socket. 127 is what a shell returns for "command not found".
            return CommandResult(returncode=127, stderr=f"{args[0]}: {exc.strerror or exc}")
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
