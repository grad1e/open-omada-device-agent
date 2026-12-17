"""Run ``uci batch`` and check that its commits really happened."""
from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .command_runner import NOT_STARTED, CommandResult, CommandRunner
from .uci_syntax import parse_uci_show

_BATCH_LINE = re.compile(
    r"^(?P<command>[a-z_]+) (?P<config>\w+)\.(?P<section>[^.=]+)(?:\.(?P<option>[^=]+))?(?:=(?P<value>.*))?$", re.DOTALL
)


@dataclass(frozen=True)
class FailedBatch(CommandResult):
    """A batch that failed after some of its commits may have worked."""

    committed: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()  # could not be read, so saved or not


def committed_configs(result: CommandResult) -> tuple[str, ...]:
    """The configs a failed batch has saved all the same."""
    return result.committed if isinstance(result, FailedBatch) else ()


def maybe_committed_configs(result: CommandResult) -> tuple[str, ...]:
    """Those, and the ones nobody can tell: enough reason for a reload, not for more."""
    return (*result.committed, *result.unknown) if isinstance(result, FailedBatch) else ()


def run_uci_batch(runner: CommandRunner, lines: Sequence[str], *, file: Path | None = None) -> CommandResult:
    """Run ``lines`` through ``uci -q batch``; fail if a ``commit`` in it failed.

    ``uci batch`` exits 0 even when a commit inside it cannot write the
    config file: it prints ``uci: I/O error`` and leaves the changes staged
    (Observed: OpenWrt 25.12.6, ``/etc/config/firewall`` mounted read-only).
    So after the batch, every committed config must have no staged changes
    left. If one has, its changes are reverted and the batch counts as
    failed, so callers that undo their work on failure do so.

    With ``file``, uci reads the lines from that file. Its name then shows in
    the process list, and without the file uci does nothing.
    """
    if file is None:
        result = runner.run(["uci", "-q", "batch"], input_text="\n".join(lines) + "\n")
    else:
        result = runner.run(["uci", "-q", "-f", str(file), "batch"])
    if result.returncode == NOT_STARTED:
        return result
    configs = list(dict.fromkeys(line.split()[1] for line in lines if _is_commit(line)))
    failed: list[str] = []
    unread: list[str] = []
    for config in configs:
        changes = runner.run(["uci", "changes", config])
        if changes.returncode != 0:
            unread.append(config)
        elif changes.stdout.strip():
            failed.append(config)
    committed = tuple(config for config in configs if config not in failed)
    for config in failed:
        runner.run(["uci", "revert", config])
    if result.returncode != 0:
        # It was stopped or timed out. A config with nothing staged was either
        # saved or not reached yet.
        holds = {config: None if config in unread else _holds(runner, config, lines) for config in committed}
        return FailedBatch(
            result.returncode, result.stdout, result.stderr,
            tuple(config for config, held in holds.items() if held),
            tuple(config for config, held in holds.items() if held is None),
        )
    if not failed:
        return result
    detail = (result.stderr or result.stdout).strip()
    message = f"uci commit failed for {', '.join(failed)}; staged changes reverted"
    return FailedBatch(1, result.stdout, f"{message}: {detail}" if detail else message, committed)


def _holds(runner: CommandRunner, config: str, lines: Sequence[str]) -> bool | None:
    """Whether the config reads as ``lines`` leave it; None when nobody can tell."""
    expected: dict[tuple[str, str], str] = {}
    lists: dict[tuple[str, str], list[str]] = {}  # complete: the lines start them anew
    added: dict[tuple[str, str], dict[str, bool]] = {}  # value -> is in the list
    rebuilt: set[str] = set()  # sections written anew: they hold nothing else
    for line in lines:
        match = _BATCH_LINE.match(line)
        if match is None or match["config"] != config:
            continue
        section, key = match["section"], (match["section"], match["option"] or ".type")
        if match["command"] in ("add_list", "del_list"):
            value = " ".join(_words(match["value"] or "") or [])
            if match["command"] == "add_list" and (
                key in lists or section in rebuilt or expected.get(key) == ""
            ):
                expected.pop(key, None)
                lists.setdefault(key, []).append(value)
            else:
                added.setdefault(key, {})[value] = match["command"] == "add_list"
            continue
        if match["command"] == "delete" and match["option"] is None:
            rebuilt.add(section)
            for known in (expected, lists, added):
                for old in [old for old in known if old[0] == section]:
                    del known[old]
        for known in (lists, added):
            known.pop(key, None)
        expected[key] = (match["value"] or "").strip("'") if match["command"] == "set" else ""
    if not expected and not lists and not added:
        return None
    shown = runner.run(["uci", "-q", "show", config])
    if shown.returncode != 0:
        return None
    state = parse_uci_show(shown.stdout, config)
    if any(state.get(section, {}).get(option, "") != value for (section, option), value in expected.items()):
        return False
    if any((section, option) not in expected and (section, option) not in lists
           for section in rebuilt for option in state.get(section, {})):
        return False
    for key in (*lists, *added):
        prefix = f"{config}.{key[0]}.{key[1]}="
        text = next((line[len(prefix):] for line in shown.stdout.splitlines() if line.startswith(prefix)), "")
        words = _words(text)
        if words is None:
            return None
        if key in lists and words != lists[key]:
            return False
        if any((value in words) is not there for value, there in added.get(key, {}).items()):
            return False
    return True


def _words(text: str) -> list[str] | None:
    """The values of a list as ``uci show`` prints it: ``'one' 'two'``."""
    try:
        return shlex.split(text)
    except ValueError:
        return None


def run_uci_batch_if_changed(
    runner: CommandRunner, lines: Sequence[str], *, mark: Sequence[str] = ()
) -> tuple[CommandResult, bool]:
    """Run ``lines`` like ``run_uci_batch``, but commit only on a real change.

    The batch first runs without its ``commit`` lines. When ``uci show`` of
    every config it commits reads the same as before, the staged changes are
    reverted, nothing is written to flash, and this returns ``(ok, False)``.
    Otherwise the configs are committed and this returns ``(result, True)``.

    A config that already had staged changes, or that cannot be read, takes
    the plain path, so this never drops changes it did not make.

    ``mark`` lines are saved in the same commit, but are no change themselves.
    """
    marked = with_mark(lines, mark)
    configs = list(dict.fromkeys(line.split()[1] for line in lines if _is_commit(line)))
    before: dict[str, str] = {}
    for config in configs:
        changes = runner.run(["uci", "changes", config])
        shown = runner.run(["uci", "-q", "show", config])
        if changes.returncode != 0 or changes.stdout.strip() or shown.returncode != 0:
            return run_uci_batch(runner, marked), True
        before[config] = shown.stdout
    if not configs:
        return run_uci_batch(runner, marked), True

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
    return run_uci_batch(runner, with_mark([f"commit {config}" for config in configs], mark)), True


def with_mark(lines: Sequence[str], mark: Sequence[str]) -> list[str]:
    """``lines`` with ``mark`` put before the first commit."""
    first = next((number for number, line in enumerate(lines) if _is_commit(line)), len(lines))
    return [*lines[:first], *mark, *lines[first:]]


def _is_commit(line: str) -> bool:
    return line.startswith("commit ") and len(line.split()) == 2
