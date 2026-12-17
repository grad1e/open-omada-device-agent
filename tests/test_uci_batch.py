import pytest

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci_batch import (
    committed_configs,
    maybe_committed_configs,
    run_uci_batch,
    run_uci_batch_if_changed,
)


class _Runner:
    def __init__(self, *, batch_rc: int = 0, left: dict[str, str] | None = None) -> None:
        self.batch_rc = batch_rc
        self.left = left or {}
        self.calls: list[tuple[str, ...]] = []

    def run(self, args, *, input_text=None):
        args = tuple(args)
        self.calls.append(args)
        if args == ("uci", "-q", "batch"):
            return CommandResult(self.batch_rc, "", "uci: I/O error" if self.left else "")
        if args[:2] == ("uci", "changes"):
            return CommandResult(0, self.left.get(args[2], ""), "")
        return CommandResult(0, "", "")


def test_a_clean_commit_passes() -> None:
    runner = _Runner()

    result = run_uci_batch(runner, ["set system.@system[0].timezone='UTC'", "commit system"])

    assert result.returncode == 0
    assert runner.calls == [("uci", "-q", "batch"), ("uci", "changes", "system")]


def test_a_commit_that_left_changes_fails_and_reverts_them() -> None:
    runner = _Runner(left={"firewall": "firewall.x='rule'\n"})

    result = run_uci_batch(
        runner, ["set network.a=interface", "set firewall.x=rule", "commit network", "commit firewall"]
    )

    assert result.returncode == 1
    assert "firewall" in result.stderr and "network" not in result.stderr.split(";")[0]
    assert ("uci", "revert", "firewall") in runner.calls
    assert ("uci", "revert", "network") not in runner.calls


LINES = ["set network.a=interface", "commit network", "set wireless.a=wifi-iface", "commit wireless"]


class _Unread(_Runner):
    """``uci changes wireless`` fails."""

    def run(self, args, *, input_text=None):
        result = super().run(args, input_text=input_text)
        return CommandResult(1) if tuple(args) == ("uci", "changes", "wireless") else result


@pytest.mark.parametrize("code", [1, 124, -9])
@pytest.mark.parametrize("runner", [_Runner, _Unread])
def test_nobody_knows_what_a_stopped_batch_saved(code, runner) -> None:
    result = run_uci_batch(runner(batch_rc=code), LINES)
    assert result.returncode == code
    assert committed_configs(result) == ()
    assert maybe_committed_configs(result) == ("network", "wireless")


def test_a_stopped_batch_leaves_nothing_staged() -> None:
    runner = _Runner(batch_rc=124, left={"wireless": "wireless.a='wifi-iface'\n"})
    assert maybe_committed_configs(run_uci_batch(runner, LINES)) == ("network",)
    assert ("uci", "revert", "wireless") in runner.calls
    assert ("uci", "revert", "network") not in runner.calls


def test_a_commit_that_cannot_be_checked_is_no_success() -> None:
    runner = _Unread()
    result = run_uci_batch(runner, LINES)
    assert result.returncode == 1 and "wireless" in result.stderr
    assert committed_configs(result) == ("network",)
    assert maybe_committed_configs(result) == ("network", "wireless")
    assert ("uci", "revert", "wireless") in runner.calls


def test_a_batch_that_did_not_start_saved_nothing() -> None:
    runner = _Runner(batch_rc=127)
    result = run_uci_batch(runner, ["commit system"])
    assert result.returncode == 127 and maybe_committed_configs(result) == ()
    assert runner.calls == [("uci", "-q", "batch")]


def test_a_commit_that_did_not_start_leaves_nothing_staged() -> None:
    class Runner(_Runner):
        shows = 0

        def run(self, args, *, input_text=None):
            result = super().run(args, input_text=input_text)
            if tuple(args) == ("uci", "-q", "show", "wireless"):
                self.shows += 1
                return CommandResult(0, f"wireless.a.n='{self.shows}'\n")
            return CommandResult(127) if input_text and "commit" in input_text else result

    runner = Runner()
    result, _ = run_uci_batch_if_changed(runner, LINES[2:])
    assert result.returncode == 127
    assert runner.calls[-1] == ("uci", "revert", "wireless")
