"""Site band steering applied through usteer's UCI config."""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.usteer import (
    OpenWrtUsteerAdapter,
    parse_usteer_show,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

# The usteer package's /etc/config/usteer (2025.10.04), trimmed.
PACKAGE_SHOW = """\
usteer.@usteer[0]=usteer
usteer.@usteer[0].network='lan'
usteer.@usteer[0].syslog='1'
usteer.@usteer[0].debug_level='2'
"""

NON_STICK_KICK = {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 1,
                  "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 1}


class _Usteer:
    """Fake runner: applies uci batches to one section and tracks the service."""

    def __init__(self, show=PACKAGE_SHOW, running=True, batch_rc=0):
        self.section, self.options = parse_usteer_show(show)
        self.running = running
        self.batch_rc = batch_rc
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if args[:3] == ["uci", "-q", "show"]:
            if self.section is None:
                return CommandResult(1)
            lines = [f"usteer.{self.section}=usteer"]
            lines += [f"usteer.{self.section}.{k}='{v}'" for k, v in self.options.items() if k != ".type"]
            return CommandResult(0, "\n".join(lines) + "\n")
        if args[:3] == ["uci", "-q", "batch"]:
            if self.batch_rc:
                return CommandResult(self.batch_rc)
            for line in input_text.splitlines():
                verb, _, rest = line.partition(" ")
                if verb == "set":
                    path, _, value = rest.partition("=")
                    self.options[path.split(".")[2]] = value.strip("'")
                elif verb == "delete":
                    self.options.pop(rest.split(".")[2], None)
            return CommandResult(0)
        if args[-1] == "running":
            return CommandResult(0 if self.running else 1)
        if args[-1] == "reload":
            self.running = True
        if args[-1] == "stop":
            self.running = False
        return CommandResult(0)

    @property
    def service_calls(self):
        return [c[-1] for c in self.calls if c[0].endswith("usteer")]


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_roaming": True, "has_usteer": True, "supports_80211v": True,
              "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G)}
    values.update(overrides)
    return PlatformCapabilities(**values)


def _apply(runner, body, caps=None):
    adapter = OpenWrtUsteerAdapter(runner=runner, capabilities=caps or _caps())
    return adapter.reconcile(parse_config_body(body), caps or _caps())


def test_prefer_5ghz_turns_band_steering_on_and_starts_usteer():
    runner = _Usteer(running=False)

    result = _apply(runner, {"bandSteering": {"mode": 1}})

    assert result.applied and result.changed
    assert runner.options["enabled"] == "1"
    assert runner.options["band_steering_interval"] == "120000"
    assert "min_snr" not in runner.options
    assert runner.service_calls[-1] == "reload"
    # Options the agent does not own are left alone.
    assert runner.options["debug_level"] == "2"


def test_balance_is_applied_like_prefer():
    runner = _Usteer()

    _apply(runner, {"bandSteering": {"mode": 2}})

    assert runner.options["band_steering_interval"] == "120000"
    assert runner.options["openomada_band_steering"] == "2"


def test_band_steering_off_stops_usteer_and_writes_band_steering_off():
    runner = _Usteer()
    _apply(runner, {"bandSteering": {"mode": 1}})

    _apply(runner, {"bandSteering": {"mode": 0}})

    assert runner.options["enabled"] == "0"
    # usteer's own default is on, so off is written, not deleted.
    assert runner.options["band_steering_interval"] == "0"
    assert runner.running is False


def test_band_steering_without_80211v_is_not_applied():
    runner = _Usteer(running=False)
    caps = _caps(supports_80211v=False)

    _apply(runner, {"bandSteering": {"mode": 1}}, caps)

    assert runner.options["enabled"] == "0"
    assert runner.options["band_steering_interval"] == "0"
    assert runner.options["openomada_band_steering"] == "1"


def test_same_settings_again_change_nothing():
    runner = _Usteer()
    _apply(runner, {"bandSteering": {"mode": 1}})
    runner.calls.clear()

    result = _apply(runner, {"bandSteering": {"mode": 1}})

    assert result.applied and not result.changed
    assert not any(c[:3] == ("uci", "-q", "batch") for c in runner.calls)


def test_without_usteer_settings_are_accepted_and_not_applied():
    runner = _Usteer()

    result = _apply(runner, {"bandSteering": {"mode": 1}}, _caps(supports_roaming=False))

    assert result.applied and not result.changed
    assert runner.calls == []


def test_failed_uci_batch_is_reverted_and_refused():
    runner = _Usteer(batch_rc=1)

    result = _apply(runner, {"bandSteering": {"mode": 1}})

    assert not result.applied
    assert ("uci", "revert", "usteer") in runner.calls


def test_first_tick_stops_a_freshly_installed_usteer_once():
    runner = _Usteer(running=True)
    adapter = OpenWrtUsteerAdapter(runner=runner, capabilities=_caps())

    adapter.tick()
    adapter.tick()

    assert runner.options["enabled"] == "0"
    assert runner.options["band_steering_interval"] == "0"
    assert runner.options["openomada_managed"] == "1"
    assert runner.running is False
    assert runner.service_calls.count("stop") == 1


def test_tick_leaves_a_usteer_the_agent_already_set_up():
    runner = _Usteer()
    _apply(runner, {"bandSteering": {"mode": 1}})
    runner.calls.clear()

    OpenWrtUsteerAdapter(runner=runner, capabilities=_caps()).tick()

    assert runner.options["enabled"] == "1"
    assert runner.running is True
    assert not any(c[:3] == ("uci", "-q", "batch") for c in runner.calls)


def test_tick_does_nothing_without_roaming_support():
    runner = _Usteer()

    OpenWrtUsteerAdapter(runner=runner, capabilities=_caps(supports_roaming=False)).tick()

    assert runner.calls == []


def test_band_steering_on_a_single_band_ap_is_not_applied():
    runner = _Usteer(running=False)

    _apply(runner, {"bandSteering": {"mode": 1}}, _caps(radio_bands=(RadioBand.TWO_G,)))

    assert runner.options["band_steering_interval"] == "0"
    assert runner.options["enabled"] == "0"


def test_missing_usteer_config_is_a_soft_error():
    runner = _Usteer(show="")

    result = _apply(runner, {"bandSteering": {"mode": 1}})

    # Applied, so the other domains of the SET still go through.
    assert result.applied and not result.changed
    assert "no config section" in result.error
    assert not any(c[:3] == ("uci", "-q", "batch") for c in runner.calls)


def test_roaming_key_leaves_usteer_alone():
    runner = _Usteer(running=False)

    result = _apply(runner, {"roaming": NON_STICK_KICK})

    assert result.applied and not result.changed
    assert runner.calls == []


def test_band_steering_removes_an_old_non_stick_kick():
    runner = _Usteer(show=PACKAGE_SHOW + "usteer.@usteer[0].min_snr='-75'\nusteer.@usteer[0].openomada_non_stick='1'\n")

    _apply(runner, {"bandSteering": {"mode": 1}})

    assert "min_snr" not in runner.options
    assert "openomada_non_stick" not in runner.options


def test_first_tick_removes_an_old_non_stick_kick_and_keeps_band_steering():
    old = (PACKAGE_SHOW + "usteer.@usteer[0].openomada_managed='1'\n"
           "usteer.@usteer[0].openomada_band_steering='1'\nusteer.@usteer[0].openomada_non_stick='1'\n"
           "usteer.@usteer[0].enabled='1'\nusteer.@usteer[0].band_steering_interval='120000'\n"
           "usteer.@usteer[0].min_snr='-75'\n")
    runner = _Usteer(show=old)

    OpenWrtUsteerAdapter(runner=runner, capabilities=_caps()).tick()

    assert "min_snr" not in runner.options
    assert "openomada_non_stick" not in runner.options
    assert runner.options["band_steering_interval"] == "120000"
    assert runner.running is True


def test_first_tick_stops_a_usteer_kept_only_for_an_old_non_stick_kick():
    old = (PACKAGE_SHOW + "usteer.@usteer[0].openomada_managed='1'\n"
           "usteer.@usteer[0].openomada_band_steering='0'\nusteer.@usteer[0].openomada_non_stick='1'\n"
           "usteer.@usteer[0].enabled='1'\nusteer.@usteer[0].band_steering_interval='0'\n"
           "usteer.@usteer[0].min_snr='-75'\n")
    runner = _Usteer(show=old)

    OpenWrtUsteerAdapter(runner=runner, capabilities=_caps()).tick()

    assert "min_snr" not in runner.options
    assert runner.options["enabled"] == "0"
    assert runner.running is False


def test_without_usteer_installed_band_steering_is_not_applied():
    runner = _Usteer()

    result = _apply(runner, {"bandSteering": {"mode": 1}}, _caps(has_usteer=False))

    assert result.applied and not result.changed
    assert runner.calls == []
