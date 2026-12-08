from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci_batch import run_uci_batch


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


def test_a_failed_batch_is_returned_as_it_is() -> None:
    runner = _Runner(batch_rc=1)

    assert run_uci_batch(runner, ["commit system"]).returncode == 1
    assert runner.calls == [("uci", "-q", "batch")]
