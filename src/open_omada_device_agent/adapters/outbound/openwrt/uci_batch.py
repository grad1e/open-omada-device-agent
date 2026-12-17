"""Run ``uci batch`` and check that its commits really happened."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .command_runner import TIMED_OUT, CommandResult, CommandRunner


@dataclass(frozen=True)
class FailedBatch(CommandResult):
    """A batch that failed after some of its commits may have worked."""

    committed: tuple[str, ...] = ()


def committed_configs(result: CommandResult) -> tuple[str, ...]:
    """The configs a failed batch has saved all the same."""
    return result.committed if isinstance(result, FailedBatch) else ()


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
    if result.returncode not in (0, TIMED_OUT):
        return result
    configs = list(dict.fromkeys(line.split()[1] for line in lines if _is_commit(line)))
    failed: list[str] = []
    for config in configs:
        changes = runner.run(["uci", "changes", config])
        if changes.returncode == 0 and changes.stdout.strip():
            failed.append(config)
    committed = tuple(config for config in configs if config not in failed)
    if result.returncode != 0:  # stopped in the middle: what is not staged may be saved
        return FailedBatch(result.returncode, result.stdout, result.stderr, committed)
    if not failed:
        return result
    for config in failed:
        runner.run(["uci", "revert", config])
    detail = (result.stderr or result.stdout).strip()
    message = f"uci commit failed for {', '.join(failed)}; staged changes reverted"
    return FailedBatch(1, result.stdout, f"{message}: {detail}" if detail else message, committed)


def run_uci_batch_if_changed(runner: CommandRunner, lines: Sequence[str]) -> tuple[CommandResult, bool]:
    """Run ``lines`` like ``run_uci_batch``, but commit only on a real change.

    The batch first runs without its ``commit`` lines. When ``uci show`` of
    every config it commits reads the same as before, the staged changes are
    reverted, nothing is written to flash, and this returns ``(ok, False)``.
    Otherwise the configs are committed and this returns ``(result, True)``.

    A config that already had staged changes, or that cannot be read, takes
    the plain path, so this never drops changes it did not make.
    """
    configs = list(dict.fromkeys(line.split()[1] for line in lines if _is_commit(line)))
    before: dict[str, str] = {}
    for config in configs:
        changes = runner.run(["uci", "changes", config])
        shown = runner.run(["uci", "-q", "show", config])
        if changes.returncode != 0 or changes.stdout.strip() or shown.returncode != 0:
            return run_uci_batch(runner, lines), True
        before[config] = shown.stdout
    if not configs:
        return run_uci_batch(runner, lines), True

    staged = [line for line in lines if not _is_commit(line)]
    result = runner.run(["uci", "-q", "batch"], input_text="\n".join(staged) + "\n")
    if result.returncode != 0:
        for config in configs:
            runner.run(["uci", "revert", config])
        return result, False
    same = all(runner.run(["uci", "-q", "show", config]).stdout == before[config] for config in configs)
    if same:
        for config in configs:
            runner.run(["uci", "revert", config])
        return CommandResult(returncode=0), False
    return run_uci_batch(runner, [f"commit {config}" for config in configs]), True


def _is_commit(line: str) -> bool:
    return line.startswith("commit ") and len(line.split()) == 2
