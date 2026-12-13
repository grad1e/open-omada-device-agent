"""A SET that leaves the wireless config as it was writes nothing and does
not reload Wi-Fi."""

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from open_omada_device_agent.adapters.outbound.openwrt.uci_batch import run_uci_batch_if_changed
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

SHOW = """wireless.radio0=wifi-device
wireless.radio0.band='2g'
wireless.radio1=wifi-device
wireless.radio1.band='5g'
wireless.radio1.openomada_uapsd='1'
"""


class StagingRunner:
    """A uci that stages a batch: ``uci show`` reads ``after`` once a batch
    without commits ran, until ``uci revert``."""

    def __init__(self, after: str = SHOW, *, staged_before: str = "", fail_reload: bool = False):
        self.after = after
        self.staged = False
        self.staged_before = staged_before
        self.fail_reload = fail_reload
        self.calls: list[tuple[str, ...]] = []

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append(command)
        if command[:3] == ("uci", "-q", "show"):
            return CommandResult(0, self.after if self.staged else SHOW)
        if command[:2] == ("uci", "changes"):
            return CommandResult(0, self.staged_before)
        if command == ("uci", "-q", "batch"):
            if "commit " in (input_text or ""):
                self.staged_before = ""
            else:
                self.staged = True
            return CommandResult(0)
        if command[:2] == ("uci", "revert"):
            self.staged = False
        if command == ("wifi", "reload") and self.fail_reload:
            return CommandResult(1, "", "reload failed")
        return CommandResult(0)


def _caps():
    return PlatformCapabilities(
        platform="openwrt",
        has_uci=True,
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
    )


def _uapsd_on():
    return parse_config_body({"qosConfig_5G": {"radioId": 1, "uapsdEnable": 1}})


def test_a_set_that_changes_nothing_is_reverted_without_a_reload():
    runner = StagingRunner()

    result = OpenWrtUciAdapter(runner, skip_unchanged_reload=True).reconcile(_uapsd_on(), _caps())

    assert (result.applied, result.changed) == (True, False)
    assert ("uci", "revert", "wireless") in runner.calls
    assert ("wifi", "reload") not in runner.calls


def test_a_set_that_changes_the_config_commits_and_reloads():
    runner = StagingRunner(after=SHOW.replace("openomada_uapsd='1'", "openomada_uapsd='0'"))

    result = OpenWrtUciAdapter(runner, skip_unchanged_reload=True).reconcile(_uapsd_on(), _caps())

    assert (result.applied, result.changed) == (True, True)
    assert ("uci", "revert", "wireless") not in runner.calls
    assert ("wifi", "reload") in runner.calls


def test_a_failed_reload_is_retried_by_the_next_set_even_without_a_change():
    runner = StagingRunner(after=SHOW + "wireless.radio1.channel='36'\n", fail_reload=True)
    adapter = OpenWrtUciAdapter(runner, skip_unchanged_reload=True)
    assert not adapter.reconcile(_uapsd_on(), _caps()).applied

    runner.after = SHOW
    runner.staged = False
    runner.fail_reload = False
    runner.calls.clear()
    result = adapter.reconcile(_uapsd_on(), _caps())

    assert result.applied
    assert ("wifi", "reload") in runner.calls


def test_changes_staged_before_the_batch_are_committed_not_reverted():
    runner = StagingRunner(staged_before="wireless.radio0.channel='6'\n")

    result, written = run_uci_batch_if_changed(runner, ["set wireless.radio0.band='2g'", "commit wireless"])

    assert result.returncode == 0 and written
    assert ("uci", "revert", "wireless") not in runner.calls
