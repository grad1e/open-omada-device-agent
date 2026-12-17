"""Tables of features that are off now are removed at startup."""
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.nftables import remove_leftover_tables, run_until_done
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.bootstrap import runtime
from open_omada_device_agent.bootstrap.settings import AgentSettings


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


def test_a_failed_removal_is_tried_again_in_the_background():
    results = [False, False, True]
    waits = []
    thread = run_until_done(lambda: results.pop(0), sleep=waits.append)
    thread.join(5)
    assert results == [] and waits == [30, 60]
    assert run_until_done(lambda: True) is None


def test_a_table_that_cannot_be_deleted_counts_as_not_done():
    class Busy(Runner):
        def run(self, args, *, input_text=None):
            return CommandResult(1, "", "busy") if args[1] == "delete" else super().run(args)

    assert not remove_leftover_tables(Busy("table inet openomada_acl\n"), {"openomada_acl"})
    assert not remove_leftover_tables(Runner("", returncode=1), {"openomada_acl"})
    assert remove_leftover_tables(Runner("table inet fw4\n"), {"openomada_acl"})


def test_startup_removes_the_tables_of_features_that_are_off(monkeypatch):
    removed, stopped = [], []
    tables_gone = [False]
    jobs = []
    monkeypatch.setattr(runtime, "detect_platform_capabilities", lambda **_: PlatformCapabilities("openwrt", has_nft=True))
    monkeypatch.setattr(
        runtime, "remove_leftover_tables", lambda _runner, names: removed.append(names) or tables_gone[0]
    )
    monkeypatch.setattr(runtime, "run_until_done", jobs.append)
    monkeypatch.setattr(runtime.OpenWrtUrlFilter, "remove_leftovers", lambda _self: stopped.append(True))
    runtime.build_runtime(AgentSettings.from_environment())
    (job,) = jobs

    assert not job()
    assert {"openomada_acl", "openomada_urlf"} <= removed[0]
    assert stopped == []  # its redirects may still be there
    tables_gone[0] = True
    assert job() and stopped == [True]


def test_startup_retries_the_ipv6_reload_itself_and_tells_the_portal_its_network(monkeypatch):
    ticks, portal = [], []

    class Watch:
        def __init__(self, tick):
            ticks.append(tick.__self__)

        def start(self):
            pass

    caps = PlatformCapabilities("openwrt", supports_ipv6_settings=True)
    monkeypatch.setattr(runtime, "detect_platform_capabilities", lambda **_: caps)
    monkeypatch.setattr(runtime, "WlanScheduleWatch", Watch)
    monkeypatch.setattr(runtime.OpenWrtStartupBootstrap, "portal_network", lambda _self: "guest")
    monkeypatch.setattr(runtime, "OpenWrtPortalRuntime", lambda **kwargs: portal.append(kwargs))
    runtime.build_runtime.cache_clear()
    agent = runtime.build_runtime(AgentSettings.from_environment())
    runtime.build_runtime.cache_clear()

    (ipv6,) = ticks  # runs without a controller session
    assert isinstance(ipv6, runtime.OpenWrtIpv6Settings)
    assert ipv6 in agent.configuration._background_ticks
    assert portal[0]["ssid_network"]() == "guest"
