"""Conditional SSID Broadcast Control (SSID item ``ssidCondCtrl``)."""
import threading

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ssid_condition import (
    COND_OFF_OPTION,
    LinkProbe,
    SsidConditionWatch,
    condition_pause_lines,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter, build_uci_batch, validate_update
from open_omada_device_agent.adapters.outbound.openwrt.uci_schedule import SCHEDULE_OFF_OPTION, _schedule_lines
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand, SsidCondition

SSID_ID = 1001
# What the lab controller sent for Internet with Up 40 s and Down 50 s
# (Observed: 6.3.0.112).
SEEN = {"ssidCtrlEnable": True, "uplinkTrackType": 1, "upDelayTime": 40, "downDelayTime": 50}


def _caps(**extra):
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        **extra,
    )


def _body(cond=None, **item_extra):
    item = {"id": SSID_ID, "index": 1, "ssidName": "lab", "pskKey": "network-passphrase", "pskVer": 2, **item_extra}
    if cond is not None:
        item["ssidCondCtrl"] = cond
    return {"ssid_2G": {"radioId": 0, "ssid": [item]}}


def test_parse():
    assert parse_config_body(_body(SEEN)).wlans[0].condition == SsidCondition(track=1, up_delay=40, down_delay=50)
    assert parse_config_body(_body({"ssidCtrlEnable": False})).wlans[0].condition is None
    assert parse_config_body(_body()).wlans[0].condition is None


def test_ignored_without_the_capability(caplog):
    # An EAP without the option applies the rest of the SSID (Observed: EAP225).
    update = parse_config_body(_body(SEEN))
    with caplog.at_level("INFO"):
        assert validate_update(update, _caps()) == ()
    assert "Conditional SSID Broadcast ignored" in caplog.text
    assert build_uci_batch(update, _caps()) == build_uci_batch(parse_config_body(_body()), _caps())


def test_refused_for_bad_values():
    assert validate_update(parse_config_body(_body(SEEN)), _caps(supports_ssid_condition=True)) == ()
    bad = parse_config_body(_body({**SEEN, "uplinkTrackType": 2, "upDelayTime": 5}))
    errors = validate_update(bad, _caps(supports_ssid_condition=True))
    assert any("uplinkTrackType 2" in e for e in errors) and any("10 to 300" in e for e in errors)


def test_enhanced_iot_changes_nothing_else_in_the_ssid():
    # The controller sends the options it turns off in their own fields.
    sent = {"pmfMode": 3, "loadBalance": 0, "fastTransition": {"enable11r": False}}
    on = parse_config_body(_body(iotEnhancedEn=True, **sent))
    off = parse_config_body(_body(iotEnhancedEn=False, **sent))
    assert on.wlans[0].iot_enhanced is True
    assert validate_update(on, _caps()) == ()
    assert build_uci_batch(on, _caps()) == build_uci_batch(off, _caps())


@pytest.mark.parametrize(
    "extra, name",
    [
        ({"pmfMode": 2}, "PMF"),
        ({"loadBalance": 1}, "Load Balance"),
        ({"fastTransition": {"enable11r": True}}, "802.11r"),
        ({"multiCast": {"multiCastEn": True, "chUtil": 100, "arpCastEn": True, "ipv6CastEn": True, "mode": 0}},
         "ARP-to-Unicast"),
    ],
)
def test_enhanced_iot_refuses_the_options_it_turns_off(extra, name):
    errors = validate_update(parse_config_body(_body(iotEnhancedEn=True, **extra)), _caps())
    assert f"Enhanced IoT Connectivity cannot be used with {name}" in errors


def test_enhanced_iot_is_for_2g_only():
    body = {"ssid_5G": _body(iotEnhancedEn=True)["ssid_2G"]}
    errors = validate_update(parse_config_body(body), _caps())
    assert any("other than 2.4 GHz" in error for error in errors)



def test_uci_lines():
    batch = build_uci_batch(parse_config_body(_body(SEEN)), _caps(supports_ssid_condition=True))
    assert "set wireless.openomada_2g_1.openomada_cond_track='1'" in batch
    assert "set wireless.openomada_2g_1.openomada_cond_up='40'" in batch
    assert "set wireless.openomada_2g_1.openomada_cond_down='50'" in batch


def test_a_set_keeps_a_paused_ssid_paused():
    paused = {"openomada_2g_1": {".type": "wifi-iface", COND_OFF_OPTION: "1", "disabled": "1"}}
    batch = build_uci_batch(parse_config_body(_body(SEEN)), _caps(supports_ssid_condition=True), wireless_state=paused)
    rebuilt = batch[batch.index("delete wireless.openomada_2g_1"):]
    assert "set wireless.openomada_2g_1.disabled='1'" in rebuilt
    assert "set wireless.openomada_2g_1.openomada_cond_off='1'" in rebuilt
    # Turning the condition off in the same SET lets the SSID broadcast.
    off = _body({"ssidCtrlEnable": False})
    batch = build_uci_batch(parse_config_body(off), _caps(supports_ssid_condition=True), wireless_state=paused)
    assert "set wireless.openomada_2g_1.openomada_cond_off='1'" not in batch


def test_component_version():
    assert ap_components_v2(_caps())["ssid"] == "2.20"
    assert ap_components_v2(_caps(supports_ssid_condition=True))["ssid"] == "2.22"


def test_pause_and_resume_lines_respect_the_schedule():
    s = "openomada_2g_1"
    assert condition_pause_lines(s, {}, True, (SCHEDULE_OFF_OPTION,)) == (
        "set wireless.openomada_2g_1.disabled='1'",
        "set wireless.openomada_2g_1.openomada_cond_off='1'",
    )
    marked = {COND_OFF_OPTION: "1", "disabled": "1"}
    assert condition_pause_lines(s, marked, True, (SCHEDULE_OFF_OPTION,)) == ()
    assert "delete wireless.openomada_2g_1.disabled" in condition_pause_lines(s, marked, False, (SCHEDULE_OFF_OPTION,))
    both = {**marked, SCHEDULE_OFF_OPTION: "1"}
    assert condition_pause_lines(s, both, False, (SCHEDULE_OFF_OPTION,)) == (
        "delete wireless.openomada_2g_1.openomada_cond_off",
    )
    # The schedule ending does not resume an SSID the condition holds off.
    assert _schedule_lines(s, both, False) == ("delete wireless.openomada_2g_1.openomada_schedule_off",)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _section(**extra):
    return {".type": "wifi-iface", "openomada_cond_track": "0", "openomada_cond_up": "40",
            "openomada_cond_down": "50", **extra}


def _watch(link):
    clock = _Clock()
    decisions = []

    def apply(decide):
        result = decide("openomada_2g_1", options)
        if decide.__name__ == "_decide":
            decisions.append(result)
        return False

    options = _section()
    watch = SsidConditionWatch(apply, clock=clock)
    watch._probe = type("Probe", (), {"up": lambda self, track: link[0]})()
    return watch, clock, decisions


def test_delays():
    link = [True]
    watch, clock, decisions = _watch(link)
    watch.check()
    link[0] = False
    for t in (1, 30, 50):
        clock.now = t
        watch.check()
    # Down at t=1: paused once it has been down for 50 s (t=51).
    assert decisions == [False, False, False, False]
    clock.now = 51
    watch.check()
    assert decisions[-1] is True
    link[0] = True
    for t in (60, 99):
        clock.now = t
        watch.check()
    assert decisions[-1] is True  # up for 39 s only
    clock.now = 100
    watch.check()
    assert decisions[-1] is False


def test_a_short_blip_does_not_pause():
    link = [True]
    watch, clock, decisions = _watch(link)
    link[0] = False
    clock.now = 1
    watch.check()
    link[0] = True
    clock.now = 2
    watch.check()
    link[0] = False
    clock.now = 40
    watch.check()
    clock.now = 60
    watch.check()
    assert decisions == [False, False, False, False]


def test_pings_run_outside_the_wireless_lock():
    lock = threading.Lock()
    held_during_ping = []

    def apply(decide):
        with lock:
            return decide("openomada_2g_1", _section()) is not None

    watch = SsidConditionWatch(apply)

    class Probe:
        def up(self, track):
            held_during_ping.append(lock.locked())
            return True

    watch._probe = Probe()
    watch.check()
    watch.check()
    assert held_during_ping == [False, False]


def test_a_track_turned_on_between_passes_waits_a_round():
    watch = SsidConditionWatch(lambda decide: False)
    watch._links = {}
    assert watch._decide("s", _section()) is None


def test_settings_gone_resumes_a_marked_section():
    watch = SsidConditionWatch(lambda decide: decide("s", {COND_OFF_OPTION: "1"}))
    assert watch._decide("s", {COND_OFF_OPTION: "1"}) is False
    assert watch._decide("s", {}) is None


class _Runner:
    def __init__(self, outputs):
        self.outputs = outputs
        self.calls = []

    def run(self, args, input_text=None, **_):
        self.calls.append(tuple(args))
        for prefix, result in self.outputs.items():
            if tuple(args[: len(prefix)]) == prefix:
                return result
        return CommandResult(1, "", "")


def test_probe_uplink_and_internet():
    runner = _Runner({
        ("ip",): CommandResult(0, "default via 192.0.2.1 dev br-lan proto static\n"),
        ("ping", "-c", "1", "-W", "1", "192.0.2.1"): CommandResult(0),
        ("ping", "-c", "1", "-W", "1", "8.8.8.8"): CommandResult(0),
    })
    probe = LinkProbe(runner)
    assert probe.up(0) is True
    assert probe.up(1) is True  # 1.1.1.1 failed, 8.8.8.8 answered
    assert probe.up(0) is True
    assert LinkProbe(_Runner({("ip",): CommandResult(0, "")})).up(0) is False


def test_condition_tick_writes_and_reloads():
    show = "\n".join([
        "wireless.openomada_2g_1=wifi-iface",
        "wireless.openomada_2g_1.openomada_managed='1'",
        "wireless.openomada_2g_1.openomada_ssid_id='1001'",
        "wireless.openomada_2g_1.openomada_band='0'",
        "wireless.openomada_2g_1.openomada_cond_track='1'",
    ])
    runner = _Runner({
        ("uci", "-q", "show"): CommandResult(0, show),
        ("uci", "-q", "batch"): CommandResult(0),
        ("uci", "changes"): CommandResult(0, ""),
        ("wifi",): CommandResult(0),
    })
    adapter = OpenWrtUciAdapter(runner)
    assert adapter.condition_tick(lambda section, options: True) is True
    assert ("wifi", "reload") in runner.calls
    runner.calls.clear()
    assert adapter.condition_tick(lambda section, options: None) is False
    assert ("wifi", "reload") not in runner.calls


def _internet_watch(link, controller):
    clock = _Clock()
    decisions = []
    pings = []

    def apply(decide):
        result = decide("openomada_2g_1", _section(openomada_cond_track="1"))
        if decide.__name__ == "_decide":
            decisions.append(result)
        return False

    watch = SsidConditionWatch(apply, clock=clock, controller_up=lambda: controller[0])

    class Probe:
        def up(self, track):
            pings.append(track)
            return link[0]

    watch._probe = Probe()
    return watch, clock, decisions, pings


def test_internet_tracking_stays_up_while_the_controller_answers():
    # EAP225: internet cut but controller reachable, SSID stayed on (Observed).
    link, controller = [False], [True]
    watch, clock, decisions, pings = _internet_watch(link, controller)
    for t in (0, 30, 60, 120):
        clock.now = t
        watch.check()
    assert decisions == [False, False, False, False]
    assert pings == []  # no ping while the controller answers


def test_internet_tracking_stays_up_on_internet_alone():
    # EAP225: controller stopped but internet up, SSID stayed on (Observed).
    link, controller = [True], [False]
    watch, clock, decisions, _pings = _internet_watch(link, controller)
    for t in (0, 30, 60, 120):
        clock.now = t
        watch.check()
    assert decisions == [False, False, False, False]


def test_internet_tracking_pauses_with_neither():
    link, controller = [False], [True]
    watch, clock, decisions, _pings = _internet_watch(link, controller)
    watch.check()
    controller[0] = False
    clock.now = 1
    watch.check()
    clock.now = 51
    watch.check()
    assert decisions[-1] is True
    controller[0] = True  # the controller is back: resume after the Up Delay
    clock.now = 60
    watch.check()
    clock.now = 100
    watch.check()
    assert decisions[-1] is False


def test_uplink_tracking_stays_up_while_the_controller_answers():
    # EAP225: dead gateway but controller reachable, SSID stayed on (Observed).
    clock = _Clock()
    decisions = []
    pings = []

    def apply(decide):
        result = decide("openomada_2g_1", _section())
        if decide.__name__ == "_decide":
            decisions.append(result)
        return False

    controller = [True]
    watch = SsidConditionWatch(apply, clock=clock, controller_up=lambda: controller[0])

    class Probe:
        def up(self, track):
            pings.append(track)
            return False

    watch._probe = Probe()
    for t in (0, 30, 60, 120):
        clock.now = t
        watch.check()
    assert decisions == [False, False, False, False]
    assert pings == []
    controller[0] = False  # gateway and controller both gone: pause
    clock.now = 121
    watch.check()
    clock.now = 171
    watch.check()
    assert decisions[-1] is True
    assert pings == [0, 0]
