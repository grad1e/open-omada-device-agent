"""Candidate APs sent with Non-Stick roam requests."""
import json

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.non_stick_candidates import (
    NonStickCandidates,
    candidates_for_ssid,
    neighbor_report_hex,
    operating_class,
)
from open_omada_device_agent.adapters.outbound.openwrt.rogue_ap_scan import (
    PM_11AC,
    PM_11AXG,
    PM_11B,
    PM_11NG,
    NeighbourAp,
)
from open_omada_device_agent.adapters.outbound.openwrt.soft_roaming import (
    OpenWrtSoftRoaming,
    RoamRequest,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

MAC = "02:aa:bb:cc:dd:01"
BTM_CAPS = [5, 0, 74, 2, 1, 64, 0, 64, 0, 33, 16]
SSID = "ExampleNet"


def _ap(bssid, signal, *, ssid=SSID, band=RadioBand.FIVE_G, channel=36, phy=PM_11AC):
    return NeighbourAp(
        bssid=bssid, ssid=ssid, band=band, channel=channel, security=10,
        beacon_interval=100, signal=signal, phy_mode=phy,
    )


def test_operating_classes_for_20_mhz_channels():
    assert operating_class(RadioBand.TWO_G, 1) == 81
    assert operating_class(RadioBand.TWO_G, 13) == 81
    assert operating_class(RadioBand.TWO_G, 14) == 82
    assert operating_class(RadioBand.FIVE_G, 36) == 115
    assert operating_class(RadioBand.FIVE_G, 64) == 118
    assert operating_class(RadioBand.FIVE_G2, 100) == 121
    assert operating_class(RadioBand.FIVE_G, 149) == 124
    assert operating_class(RadioBand.FIVE_G, 165) == 125
    assert operating_class(RadioBand.SIX_G, 37) == 131
    assert operating_class(RadioBand.FIVE_G, 7) is None
    assert operating_class(RadioBand.TWO_G, 36) is None


def test_neighbor_report_body_for_a_vht_ap():
    report = neighbor_report_hex(_ap("02:aa:bb:cc:dd:02", -50), 255)

    # BSSID, BSSID info (reachable, security, HT, VHT) little-endian,
    # op class 115, channel 36, PHY VHT, candidate preference 255.
    assert report == "02aabbccdd02" + "07180000" + "732409" + "0301ff"


def test_neighbor_report_body_on_2_4_ghz():
    ht = neighbor_report_hex(_ap("02:aa:bb:cc:dd:03", -50, band=RadioBand.TWO_G, channel=6, phy=PM_11NG), 200)
    he = neighbor_report_hex(_ap("02:aa:bb:cc:dd:03", -50, band=RadioBand.TWO_G, channel=6, phy=PM_11AXG), 1)
    b = neighbor_report_hex(_ap("02:aa:bb:cc:dd:03", -50, band=RadioBand.TWO_G, channel=1, phy=PM_11B), 9)

    assert ht == "02aabbccdd03" + "07080000" + "510607" + "0301c8"
    assert he == "02aabbccdd03" + "07480000" + "51060e" + "030101"
    assert b == "02aabbccdd03" + "07000000" + "510105" + "030109"


def test_no_report_for_an_unknown_channel():
    assert neighbor_report_hex(_ap("02:aa:bb:cc:dd:02", -50, channel=7), 255) is None


def test_candidates_are_same_ssid_strongest_first_at_most_four():
    neighbours = [
        _ap("02:aa:bb:cc:dd:02", -70),
        _ap("02:aa:bb:cc:dd:03", -40),
        _ap("02:aa:bb:cc:dd:04", -30, ssid="OtherNet"),
        _ap("02:aa:bb:cc:dd:05", None),
        _ap("02:aa:bb:cc:dd:06", -55),
        _ap("02:aa:bb:cc:dd:07", -60),
        _ap("02:aa:bb:cc:dd:08", -80),
        _ap("02:aa:bb:cc:dd:09", -45, channel=7),  # no operating class: skipped
    ]

    reports = candidates_for_ssid(neighbours, SSID)

    assert [r[:12] for r in reports] == ["02aabbccdd03", "02aabbccdd06", "02aabbccdd07", "02aabbccdd02"]
    assert [r[-2:] for r in reports] == ["ff", "fe", "fd", "fc"]


def test_no_candidates_without_an_ssid():
    assert candidates_for_ssid([_ap("02:aa:bb:cc:dd:02", -50)], "") == ()


class _Scans:
    def __init__(self, results):
        self.results = results
        self.count = 0

    def __call__(self):
        self.count += 1
        return self.results


def test_first_ask_starts_a_scan_and_later_asks_use_it():
    scans = _Scans([_ap("02:aa:bb:cc:dd:02", -50)])
    threads = []
    now = [0.0]
    cache = NonStickCandidates(scans, clock=lambda: now[0], start_thread=threads.append)

    assert cache.for_ssid(SSID) == ()  # scan started, nothing known yet
    assert cache.for_ssid(SSID) == ()  # no second scan while one runs
    assert len(threads) == 1
    threads.pop()()

    assert len(cache.for_ssid(SSID)) == 1
    assert threads == []


def test_scan_is_repeated_only_after_ten_minutes():
    scans = _Scans([_ap("02:aa:bb:cc:dd:02", -50)])
    now = [0.0]
    cache = NonStickCandidates(scans, clock=lambda: now[0], start_thread=lambda run: run())

    cache.for_ssid(SSID)
    now[0] = 599.0
    cache.for_ssid(SSID)
    assert scans.count == 1

    now[0] = 600.0
    cache.for_ssid(SSID)
    assert scans.count == 2


def test_empty_scan_is_retried_after_two_minutes():
    scans = _Scans([])
    now = [0.0]
    cache = NonStickCandidates(scans, clock=lambda: now[0], start_thread=lambda run: run())

    cache.for_ssid(SSID)
    now[0] = 119.0
    cache.for_ssid(SSID)
    assert scans.count == 1

    now[0] = 120.0
    cache.for_ssid(SSID)
    assert scans.count == 2


def test_clients_band_comes_first_then_signal():
    neighbours = [
        _ap("02:aa:bb:cc:dd:02", -45, band=RadioBand.TWO_G, channel=6, phy=PM_11NG),
        _ap("02:aa:bb:cc:dd:03", -65),
        _ap("02:aa:bb:cc:dd:04", -60, band=RadioBand.FIVE_G2, channel=100),
    ]

    on_5g = candidates_for_ssid(neighbours, SSID, RadioBand.FIVE_G)
    on_2g = candidates_for_ssid(neighbours, SSID, RadioBand.TWO_G)
    unknown = candidates_for_ssid(neighbours, SSID)

    assert [r[:12] for r in on_5g] == ["02aabbccdd04", "02aabbccdd03", "02aabbccdd02"]
    assert [r[:12] for r in on_2g] == ["02aabbccdd02", "02aabbccdd04", "02aabbccdd03"]
    assert [r[:12] for r in unknown] == ["02aabbccdd02", "02aabbccdd04", "02aabbccdd03"]


def test_failed_scan_gives_no_candidates_and_waits():
    def broken():
        raise OSError("busy")

    now = [0.0]
    cache = NonStickCandidates(broken, clock=lambda: now[0], start_thread=lambda run: run())

    assert cache.for_ssid(SSID) == ()
    assert cache._running is False
    assert cache._scanned_at == 0.0


def test_payload_carries_neighbors_only_when_there_are_some():
    plain = RoamRequest("phy1-ap0", MAC, -80, False)
    with_candidates = RoamRequest("phy1-ap0", MAC, -80, False, ("aa", "bb"))

    assert "neighbors" not in plain.payload()
    assert "abridged" not in plain.payload()
    assert with_candidates.payload()["neighbors"] == ["aa", "bb"]
    assert with_candidates.payload()["abridged"] is True


class _Hostapd:
    def __init__(self, ssid=SSID, signal=-80):
        self.ssid = ssid
        self.signal = signal
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if "list" in args:
            return CommandResult(0, "hostapd.phy1-ap0\n")
        if args[-1] == "get_clients":
            client = {"authorized": True, "wds": False, "signal": self.signal, "extended_capabilities": BTM_CAPS}
            return CommandResult(0, json.dumps({"clients": {MAC: client}}))
        if args[-1] == "get_status":
            return CommandResult(0, json.dumps({"ssid": self.ssid, "freq": 5180, "channel": 36}))
        if args[-2] in ("bss_transition_request", "bss_mgmt_enable"):
            return CommandResult(0)
        return CommandResult(1)

    @property
    def requests(self):
        return [json.loads(c[6]) for c in self.calls if c[5:6] == ("bss_transition_request",)]


def _run_port(tmp_path, runner, candidates):
    now = [0.0]
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=runner, clock=lambda: now[0], candidates=candidates
    )
    port.reconcile(
        parse_config_body({"roaming": {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
                                       "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 1}}),
        PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True),
    )
    for second in range(0, 75, 5):
        now[0] = float(second)
        port.poll()


def test_roam_request_lists_same_ssid_candidates(tmp_path, caplog):
    caplog.set_level("INFO")
    runner = _Hostapd()
    scans = _Scans([
        _ap("02:aa:bb:cc:dd:02", -60),
        _ap("02:aa:bb:cc:dd:03", -50, ssid="OtherNet"),
        _ap("02:aa:bb:cc:dd:04", -40, band=RadioBand.TWO_G, channel=6, phy=PM_11NG),
    ])
    cache = NonStickCandidates(scans, start_thread=lambda run: run())

    _run_port(tmp_path, runner, cache)

    assert len(runner.requests) == 1
    # The interface is on 5180 MHz, so the 5 GHz AP comes before the stronger 2.4 GHz one.
    assert runner.requests[0]["neighbors"] == [
        "02aabbccdd02" + "07180000" + "732409" + "0301ff",
        "02aabbccdd04" + "07080000" + "510607" + "0301fe",
    ]
    assert "2 candidate(s)" in caplog.text


def test_no_get_status_or_scan_while_no_client_is_asked(tmp_path):
    runner = _Hostapd()
    scans = _Scans([])
    now = [0.0]
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=runner, clock=lambda: now[0],
        candidates=NonStickCandidates(scans, start_thread=lambda run: run()),
    )

    port.poll()  # Non-Stick off

    assert scans.count == 0
    assert not any(c[-1] == "get_status" for c in runner.calls)


def test_without_a_scanner_requests_have_no_candidates(tmp_path):
    runner = _Hostapd()

    _run_port(tmp_path, runner, None)

    assert len(runner.requests) == 1
    assert "neighbors" not in runner.requests[0]
    assert not any(c[-1] == "get_status" for c in runner.calls)


def test_weak_client_starts_the_scan_before_it_is_asked(tmp_path):
    runner = _Hostapd()
    threads = []
    scans = _Scans([_ap("02:aa:bb:cc:dd:02", -60)])
    now = [0.0]
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=runner, clock=lambda: now[0],
        candidates=NonStickCandidates(scans, clock=lambda: now[0], start_thread=threads.append),
    )
    port.reconcile(
        parse_config_body({"roaming": {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
                                       "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 1}}),
        PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True),
    )

    port.poll()  # first weak read: the scan starts in its own thread
    assert len(threads) == 1
    threads.pop()()  # the scan finishes while the client settles

    for second in range(5, 75, 5):
        now[0] = float(second)
        port.poll()

    assert len(runner.requests) == 1
    assert len(runner.requests[0]["neighbors"]) == 1
    assert threads == []


def test_strong_clients_start_no_scan(tmp_path):
    runner = _Hostapd()
    runner.signal = -50
    scans = _Scans([])
    port = OpenWrtSoftRoaming(
        tmp_path / "roaming.json", runner=runner,
        candidates=NonStickCandidates(scans, start_thread=lambda run: run()),
    )
    port.reconcile(
        parse_config_body({"roaming": {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
                                       "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 1}}),
        PlatformCapabilities(platform="openwrt", supports_roaming=True, supports_80211v=True, has_ubus=True),
    )

    port.poll()

    assert scans.count == 0
