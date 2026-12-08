"""Run ``uci batch`` and check that its commits really happened."""
from __future__ import annotations

from collections.abc import Sequence

from .command_runner import CommandResult, CommandRunner


def run_uci_batch(runner: CommandRunner, lines: Sequence[str]) -> CommandResult:
    """Run ``lines`` through ``uci -q batch``; fail if a ``commit`` in it failed.

    ``uci batch`` exits 0 even when a commit inside it cannot write the
    config file: it prints ``uci: I/O error`` and leaves the changes staged
    (Observed: OpenWrt 25.12.6, ``/etc/config/firewall`` mounted read-only).
    So after the batch, every committed config must have no staged changes
    left. If one has, its changes are reverted and the batch counts as
    failed, so callers that undo their work on failure do so.
    """
    result = runner.run(["uci", "-q", "batch"], input_text="\n".join(lines) + "\n")
    if result.returncode != 0:
        return result
    configs = [line.split()[1] for line in lines if line.startswith("commit ") and len(line.split()) == 2]
    failed: list[str] = []
    for config in dict.fromkeys(configs):
        changes = runner.run(["uci", "changes", config])
        if changes.returncode == 0 and changes.stdout.strip():
            failed.append(config)
    if not failed:
        return result
    for config in failed:
        runner.run(["uci", "revert", config])
    detail = (result.stderr or result.stdout).strip()
    message = f"uci commit failed for {', '.join(failed)}; staged changes reverted"
    return CommandResult(returncode=1, stdout=result.stdout, stderr=f"{message}: {detail}" if detail else message)
