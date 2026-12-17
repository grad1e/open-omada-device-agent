import pytest

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci_batch import committed_configs, maybe_committed_configs, run_uci_batch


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


LINES = [
    "set network.vlan30=interface", "set network.vlan30.device='br-lan.30'", "commit network",
    "delete wireless.old", "set wireless.a=wifi-iface", "set wireless.a.ssid='it'\\''s'",
    "add_list wireless.a.maclist='02:aa:bb:cc:dd:01'", "delete wireless.a.key", "commit wireless",
]
NETWORK = "network.vlan30=interface\nnetwork.vlan30.device='br-lan.30'\n"
WIRELESS = "wireless.a=wifi-iface\nwireless.a.ssid='it'\\''s'\nwireless.a.maclist='02:aa:bb:cc:dd:01'\n"


class _Stopped(_Runner):
    """The batch ends early with this exit code; ``shown`` is what is saved then."""

    def __init__(self, code: int, shown: dict[str, str], left: dict[str, str] | None = None) -> None:
        super().__init__(batch_rc=code, left=left)
        self.shown = shown

    def run(self, args, *, input_text=None):
        result = super().run(args, input_text=input_text)
        if tuple(args[:3]) == ("uci", "-q", "show"):
            text = self.shown.get(args[3])
            return CommandResult(1) if text is None else CommandResult(0, text)
        return result


@pytest.mark.parametrize("code", [1, 124, -9])
@pytest.mark.parametrize(("shown", "committed"), [
    ({"network": "", "wireless": "wireless.old=wifi-iface\n"}, ()),  # stopped before it did anything
    ({"network": NETWORK, "wireless": "wireless.old=wifi-iface\n"}, ("network",)),
    ({"network": NETWORK, "wireless": WIRELESS + "wireless.old=wifi-iface\n"}, ("network",)),
    ({"network": NETWORK, "wireless": WIRELESS}, ("network", "wireless")),
    ({"network": NETWORK}, ("network",)),  # cannot be read: not reported as saved
])
def test_a_stopped_batch_reports_what_it_saved(code, shown, committed) -> None:
    result = run_uci_batch(_Stopped(code, shown), LINES)
    assert result.returncode == code
    assert committed_configs(result) == committed
    assert maybe_committed_configs(result) == (("network", "wireless") if "wireless" not in shown else committed)


def test_a_stopped_batch_leaves_nothing_staged() -> None:
    runner = _Stopped(124, {"network": NETWORK, "wireless": ""}, left={"wireless": "wireless.a='wifi-iface'\n"})
    assert committed_configs(run_uci_batch(runner, LINES)) == ("network",)
    assert ("uci", "revert", "wireless") in runner.calls
    assert ("uci", "revert", "network") not in runner.calls


def test_a_batch_that_did_not_start_saved_nothing() -> None:
    runner = _Runner(batch_rc=127)
    result = run_uci_batch(runner, ["commit system"])
    assert result.returncode == 127 and committed_configs(result) == ()
    assert runner.calls == [("uci", "-q", "batch")]


@pytest.mark.parametrize(("lines", "before", "after"), [
    # Only a list changes: the rest of the section reads the same before and after.
    (
        ["delete wireless.a", "set wireless.a=wifi-iface", "add_list wireless.a.maclist='two'",
         "add_list wireless.a.maclist='it'\\''s'"],
        "wireless.a=wifi-iface\nwireless.a.maclist='one'\n",
        "wireless.a=wifi-iface\nwireless.a.maclist='two' 'it'\\''s'\n",
    ),
    (
        ["delete wireless.a", "set wireless.a=wifi-iface", "add_list wireless.a.maclist='two'"],
        "wireless.a=wifi-iface\nwireless.a.maclist='one' 'two'\n",
        "wireless.a=wifi-iface\nwireless.a.maclist='two'\n",
    ),
    (  # an option that is gone
        ["delete wireless.a", "set wireless.a=wifi-iface"],
        "wireless.a=wifi-iface\nwireless.a.hidden='1'\n",
        "wireless.a=wifi-iface\n",
    ),
    (
        ["delete wireless.a.maclist", "add_list wireless.a.maclist='two'"],
        "wireless.a=wifi-iface\nwireless.a.maclist='one' 'two'\n",
        "wireless.a=wifi-iface\nwireless.a.maclist='two'\n",
    ),
    (
        ["del_list wireless.a.maclist='one'", "add_list wireless.a.maclist='two'"],
        "wireless.a=wifi-iface\nwireless.a.maclist='zero' 'one'\n",
        "wireless.a=wifi-iface\nwireless.a.maclist='zero' 'two'\n",
    ),
])
def test_a_stopped_batch_that_only_removes_or_changes_a_list(lines, before, after) -> None:
    lines = [*lines, "commit wireless"]
    stopped = run_uci_batch(_Stopped(124, {"wireless": before}), lines)
    assert maybe_committed_configs(stopped) == ()
    saved = run_uci_batch(_Stopped(124, {"wireless": after}), lines)
    assert committed_configs(saved) == ("wireless",)
