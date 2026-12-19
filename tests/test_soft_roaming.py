"""Non-Stick Roaming sent by the agent through hostapd 802.11v requests."""
import json

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.soft_roaming import (
    KICK_BACKOFF_SECONDS,
    NonStickPolicy,
    NonStickSettings,
    OpenWrtSoftRoaming,
    supports_bss_transition,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities

MAC = "02:aa:bb:cc:dd:01"
BTM_CAPS = [5, 0, 74, 2, 1, 64, 0, 64, 0, 33, 16]  # byte 2 has bit 0x08
NO_BTM_CAPS = [5, 0, 0, 2]
ROAMING_OFF = {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
               "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 0}
NON_STICK = {**ROAMING_OFF, "nonStickRoaming": 1}


def _client(signal, **overrides):
    info = {"authorized": True, "wds": False, "signal": signal, "extended_capabilities": BTM_CAPS}
    info.update(overrides)
    return info


def _run(policy, signals, *, start=0.0, step=5.0, force=False, iface="phy1-ap0", mac=MAC, **client):
    """Feed one client's signal readings, POLL_SECONDS apart; return all requests."""
    requests = []
    for i, signal in enumerate(signals):
        clients = {} if signal is None else {mac: _client(signal, **client)}
        requests += policy.step(start + i * step, {iface: clients}, force=force)
    return requests


def test_bss_transition_bit_is_read_from_extended_capabilities():
    assert supports_bss_transition({"extended_capabilities": BTM_CAPS})
    assert not supports_bss_transition({"extended_capabilities": NO_BTM_CAPS})
    assert not supports_bss_transition({"extended_capabilities": []})
    assert not supports_bss_transition({})


def test_weak_client_is_asked_once_after_settling_and_three_low_reads():
    policy = NonStickPolicy()

    # 0..55 s settling at -80 dBm, then low reads continue.
    requests = _run(policy, [-80] * 14)

    assert len(requests) == 1
    request = requests[0]
    assert (request.iface, request.mac, request.signal) == ("phy1-ap0", MAC, -80)
    payload = request.payload()
    assert payload == {"addr": MAC, "disassociation_imminent": False, "validity_period": 100}
    assert "disassociation_timer" not in payload


def test_requests_repeat_at_most_once_a_minute():
    policy = NonStickPolicy()

    requests = _run(policy, [-80] * 40)  # 0 to 195 s: asked at 60, 120 and 180 s

    assert len(requests) == 3


def _ask_times(policy, seconds, *, mac=MAC, iface="phy1-ap0"):
    times = []
    for t in range(0, seconds, 5):
        if policy.step(float(t), {iface: {mac: _client(-80)}}, force=False):
            times.append(t)
    return times


def test_a_client_that_ignores_requests_is_asked_less_often(caplog):
    caplog.set_level("INFO", logger="open_omada.openwrt.non_stick")
    times = _ask_times(NonStickPolicy(), 6000)

    # Three a minute apart, then waits of 10, 20 and 40 minutes, then hourly.
    assert times[:3] == [60, 120, 180]
    assert [b - a for a, b in zip(times[2:], times[3:])] == [600, 1200, 2400][: len(times) - 3]
    assert "did not roam after 3 requests; next request in 10 min" in caplog.text


def test_the_wait_is_at_most_an_hour():
    times = _ask_times(NonStickPolicy(), 6 * 3600)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert max(gaps) == 3600
    assert gaps[-1] == 3600


def test_accepting_a_roam_resets_the_count():
    policy = NonStickPolicy()
    assert _ask_times(policy, 200) == [60, 120, 180]
    policy.accepted(MAC)
    # Back at the usual pace on its next join.
    assert _run(policy, [None] + [-80] * 14, start=300.0) != []


def test_the_count_follows_the_client_to_another_band():
    policy = NonStickPolicy()
    assert _ask_times(policy, 200, iface="phy1-ap0") == [60, 120, 180]
    # Straight to this AP's other radio: still waiting out its 10 minutes.
    assert _run(policy, [-80] * 20, start=200.0, iface="phy0-ap0") == []


def test_a_client_that_was_away_ten_minutes_starts_with_a_clean_count():
    policy = NonStickPolicy()
    assert _ask_times(policy, 200) == [60, 120, 180]
    # Gone at 200 s (it roamed), back weak at 800 s: asked at the usual pace.
    _run(policy, [None], start=200.0)
    assert len(_run(policy, [-80] * 14, start=800.0)) == 1


def test_a_client_that_rejoins_soon_keeps_its_wait():
    policy = NonStickPolicy()
    assert _ask_times(policy, 200) == [60, 120, 180]
    # Gone for 10 s, then back weak (seen at home): still waiting out its
    # 10 minutes from the third request.
    _run(policy, [None, None], start=200.0)
    assert _run(policy, [-80] * 60, start=210.0) == []
    times = [t for t in range(510, 1200, 5) if policy.step(float(t), {"phy1-ap0": {MAC: _client(-80)}}, force=False)]
    assert times == [780]


def test_a_refused_request_does_not_count():
    policy = NonStickPolicy()
    for request in _run(policy, [-80] * 40):
        policy.failed(request)
    assert len(_run(policy, [-80] * 14, start=200.0)) == 1


def test_an_old_count_is_forgotten():
    policy = NonStickPolicy()
    assert _ask_times(policy, 200) == [60, 120, 180]
    # Gone for over two hours, then back: asked at the usual pace again.
    later = _run(policy, [None] + [-80] * 40, start=180.0 + 7300.0)
    assert len(later) == 3


def test_one_good_read_resets_the_low_count():
    policy = NonStickPolicy()

    requests = _run(policy, [-60] * 12 + [-80, -80, -60, -80, -80, -60])

    assert requests == []


def test_strong_client_is_left_alone():
    assert _run(NonStickPolicy(), [-65] * 30) == []


def test_clients_without_80211v_are_never_asked():
    assert _run(NonStickPolicy(), [-85] * 30, extended_capabilities=NO_BTM_CAPS) == []


def test_unauthorized_and_wds_clients_are_skipped():
    assert _run(NonStickPolicy(), [-85] * 30, authorized=False) == []
    assert _run(NonStickPolicy(), [-85] * 30, wds=True) == []


def test_missing_signal_is_not_a_low_read():
    assert _run(NonStickPolicy(), [0] * 30) == []


def test_a_client_that_left_and_came_back_settles_again():
    policy = NonStickPolicy()
    _run(policy, [-60] * 20)

    # Gone for one read, then back weak: a new join, so a minute to settle.
    requests = _run(policy, [None] + [-80] * 10, start=100.0)

    assert requests == []


def test_force_disassociation_sets_the_timer_once_then_backs_off():
    policy = NonStickPolicy()

    first = _run(policy, [-80] * 14, force=True)
    assert len(first) == 1 and first[0].disassociate
    assert first[0].payload()["disassociation_imminent"] is True
    assert first[0].payload()["disassociation_timer"] == 100

    # It was disconnected and joined again with nowhere else to go.
    again = _run(policy, [None] + [-80] * 14, start=100.0, force=True)
    assert len(again) == 1 and not again[0].disassociate

    # After the back-off a kick is allowed again.
    later = _run(policy, [None] + [-80] * 14, start=100.0 + KICK_BACKOFF_SECONDS, force=True)
    assert len(later) == 1 and later[0].disassociate


class _Hostapd:
    """Fake runner for ubus list / get_clients / bss_transition_request."""

    def __init__(self, clients=None, request_rc=0):
        self.clients = clients if clients is not None else {"phy1-ap0": {}}
        self.request_rc = request_rc
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if "list" in args:
            return CommandResult(0, "".join(f"hostapd.{name}\n" for name in self.clients))
        if args[-1] == "get_clients":
            iface = args[-2].removeprefix("hostapd.")
            return CommandResult(0, json.dumps({"freq": 5745, "clients": self.clients[iface]}))
        if args[-2] == "bss_transition_request":
            return CommandResult(self.request_rc, "", "Not found" if self.request_rc else "")
        if args[-2] == "bss_mgmt_enable":
            return CommandResult(0)
        return CommandResult(1)

    @property
    def requests(self):
        return [(c[4], json.loads(c[6])) for c in self.calls if c[5:6] == ("bss_transition_request",)]


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_roaming": True, "supports_80211v": True, "has_ubus": True}
    values.update(overrides)
    return PlatformCapabilities(**values)


def _port(tmp_path, runner=None, now=None):
    clock = now if now is not None else [0.0]
    return OpenWrtSoftRoaming(tmp_path / "roaming.json", runner=runner or _Hostapd(), clock=lambda: clock[0])


def test_set_turns_non_stick_on_and_saves_it(tmp_path):
    port = _port(tmp_path)

    result = port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    assert result.applied and result.changed
    assert port.settings == NonStickSettings(enabled=True, force_disassociation=False)
    assert json.loads((tmp_path / "roaming.json").read_text()) == {
        "non_stick": True, "force_disassociation": False}
    # A restart reads it back without a new SET.
    assert _port(tmp_path).settings.enabled


def test_same_settings_again_change_nothing(tmp_path):
    port = _port(tmp_path)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    result = port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    assert result.applied and not result.changed


def test_without_80211v_non_stick_is_accepted_and_not_applied(tmp_path):
    port = _port(tmp_path)

    result = port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps(supports_80211v=False))

    assert result.applied and not result.changed
    assert not port.settings.enabled


def test_force_disassociation_alone_does_nothing(tmp_path):
    port = _port(tmp_path)

    port.reconcile(parse_config_body({"roaming": {**ROAMING_OFF, "forceDisassoc": 1}}), _caps())

    assert not port.settings.enabled


def test_other_keys_leave_the_settings_alone(tmp_path):
    port = _port(tmp_path)

    result = port.reconcile(parse_config_body({"bandSteering": {"mode": 1}}), _caps())

    assert result.applied and not result.changed
    assert not (tmp_path / "roaming.json").exists()


def test_unreadable_state_file_means_off(tmp_path):
    (tmp_path / "roaming.json").write_text("{not json")

    assert _port(tmp_path).settings == NonStickSettings()


def test_poll_does_nothing_while_off(tmp_path):
    runner = _Hostapd({"phy1-ap0": {MAC: _client(-85)}})

    assert _port(tmp_path, runner).poll() == []
    assert runner.calls == []


def test_poll_sends_the_request_to_the_clients_interface(tmp_path):
    runner = _Hostapd({"phy0-ap0": {}, "phy1-ap0": {MAC.upper(): _client(-80)}})
    now = [0.0]
    port = _port(tmp_path, runner, now)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    for second in range(0, 75, 5):
        now[0] = float(second)
        port.poll()

    assert runner.requests == [
        ("hostapd.phy1-ap0", {"addr": MAC, "disassociation_imminent": False, "validity_period": 100})
    ]


def test_failed_request_is_logged_and_polling_goes_on(tmp_path, caplog):
    runner = _Hostapd({"phy1-ap0": {MAC: _client(-80)}}, request_rc=4)
    now = [0.0]
    port = _port(tmp_path, runner, now)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    for second in range(0, 75, 5):
        now[0] = float(second)
        port.poll()

    assert "roam request to" in caplog.text


def test_poll_turns_on_bss_transition_on_every_interface(tmp_path):
    runner = _Hostapd({"phy0-ap0": {}, "phy1-ap0": {}})
    port = _port(tmp_path, runner)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    port.poll()

    enabled = [c[4] for c in runner.calls if c[5:6] == ("bss_mgmt_enable",)]
    assert enabled == ["hostapd.phy0-ap0", "hostapd.phy1-ap0"]
    assert all(json.loads(c[6]) == {"bss_transition": True} for c in runner.calls if c[5:6] == ("bss_mgmt_enable",))


def test_a_refused_kick_does_not_start_the_back_off():
    policy = NonStickPolicy()
    first = _run(policy, [-80] * 14, force=True)

    policy.failed(first[0])
    later = _run(policy, [-80] * 13, start=70.0, force=True)

    assert later and later[0].disassociate


def test_turning_non_stick_off_and_on_starts_the_waits_again(tmp_path):
    runner = _Hostapd({"phy1-ap0": {MAC: _client(-80)}})
    now = [0.0]
    port = _port(tmp_path, runner, now)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())
    for second in range(0, 75, 5):
        now[0] = float(second)
        port.poll()
    assert len(runner.requests) == 1

    port.reconcile(parse_config_body({"roaming": ROAMING_OFF}), _caps())
    now[0] = 100.0
    port.poll()
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())
    for second in range(1300, 1350, 5):  # 50 s: still inside the first minute
        now[0] = float(second)
        port.poll()

    assert len(runner.requests) == 1


def test_interface_list_has_a_timeout(tmp_path):
    runner = _Hostapd()
    port = _port(tmp_path, runner)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), _caps())

    port.poll()

    listed = [c for c in runner.calls if "list" in c]
    assert listed and listed[0][:3] == ("ubus", "-t", "5")


def test_a_roaming_item_without_the_switches_keeps_non_stick(tmp_path):
    # After WLAN Optimization the controller sent a roaming item without the
    # switches (it leaves out empty fields), and Non-Stick went off.
    port = _port(tmp_path)
    port.reconcile(parse_config_body({"roaming": {**NON_STICK, "forceDisassoc": 1}}), _caps())

    result = port.reconcile(parse_config_body({"roaming": {"fullNeighborIntv": 60}}), _caps())

    assert result.applied and not result.changed
    assert port.settings == NonStickSettings(enabled=True, force_disassociation=True)


def test_a_missing_force_disassociation_keeps_its_value(tmp_path):
    port = _port(tmp_path)
    port.reconcile(parse_config_body({"roaming": {**NON_STICK, "forceDisassoc": 1}}), _caps())

    port.reconcile(parse_config_body({"roaming": {"nonStickRoaming": 1}}), _caps())

    assert port.settings.force_disassociation


def test_roaming_keys_the_controller_left_out_are_none():
    roaming = parse_config_body({"roaming": {"nonStickRoaming": 0}}).roaming

    assert roaming.non_stick is False
    assert roaming.ai_roaming is None
    assert roaming.force_disassociation is None
