from __future__ import annotations

import json
import threading

import pytest

from open_omada_device_agent.contexts.clients.domain import ClientReadIncomplete
from open_omada_device_agent.adapters.outbound.openwrt.association_timing import (
    MAX_JOINS,
    PENDING_SECONDS,
    AssociationTimes,
    HostapdEvent,
    InterfaceLabel,
    JoinRecord,
    connection_record_payload,
    event_messages,
    hostapd_event,
)
from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
)
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
)

from fakes import drop_ubus_timeout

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


WALL = 1_700_000_000.0  # epoch seconds at the first event
LABELS = {"phy1-ap0": InterfaceLabel("ExampleNet", 1)}


def _labelled_times() -> tuple[AssociationTimes, _Clock]:
    clock = _Clock()
    start = clock.now
    times = AssociationTimes(
        lambda iface, stop: (), clock=clock, wall_clock=lambda: WALL + clock.now - start
    )
    times.watch([], LABELS)
    return times, clock


def _join(times: AssociationTimes, clock: _Clock, mac: str = MAC) -> None:
    times.handle("phy1-ap0", HostapdEvent("auth", mac))
    clock.now += 0.005
    times.handle("phy1-ap0", HostapdEvent("assoc", mac))
    clock.now += 0.028
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", mac))


def test_hostapd_event_reads_join_events() -> None:
    assert hostapd_event({"auth": {"address": "02:AA:BB:CC:DD:01", "freq": 5745}}) == HostapdEvent(
        "auth", MAC
    )
    assert hostapd_event({"sta-authorized": {"address": MAC, "auth-alg": "open"}}) == HostapdEvent(
        "sta-authorized", MAC
    )
    assert hostapd_event({"beacon-report": {"address": MAC}}) is None
    assert hostapd_event({"auth": {"address": "not-a-mac"}}) is None
    assert hostapd_event(["auth"]) is None


def test_event_messages_reads_probe_sender_only_and_skips_bad_json() -> None:
    lines = [
        '{ "probe": {"address":"02:AA:BB:CC:DD:02","ifname":"phy0-ap0","ht_capabilities":{',
        '{ "probe": {"ifname":"phy0-ap0"} }',
        '{ "auth": { "address": "02:aa:bb:cc:dd:01" } }',
        '{ "assoc": { broken',
        '{ "sta-authorized": { "address": "02:aa:bb:cc:dd:01" } }',
        '{ "link-measurement-report": { "address": "02:aa:bb:cc:dd:01" } }',
    ]
    messages = list(event_messages(lines))
    assert [next(iter(m)) for m in messages] == ["probe", "auth", "sta-authorized"]
    assert hostapd_event(messages[0]) == HostapdEvent("probe", "02:aa:bb:cc:dd:02")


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
        args = drop_ubus_timeout(args)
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
        args = drop_ubus_timeout(args)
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

    with pytest.raises(ClientReadIncomplete):
        OpenWrtHostapdClientTelemetry(_FailingRunner(), times).collect()
    assert times.times() == {MAC: 30}
    times.watch([])


def test_join_record_has_eap_steps() -> None:
    times, clock = _labelled_times()
    _join(times, clock)

    start = int(WALL * 1000)
    assert times.connection_records() == {
        "ssidTbl": [{"index": 0, "ssid": "ExampleNet"}],
        "bssidTbl": [],
        "record": [
            {
                "mac": "02-AA-BB-CC-DD-01",
                "items": [
                    {
                        "ssidIndex": 0,
                        "bssidIndex": 0,
                        "rid": 1,
                        "step": 1,
                        "totalDur": 33,
                        "errItems": [
                            {"errCode": 0x10000001, "t": start, "dur": 0,
                             "srvDelay": 0, "rssi": 0, "srvIp": 0},
                            {"errCode": 0x20000001, "t": start, "dur": 5,
                             "srvDelay": 0, "rssi": 0, "srvIp": 0},
                            {"errCode": 0x50000001, "t": start + 5, "dur": 28,
                             "srvDelay": 0, "rssi": 0, "srvIp": 0},
                        ],
                    }
                ],
            }
        ],
    }


def test_each_join_is_sent_once() -> None:
    times, clock = _labelled_times()
    _join(times, clock)
    assert times.connection_records() is not None
    assert times.connection_records() is None


def test_join_without_auth_event_has_no_auth_step() -> None:
    times, clock = _labelled_times()
    times.handle("phy1-ap0", HostapdEvent("assoc", MAC))
    clock.now += 0.020
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))

    (join,) = times.take_joins()
    assert [item["errCode"] for item in join.err_items()] == [0x20000001, 0x50000001]
    assert (join.association_ms, join.handshake_ms, join.total_ms) == (0, 20, 20)


def test_join_on_unlabelled_interface_gets_time_but_no_record() -> None:
    times, clock = _labelled_times()
    times.handle("phy0-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.010
    times.handle("phy0-ap0", HostapdEvent("sta-authorized", MAC))

    assert times.times() == {MAC: 10}
    assert times.connection_records() is None


def test_unfinished_join_gets_no_record() -> None:
    times, clock = _labelled_times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += PENDING_SECONDS + 1
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))
    assert times.connection_records() is None


def test_records_group_by_client_and_share_ssid_table() -> None:
    joins = [
        JoinRecord(MAC, "ExampleNet", 1, 1000, True, 5, 28),
        JoinRecord(OTHER, "GuestNet", 0, 2000, True, 3, 20),
        JoinRecord(MAC, "ExampleNet", 0, 3000, False, 0, 15),
    ]
    payload = connection_record_payload(joins)

    assert payload["ssidTbl"] == [
        {"index": 0, "ssid": "ExampleNet"},
        {"index": 1, "ssid": "GuestNet"},
    ]
    assert [r["mac"] for r in payload["record"]] == ["02-AA-BB-CC-DD-01", "02-AA-BB-CC-DD-02"]
    assert [i["rid"] for i in payload["record"][0]["items"]] == [1, 0]
    assert payload["record"][1]["items"][0]["ssidIndex"] == 1


def test_waiting_joins_are_capped() -> None:
    times, clock = _labelled_times()
    for n in range(MAX_JOINS + 5):
        _join(times, clock, f"02:aa:bb:cc:{n // 256:02x}:{n % 256:02x}")
    assert len(times.take_joins()) == MAX_JOINS


def test_collector_labels_interfaces_for_records() -> None:
    times, clock = _times()
    OpenWrtHostapdClientTelemetry(_Runner(), times).collect()
    _join(times, clock)

    payload = times.connection_records()
    assert payload["ssidTbl"] == [{"index": 0, "ssid": "ExampleNet"}]
    assert payload["record"][0]["items"][0]["rid"] == 1
    times.watch([])


def _wrong_key_try(times: AssociationTimes, clock: _Clock, mismatches: int = 4) -> None:
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    clock.now += 0.010
    times.handle("phy1-ap0", HostapdEvent("assoc", MAC))
    for _ in range(mismatches):
        clock.now += 1.0
        times.handle("phy1-ap0", HostapdEvent("key-mismatch", MAC))


def test_hostapd_event_reads_failure_and_leave_events() -> None:
    for name in ("key-mismatch", "deauth", "disassoc", "local-deauth"):
        assert hostapd_event({name: {"address": MAC}}) == HostapdEvent(name, MAC)
    lines = ['{ "key-mismatch": { "address": "02:aa:bb:cc:dd:01" } }']
    assert [next(iter(m)) for m in event_messages(lines)] == ["key-mismatch"]


def test_wrong_key_is_reported_when_the_client_tries_again() -> None:
    times, clock = _labelled_times()
    _wrong_key_try(times, clock)
    clock.now += 3.0
    _join(times, clock)

    failed, joined = times.take_joins()
    assert failed.wrong_key and not joined.wrong_key
    assert [item["errCode"] for item in failed.err_items()] == [
        0x10000001,
        0x20000001,
        0x50000072,
    ]
    # From assoc to the last key-mismatch.
    assert (failed.association_ms, failed.handshake_ms) == (10, 4000)
    assert failed.started_ms == int(WALL * 1000)
    # aTime is the successful try only.
    assert times.times() == {MAC: 33}


def test_wrong_key_is_reported_when_hostapd_drops_the_client() -> None:
    times, clock = _labelled_times()
    _wrong_key_try(times, clock, mismatches=1)
    clock.now += 9.0
    times.handle("phy1-ap0", HostapdEvent("local-deauth", MAC))

    (failed,) = times.take_joins()
    assert failed.wrong_key
    assert failed.handshake_ms == 1000
    assert times.times() == {}


def test_wrong_key_is_reported_after_the_attempt_expires() -> None:
    times, clock = _labelled_times()
    _wrong_key_try(times, clock)
    assert times.take_joins() == []
    clock.now += PENDING_SECONDS
    (failed,) = times.take_joins()
    assert failed.wrong_key
    assert times._pending == {}


def test_leaving_before_the_end_is_not_reported() -> None:
    times, clock = _labelled_times()
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    times.handle("phy1-ap0", HostapdEvent("assoc", MAC))
    times.handle("phy1-ap0", HostapdEvent("deauth", MAC))
    clock.now += 0.010
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))

    assert times.take_joins() == []
    assert times._pending == {}


def test_mismatch_without_an_attempt_is_ignored() -> None:
    times, clock = _labelled_times()
    times.handle("phy1-ap0", HostapdEvent("key-mismatch", MAC))
    clock.now += PENDING_SECONDS + 1
    assert times.take_joins() == []


TWO_RADIOS = {
    "phy0-ap0": InterfaceLabel("ExampleNet", 0),
    "phy0-ap1": InterfaceLabel("ExampleGuest", 0),
    "phy1-ap0": InterfaceLabel("ExampleNet", 1),
}
OTHER = "02:aa:bb:cc:dd:02"


def _access_times() -> AssociationTimes:
    times, _ = _times()
    times.watch([], TWO_RADIOS)
    return times


def test_radio_access_counts_probes_auths_and_devices_per_radio() -> None:
    times = _access_times()
    for _ in range(3):
        times.handle("phy0-ap0", HostapdEvent("probe", OTHER))
    times.handle("phy0-ap0", HostapdEvent("probe", MAC))
    times.handle("phy1-ap0", HostapdEvent("probe", MAC))
    times.handle("phy1-ap0", HostapdEvent("auth", MAC))
    times.handle("phy0-ap1", HostapdEvent("auth", OTHER))

    assert times.radio_access() == [
        {"rid": 0, "devNum": 2, "probeReqNum": 4, "authNum": 1},
        {"rid": 1, "devNum": 1, "probeReqNum": 1, "authNum": 1},
    ]


def test_radio_access_starts_again_after_each_read() -> None:
    times = _access_times()
    times.handle("phy0-ap0", HostapdEvent("probe", OTHER))
    times.radio_access()

    assert times.radio_access() == [
        {"rid": 0, "devNum": 0, "probeReqNum": 0, "authNum": 0},
        {"rid": 1, "devNum": 0, "probeReqNum": 0, "authNum": 0},
    ]


def test_radio_access_counts_a_probe_once_per_radio() -> None:
    times = _access_times()
    # hostapd sends a broadcast probe to every SSID of the radio.
    times.handle("phy0-ap0", HostapdEvent("probe", OTHER))
    times.handle("phy0-ap1", HostapdEvent("probe", OTHER))

    assert times.radio_access()[0]["probeReqNum"] == 1


def test_radio_access_devices_leave_out_connected_clients() -> None:
    times = _access_times()
    times.retain([MAC])
    times.handle("phy0-ap0", HostapdEvent("probe", MAC))
    times.handle("phy0-ap0", HostapdEvent("probe", OTHER))

    assert times.radio_access()[0] == {"rid": 0, "devNum": 1, "probeReqNum": 2, "authNum": 0}


def test_radio_access_ignores_unlabelled_interfaces() -> None:
    times = _access_times()
    times.handle("phy2-ap0", HostapdEvent("probe", OTHER))
    times.handle("phy2-ap0", HostapdEvent("auth", OTHER))

    assert all(item["probeReqNum"] == item["authNum"] == 0 for item in times.radio_access())


def test_radio_access_is_none_before_the_first_watch() -> None:
    times, _ = _times()
    assert times.radio_access() is None


def test_probe_does_not_start_a_join() -> None:
    times, clock = _labelled_times()
    times.handle("phy1-ap0", HostapdEvent("probe", MAC))
    clock.now += 0.010
    times.handle("phy1-ap0", HostapdEvent("sta-authorized", MAC))

    assert times.times() == {}


TARGET = "02:aa:bb:cc:dd:10"


def _answer(times: AssociationTimes, iface: str, mac: str, status: object, target: str | None = None) -> None:
    body: dict[str, object] = {"address": mac, "status-code": status}
    if target is not None:
        body["target-bssid"] = target
    event = hostapd_event({"bss-transition-response": body})
    assert event is not None
    times.handle(iface, event)


def test_event_messages_reads_roam_answers() -> None:
    line = (
        '{ "bss-transition-response": {"address":"02:aa:bb:cc:dd:01","dialog-token":true,'
        '"status-code":true,"bss-termination-delay":false,"candidate-list":"DD07506F9A16070104"} }'
    )
    (message,) = event_messages([line])
    assert hostapd_event(message) == HostapdEvent(
        "bss-transition-response", MAC, accepted=False, target=None
    )


def test_roam_answers_become_roam_records() -> None:
    times, clock = _labelled_times()
    _answer(times, "phy1-ap0", MAC, False, TARGET.upper())
    clock.now += 2.0
    _answer(times, "phy1-ap0", MAC, True)
    _answer(times, "phy1-ap0", OTHER, 7)

    assert times.roam_records() == [
        {
            "mac": "02-AA-BB-CC-DD-01",
            "succCnt": 1,
            "failCnt": 1,
            "items": [{"tBSSID": "02-AA-BB-CC-DD-10", "rid": 1, "t": int(WALL * 1000)}],
        },
        {"mac": "02-AA-BB-CC-DD-02", "succCnt": 0, "failCnt": 1, "items": []},
    ]
    assert times.roam_records() is None


def test_accepted_answer_without_target_counts_without_item() -> None:
    times, _ = _labelled_times()
    _answer(times, "phy1-ap0", MAC, 0)

    assert times.roam_records() == [
        {"mac": "02-AA-BB-CC-DD-01", "succCnt": 1, "failCnt": 0, "items": []}
    ]


def test_roam_answers_on_unlabelled_interfaces_or_without_status_are_ignored() -> None:
    times, _ = _labelled_times()
    _answer(times, "phy9-ap0", MAC, False)

    assert hostapd_event({"bss-transition-response": {"address": MAC}}) is None
    assert times.roam_records() is None


def test_roam_records_are_capped() -> None:
    from open_omada_device_agent.adapters.outbound.openwrt import roam_records

    times, _ = _labelled_times()
    for n in range(roam_records.MAX_CLIENTS + 5):
        _answer(times, "phy1-ap0", f"02:aa:bb:cc:{n // 256:02x}:{n % 256:02x}", False, TARGET)
    for _ in range(roam_records.MAX_ITEMS + 5):
        _answer(times, "phy1-ap0", "02:aa:bb:cc:00:00", False, TARGET)

    records = times.roam_records()
    assert len(records) == roam_records.MAX_CLIENTS
    assert len(records[0]["items"]) == roam_records.MAX_ITEMS
    assert records[0]["succCnt"] == roam_records.MAX_ITEMS + 6
