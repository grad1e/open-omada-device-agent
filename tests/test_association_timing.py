from __future__ import annotations

import json
import threading

from open_omada_device_agent.adapters.outbound.openwrt.association_timing import (
    PENDING_SECONDS,
    AssociationTimes,
    HostapdEvent,
    event_messages,
    hostapd_event,
)
from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
)
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
)

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _times() -> tuple[AssociationTimes, _Clock]:
    clock = _Clock()
    return AssociationTimes(lambda iface, stop: (), clock=clock), clock


def test_hostapd_event_reads_join_events() -> None:
    assert hostapd_event({"auth": {"address": "02:AA:BB:CC:DD:01", "freq": 5745}}) == HostapdEvent(
        "auth", MAC
    )
    assert hostapd_event({"sta-authorized": {"address": MAC, "auth-alg": "open"}}) == HostapdEvent(
        "sta-authorized", MAC
    )
    assert hostapd_event({"probe": {"address": MAC}}) is None
    assert hostapd_event({"auth": {"address": "not-a-mac"}}) is None
    assert hostapd_event(["auth"]) is None


def test_event_messages_skips_probes_and_bad_json() -> None:
    lines = [
        '{ "probe": { "address": "02:aa:bb:cc:dd:01" } }',
        '{ "auth": { "address": "02:aa:bb:cc:dd:01" } }',
        '{ "assoc": { broken',
        '{ "sta-authorized": { "address": "02:aa:bb:cc:dd:01" } }',
    ]
    assert [next(iter(m)) for m in event_messages(lines)] == ["auth", "sta-authorized"]


def test_time_runs_from_first_auth_to_authorized() -> None:
    times, clock = _times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.010
    times.handle("phy1-ap0", HostapdEvent("assoc", MAC))
    clock.now += 0.035
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    assert times.times() == {MAC: 45}


def test_authorized_without_a_start_is_ignored() -> None:
    times, _ = _times()
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    assert times.times() == {}


def test_old_attempt_is_dropped() -> None:
    times, clock = _times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += PENDING_SECONDS + 5
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.020
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    assert times.times() == {MAC: 20}


def test_events_on_another_interface_do_not_mix() -> None:
    times, clock = _times()
    times.handle("phy0-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.050
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    assert times.times() == {}


def test_retain_forgets_clients_that_left() -> None:
    times, clock = _times()
    for mac in (MAC, OTHER):
        times.handle("phy1-ap0", HostapdEvent("auth", mac))
        clock.now += 0.010
        times.handle("phy1-ap0", HostapdEvent("sta-authorized", mac))
    times.retain([OTHER])
    assert times.times() == {OTHER: 10}


def test_watcher_thread_feeds_events() -> None:
    done = threading.Event()

    def lines(iface: str, stop: threading.Event):
        yield '{ "auth": { "address": "02:aa:bb:cc:dd:01" } }'
        yield '{ "sta-authorized": { "address": "02:aa:bb:cc:dd:01" } }'
        done.set()
        stop.wait(5)

    times = AssociationTimes(lines, sleep=lambda s: None)
    times.watch(["phy1-ap0"])
    assert done.wait(5)
    times.watch([])
    assert MAC in times.times()


class _Runner:
    def run(self, args, **_kwargs):
        class Result:
            returncode = 0
            stdout = ""

        result = Result()
        if args[:3] == ["ubus", "call", "network.wireless"]:
            result.stdout = json.dumps(
                {
                    "radio1": {
                        "config": {"band": "5g", "channel": "149"},
                        "interfaces": [
                            {"ifname": "phy1-ap0", "config": {"ssid": "ExampleNet", "mode": "ap"}}
                        ],
                    }
                }
            )
        elif args[:2] == ["ubus", "call"] and args[3] == "get_clients":
            result.stdout = json.dumps(
                {"freq": 5745, "clients": {MAC: {"authorized": True, "assoc": True, "signal": -50}}}
            )
        else:
            result.returncode = 1
        return result


def test_collector_sends_measured_time_as_atime() -> None:
    times, clock = _times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.030
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    times.handle("phy1-ap0", HostapdEvent("auth", OTHER))
    clock.now += 0.030
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", OTHER))

    clients = OpenWrtHostapdClientTelemetry(_Runner(), times).collect()

    assert [c.association_time for c in clients] == [30]
    assert client_stats_payload(clients)[0]["aTime"] == 30
    # OTHER is not connected, so its time is forgotten.
    assert times.times() == {MAC: 30}
    times.watch([])


def test_collector_without_times_sends_no_atime() -> None:
    clients = OpenWrtHostapdClientTelemetry(_Runner()).collect()
    assert "aTime" not in client_stats_payload(clients)[0]


def test_unfinished_attempts_from_other_clients_are_cleared() -> None:
    times, clock = _times()
    times.handle("phy1-ap0", HostapdEvent("auth", OTHER))  # never finishes
    clock.now += PENDING_SECONDS + 1
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    assert list(times._pending) == [("phy1-ap0", MAC)]


class _FailingRunner(_Runner):
    def run(self, args, **kwargs):
        result = super().run(args, **kwargs)
        if args[:2] == ["ubus", "call"] and args[3] == "get_clients":
            result.returncode = 1
            result.stdout = ""
        return result


def test_failed_read_keeps_join_times() -> None:
    times, clock = _times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.030
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))

    assert OpenWrtHostapdClientTelemetry(_FailingRunner(), times).collect() == ()
    assert times.times() == {MAC: 30}
    times.watch([])
