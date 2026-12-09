"""RF scan: SET rfScan answered with one SET_NOTIFY for all radios."""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.rf_scan import (
    OpenWrtRfScan,
    blocks,
    histogram_bucket,
    interference,
    max_width_mhz,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand

OWN_2G = "02:aa:bb:cc:dd:10"
OWN_5G = "02:aa:bb:cc:dd:11"

IW_DEV = f"""phy#1
\tInterface phy1-ap0
\t\taddr {OWN_5G}
\t\ttype AP
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
phy#0
\tInterface phy0-ap0
\t\taddr {OWN_2G}
\t\ttype AP
\t\tchannel 1 (2412 MHz), width: 20 MHz, center1: 2412 MHz
"""

INFO_2G = "Interface phy0-ap0\n\twiphy 0\n\tchannel 1 (2412 MHz), width: 20 MHz, center1: 2412 MHz\n"
INFO_5G = "Interface phy1-ap0\n\twiphy 1\n\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n"


def _survey(frequencies, active, busy):
    return "".join(
        f"Survey data from x\n\tfrequency:\t\t\t{freq} MHz\n\tnoise:\t\t\t\t-95 dBm\n"
        f"\tchannel active time:\t\t{active} ms\n\tchannel busy time:\t\t{busy} ms\n"
        for freq in frequencies
    )


def _bss(mac, freq, signal, channel):
    return (
        f"BSS {mac}(on x)\n\tfreq: {freq}.0\n\tsignal: {signal}.00 dBm\n\tSSID: example\n"
        f"\tHT operation:\n\t\t * primary channel: {channel}\n"
    )


FREQ_2G = [2412 + 5 * i for i in range(11)]
FREQ_5G = [5180, 5200, 5220, 5240, 5745, 5765, 5785, 5805, 5825]
SCAN_2G = _bss("02:aa:bb:cc:dd:21", 2412, -39, 1) + _bss(OWN_2G, 2412, -20, 1) + _bss("02:aa:bb:cc:dd:22", 2437, -75, 6)
SCAN_5G = _bss("02:aa:bb:cc:dd:31", 5200, -69, 40) + _bss("02:aa:bb:cc:dd:32", 5220, -73, 44)


class Runner:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def run(self, args):
        self.calls.append(tuple(args))
        for prefix, results in self.responses.items():
            if tuple(args[: len(prefix)]) == prefix:
                result = results.pop(0) if isinstance(results, list) else results
                return result if isinstance(result, CommandResult) else CommandResult(0, result)
        return CommandResult(1, "", "unexpected")


def _runner(scan_5g=SCAN_5G):
    return Runner(
        {
            ("iw", "dev", "phy0-ap0", "survey", "dump"): [_survey(FREQ_2G, 100, 10), _survey(FREQ_2G, 200, 30)],
            ("iw", "dev", "phy1-ap0", "survey", "dump"): [_survey(FREQ_5G, 100, 0), _survey(FREQ_5G, 200, 50)],
            ("iw", "dev", "phy0-ap0", "scan"): SCAN_2G,
            ("iw", "dev", "phy1-ap0", "scan"): scan_5g,
            ("iw", "dev", "phy0-ap0", "info"): INFO_2G,
            ("iw", "dev", "phy1-ap0", "info"): INFO_5G,
            ("iw", "phy", "phy0", "info"): "Wiphy phy0\n",
            ("iw", "phy", "phy1", "info"): "Wiphy phy1\n\t\tSupported Channel Width: neither 160 nor 80+80\n",
            ("iw", "dev"): IW_DEV,
        }
    )


CAPS = PlatformCapabilities(platform="openwrt", supports_rf_scan=True)


def _scan(runner, body=None):
    sent = []
    adapter = OpenWrtRfScan(lambda sub, content: sent.append((sub, content)), runner, start_thread=lambda target: target(), sleep=lambda _: None)
    update = parse_config_body(body or {"rfScan": {"cmdId": 1, "startScan": 1}})
    result = adapter.reconcile(update, CAPS)
    return result, sent


def test_mapper_reads_rf_scan():
    update = parse_config_body({"rfScan": {"cmdId": 4, "startScan": 1, "radioIdList": [1]}})
    assert update.rf_scan.cmd_id == 4 and update.rf_scan.start and update.rf_scan.radio_ids == (1,)


def test_scan_sends_one_set_notify_for_all_radios():
    result, sent = _scan(_runner())
    assert result.applied
    assert len(sent) == 1
    sub, content = sent[0]
    assert sub == 2 and content["cmdId"] == 1
    rf = content["rfScan"]
    assert rf["chanInfo"] == [{"rid": 0, "chw": 2}, {"rid": 1, "chw": 5}]
    by_key = {(e["rid"], e["ch"], e["chw"]): e for e in rf["scanResult"]}
    ch1 = by_key[(0, 1, 20)]
    assert ch1["cu"] == 20
    assert ch1["inter"] == [{"interf": -39, "interft": 3, "interfd": [0] * 5 + [1] + [0] * 26}]
    assert by_key[(0, 2, 20)]["inter"][0]["interf"] == -95
    assert by_key[(0, 2, 20)]["inter"][0]["interft"] == 0
    # 2.4 GHz 40 MHz blocks run from center 3 to 9; 5 GHz up to 80 MHz.
    assert {(c, w) for (r, c, w) in by_key if r == 0 and w == 40} == {(c, 40) for c in range(3, 10)}
    assert by_key[(1, 42, 80)]["inter"][0]["interfd"][20] == 1
    assert by_key[(1, 42, 80)]["inter"][0]["interf"] == -71
    assert (1, 155, 80) in by_key and (1, 50, 160) not in by_key
    assert by_key[(1, 36, 20)]["cu"] == 50


def test_radio_list_limits_the_scan():
    runner = _runner()
    _, sent = _scan(runner, {"rfScan": {"cmdId": 2, "startScan": 1, "radioIdList": [1]}})
    assert {e["rid"] for e in sent[0][1]["rfScan"]["scanResult"]} == {1}
    assert not any(call[:3] == ("iw", "dev", "phy0-ap0") for call in runner.calls)


def test_failed_scans_send_nothing():
    runner = _runner()
    runner.responses[("iw", "dev", "phy0-ap0", "scan")] = CommandResult(240, "", "busy")
    runner.responses[("iw", "dev", "phy1-ap0", "scan")] = CommandResult(240, "", "busy")
    result, sent = _scan(runner)
    assert result.applied and sent == []


def test_refused_when_off():
    adapter = OpenWrtRfScan(lambda *_: None, _runner(), start_thread=lambda target: target())
    update = parse_config_body({"rfScan": {"cmdId": 1, "startScan": 1}})
    result = adapter.reconcile(update, PlatformCapabilities(platform="openwrt"))
    assert not result.applied


def test_helpers():
    assert histogram_bucket(-29) == 0 and histogram_bucket(-39) == 5 and histogram_bucket(-10) == 0
    assert histogram_bucket(-91) == 31 and histogram_bucket(-100) == 31
    assert interference([-51, -55])["interf"] == -53
    assert max_width_mhz(RadioBand.FIVE_G, "Supported Channel Width: 160 MHz") == 160
    assert max_width_mhz(RadioBand.TWO_G, "160 MHz") == 40
    five = blocks(RadioBand.FIVE_G, [36, 40, 44, 48, 52, 56, 60, 64], 160)
    assert (50, 160, (36, 40, 44, 48, 52, 56, 60, 64)) in five
    assert (42, 80, (36, 40, 44, 48)) in five and (38, 40, (36, 40)) in five
    six = blocks(RadioBand.SIX_G, [1, 5, 9, 13], 80)
    assert (3, 40, (1, 5)) in six and (7, 80, (1, 5, 9, 13)) in six


def test_component_follows_the_switch():
    assert ap_components_v2(CAPS)["rfScan"] == "1.1"
    assert "rfScan" not in ap_components_v2(PlatformCapabilities(platform="openwrt"))


def test_busy_radio_is_retried_once():
    runner = _runner()
    runner.responses[("iw", "dev", "phy1-ap0", "scan")] = [CommandResult(240, "", "busy"), SCAN_5G]
    runner.responses[("iw", "dev", "phy1-ap0", "survey", "dump")] = [
        _survey(FREQ_5G, 50, 0), _survey(FREQ_5G, 100, 0), _survey(FREQ_5G, 200, 50)
    ]
    _, sent = _scan(runner)
    assert {e["rid"] for e in sent[0][1]["rfScan"]["scanResult"]} == {0, 1}


def test_5g_channels_above_165_are_left_out():
    found = blocks(RadioBand.FIVE_G, [149, 153, 157, 161, 165, 169, 173, 177], 160)
    assert max(center for center, _, _ in found) == 165
    assert all(member <= 165 for _, _, members in found for member in members)
