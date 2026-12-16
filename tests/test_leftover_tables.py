"""Tables of features that are off now are removed at startup."""
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.nftables import remove_leftover_tables


class Runner:
    def __init__(self, listed, returncode=0):
        self.listed = CommandResult(returncode, listed)
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(args)
        return self.listed if args[:2] == ["nft", "list"] else CommandResult(0)


def test_only_the_named_tables_are_deleted():
    runner = Runner("table inet fw4\ntable netdev openomada_urlf\ntable inet openomada_urlf\ntable netdev openomada_acl\n")
    remove_leftover_tables(runner, {"openomada_urlf"})
    assert runner.calls[1:] == [
        ["nft", "delete", "table", "netdev", "openomada_urlf"],
        ["nft", "delete", "table", "inet", "openomada_urlf"],
    ]


def test_nothing_runs_when_every_feature_is_on_or_nft_fails():
    runner = Runner("")
    remove_leftover_tables(runner, set())
    assert runner.calls == []
    broken = Runner("table inet openomada_acl\n", returncode=1)
    remove_leftover_tables(broken, {"openomada_acl"})
    assert len(broken.calls) == 1
