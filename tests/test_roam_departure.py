"""A client that accepted a Non-Stick roam request is removed once it goes quiet."""
import json
import threading

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.bss_transition_watch import (
    AcceptedRoam,
    BssTransitionWatch,
    accepted_roam,
    json_messages,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.soft_roaming import (
    LEAVE_CHECK_SECONDS,
    OpenWrtSoftRoaming,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"
TARGET = "02:aa:bb:cc:dd:99"
BTM_CAPS = [5, 0, 74, 2, 1, 64, 0, 64, 0, 33, 16]
NON_STICK = {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
             "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 1}


def _accept(mac=MAC, status=0, target=TARGET):
    body = {"address": mac, "dialog-token": 1, "status-code": status, "bss-termination-delay": 0}
    if target:
        body["target-bssid"] = target
    return {"bss-transition-response": body}


def test_only_an_accepting_answer_counts():
    assert accepted_roam("phy1-ap0", _accept()) == AcceptedRoam("phy1-ap0", MAC, TARGET)
    assert accepted_roam("phy1-ap0", _accept(target=None)) == AcceptedRoam("phy1-ap0", MAC, None)
    # Status 7: no suitable candidate; the client stays.
    assert accepted_roam("phy1-ap0", _accept(status=7)) is None
    # As ubus prints it: false is an accept, true is not.
    assert accepted_roam("phy1-ap0", _accept(status=False)) == AcceptedRoam("phy1-ap0", MAC, TARGET)
    assert accepted_roam("phy1-ap0", _accept(status=True)) is None
    assert accepted_roam("phy1-ap0", _accept(mac="not-a-mac")) is None
    assert accepted_roam("phy1-ap0", {"bss-transition-query": {"address": MAC}}) is None
    assert accepted_roam("phy1-ap0", ["x"]) is None


def test_only_roam_answers_are_parsed_and_a_bad_line_is_skipped():
    lines = [
        '{ "probe": {"address": "02:aa:bb:cc:dd:03"} }\n',
        '{ "bss-transition-response": {"address": "02:aa:bb:cc:dd:01", "status-code": 0} }\n',
        '{ "bss-transition-response": {"address": \n',
        "\n",
        '{ "bss-transition-response": {"address": "02:aa:bb:cc:dd:02", "status-code": 0} }\n',
    ]

    messages = list(json_messages(lines))

    assert [m["bss-transition-response"]["address"] for m in messages] == [MAC, OTHER]


def test_a_run_that_ends_early_waits_before_subscribing_again():
    runs = []
    slept = []
    clock = [0.0]

    def lines(iface, stop):
        runs.append(iface)
        if len(runs) == 1:
            return []  # no hostapd object yet: ubus exits at once
        clock[0] += 60.0  # a full bounded run
        if len(runs) == 3:
            stop.set()
        return []

    watch = BssTransitionWatch(lines, sleep=slept.append, clock=lambda: clock[0])
    watch._run("phy1-ap0", threading.Event())

    assert runs == ["phy1-ap0"] * 3
    assert slept == [5.0]


def test_watch_collects_answers_per_interface_and_stops_removed_interfaces():
    stopped = {}
    done = threading.Event()

    def lines(iface, stop):
        stopped[iface] = stop
        if iface == "phy1-ap0":
            yield json.dumps(_accept()) + "\n"
            done.set()
        stop.wait(5)

    watch = BssTransitionWatch(lines, sleep=lambda _s: None)
    watch.watch(["phy0-ap0", "phy1-ap0"])
    assert done.wait(5)
    for _ in range(100):
        if watch._accepted:  # the thread appends right after yielding
            break
        threading.Event().wait(0.01)

    assert watch.take() == [AcceptedRoam("phy1-ap0", MAC, TARGET)]
    assert watch.take() == []

    watch.watch(["phy1-ap0"])
    assert stopped["phy0-ap0"].is_set()
    assert not stopped["phy1-ap0"].is_set()
    watch.watch(())
    assert stopped["phy1-ap0"].is_set()


class _Hostapd:
    def __init__(self, clients):
        self.clients = clients
        self.calls = []
        self.del_rc = 0

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if "list" in args:
            return CommandResult(0, "".join(f"hostapd.{name}\n" for name in self.clients))
        if args[-1] == "get_clients":
            iface = args[-2].removeprefix("hostapd.")
            return CommandResult(0, json.dumps({"clients": self.clients[iface]}))
        if args[-2] == "del_client":
            if self.del_rc == 0:
                iface = args[-3].removeprefix("hostapd.")
                self.clients[iface].pop(json.loads(args[-1])["addr"], None)
            return CommandResult(self.del_rc, "", "Not found" if self.del_rc else "")
        return CommandResult(0)

    @property
    def removals(self):
        return [(c[4], json.loads(c[6])) for c in self.calls if c[5:6] == ("del_client",)]

    @property
    def requests(self):
        return [c for c in self.calls if c[5:6] == ("bss_transition_request",)]


class _Watch:
    def __init__(self):
        self.pending = []
        self.watched = None

    def watch(self, ifaces):
        self.watched = list(ifaces)

    def take(self):
        taken, self.pending = self.pending, []
        return taken


def _client(rx, signal=-80):
    return {"authorized": True, "wds": False, "signal": signal,
            "extended_capabilities": BTM_CAPS, "packets": {"rx": rx, "tx": 10}}


def _setup(tmp_path, clients):
    hostapd = _Hostapd({"phy1-ap0": clients})
    watch = _Watch()
    clock = [0.0]
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=hostapd, clock=lambda: clock[0], watch=watch
    )
    caps = PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), caps)
    return port, hostapd, watch, clock


def test_quiet_client_that_accepted_is_removed_and_not_asked_again(tmp_path):
    port, hostapd, watch, clock = _setup(tmp_path, {MAC: _client(rx=100)})
    port.poll()
    assert watch.watched == ["phy1-ap0"]

    watch.pending.append(AcceptedRoam("phy1-ap0", MAC, TARGET))
    clock[0] = 5.0
    port.poll()  # first read after the answer: counter noted, nothing removed
    assert hostapd.removals == []

    clock[0] = 10.0
    port.poll()  # no frame from the client for a whole read: it left

    assert hostapd.removals == [
        ("hostapd.phy1-ap0", {"addr": MAC, "reason": 12, "deauth": False, "ban_time": 0})
    ]
    assert MAC not in hostapd.clients["phy1-ap0"]
    # Later reads do not ask it to roam again.
    for i in range(20):
        clock[0] = 15.0 + 5 * i
        port.poll()
    assert hostapd.requests == []


def test_client_that_keeps_sending_is_left_alone(tmp_path):
    port, hostapd, watch, clock = _setup(tmp_path, {MAC: _client(rx=100, signal=-60)})
    watch.pending.append(AcceptedRoam("phy1-ap0", MAC, TARGET))

    for i in range(int(LEAVE_CHECK_SECONDS / 5) + 4):
        clock[0] = 5.0 * i
        hostapd.clients["phy1-ap0"][MAC]["packets"]["rx"] += 3
        port.poll()
    # After the check window, a quiet spell no longer counts.
    for i in range(3):
        clock[0] += 5.0
        port.poll()

    assert hostapd.removals == []
    assert MAC in hostapd.clients["phy1-ap0"]


def test_client_already_gone_needs_no_removal(tmp_path):
    port, hostapd, watch, clock = _setup(tmp_path, {OTHER: _client(rx=5, signal=-50)})
    watch.pending.append(AcceptedRoam("phy1-ap0", MAC, TARGET))

    for i in range(3):
        clock[0] = 5.0 * i
        port.poll()

    assert hostapd.removals == []


def test_failed_removal_is_logged_and_not_retried(tmp_path):
    port, hostapd, watch, clock = _setup(tmp_path, {MAC: _client(rx=100, signal=-60)})
    hostapd.del_rc = 1
    watch.pending.append(AcceptedRoam("phy1-ap0", MAC, TARGET))

    for i in range(5):
        clock[0] = 5.0 * i
        port.poll()

    assert len(hostapd.removals) == 1


def test_turning_non_stick_off_stops_watching(tmp_path):
    port, hostapd, watch, clock = _setup(tmp_path, {MAC: _client(rx=100)})
    port.poll()
    caps = PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True)
    port.reconcile(parse_config_body({"roaming": {**NON_STICK, "nonStickRoaming": 0}}), caps)

    port.poll()

    assert watch.watched == []


def test_an_accepted_roam_resets_the_unanswered_count(tmp_path):
    from open_omada_device_agent.adapters.outbound.openwrt.soft_roaming import NonStickPolicy

    policy = NonStickPolicy()
    hostapd = _Hostapd({"phy1-ap0": {MAC: _client(rx=100)}})
    watch = _Watch()
    clock = [0.0]
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=hostapd, clock=lambda: clock[0], watch=watch, policy=policy
    )
    caps = PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True)
    port.reconcile(parse_config_body({"roaming": NON_STICK}), caps)
    for i in range(40):  # 0 to 195 s: three requests, then the 10-minute wait
        clock[0] = 5.0 * i
        hostapd.clients["phy1-ap0"][MAC]["packets"]["rx"] += 1
        port.poll()
    assert len(hostapd.requests) == 3
    assert MAC in policy._unanswered

    watch.pending.append(AcceptedRoam("phy1-ap0", MAC, TARGET))
    clock[0] = 200.0
    port.poll()

    assert MAC not in policy._unanswered


def _report(bssid, channel, preference):
    body = bytes.fromhex(bssid.replace(":", "")) + bytes(4) + bytes((128, channel, 9, 3, 1, preference))
    return body


def test_a_refusal_is_described_with_the_clients_own_candidates():
    from open_omada_device_agent.adapters.outbound.openwrt.bss_transition_watch import refused_roam

    element = _report("02:aa:bb:cc:dd:51", 36, 255)
    answer = _accept(status=6, target=None)
    answer["bss-transition-response"]["candidate-list"] = (bytes((52, len(element))) + element).hex()

    assert refused_roam(answer) == (
        f"{MAC} refused, has its own candidate list (status 6); its candidates: 02:aa:bb:cc:dd:51 ch36 pref 255"
    )
    assert refused_roam(_accept(status=7, target=None)) == f"{MAC} refused, no suitable candidate (status 7)"
    assert refused_roam(_accept()) is None
    # ubus prints the 8-bit status as a boolean: only "not 0" is known.
    assert refused_roam(_accept(status=True, target=None)) == f"{MAC} refused"
    assert refused_roam(_accept(status=False)) is None
    # A bad list is left out, not fatal.
    answer["bss-transition-response"]["candidate-list"] = "zz"
    assert refused_roam(answer) == f"{MAC} refused, has its own candidate list (status 6)"


def test_the_request_log_names_the_candidates_sent():
    from open_omada_device_agent.adapters.outbound.openwrt.non_stick_candidates import describe_candidates

    assert describe_candidates([_report("02:aa:bb:cc:dd:52", 149, 254).hex(), "zz"]) == "02:aa:bb:cc:dd:52 ch149 pref 254"
