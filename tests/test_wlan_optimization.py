"""WLAN Optimization: SET channelDeploy scans answered with a SET_NOTIFY."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import (
    parse_config_body,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.wlan_optimization import (
    OpenWrtWlanOptimization,
    SurveyEntry,
    bss_width_mhz,
    channel_utilization,
    frequency_for_channel,
    interface_width_code,
    parse_survey,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.application.notifications import (
    NOTIFY_SUBJECT_SET_NOTIFY,
    OutboundNotifications,
)
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import ChannelDeployRequest, RadioBand

OWN_2G = "02:aa:bb:cc:dd:10"
OWN_5G = "02:aa:bb:cc:dd:11"
NEAR = "02:aa:bb:cc:dd:21"
WIDE = "02:aa:bb:cc:dd:22"
OTHER_CHANNEL = "02:aa:bb:cc:dd:23"

IW_DEV = f"""phy#1
\tInterface phy1-ap0
\t\taddr {OWN_5G}
\t\ttype AP
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
phy#0
\tInterface phy0-ap0
\t\taddr {OWN_2G}
\t\ttype AP
\t\tchannel 9 (2452 MHz), width: 20 MHz, center1: 2452 MHz
"""

IW_INFO_5G = """Interface phy1-ap0
\ttype AP
\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
"""


def _survey(active, busy):
    return f"""Survey data from phy1-ap0
\tfrequency:\t\t\t5180 MHz [in use]
\tnoise:\t\t\t\t-92 dBm
\tchannel active time:\t\t12738441 ms
\tchannel busy time:\t\t233440 ms
Survey data from phy1-ap0
\tfrequency:\t\t\t5200 MHz
\tnoise:\t\t\t\t-95 dBm
\tchannel active time:\t\t{active} ms
\tchannel busy time:\t\t{busy} ms
"""


SCAN_5200 = f"""BSS {NEAR}(on phy1-ap0)
\tfreq: 5200.0
\tsignal: -71.00 dBm
\tSSID: example-near
\tHT operation:
\t\t * primary channel: 40
\t\t * secondary channel offset: above
BSS {WIDE}(on phy1-ap0)
\tfreq: 5200.0
\tsignal: -80.00 dBm
\tSSID: example-wide
\tHT operation:
\t\t * primary channel: 40
\tVHT operation:
\t\t * channel width: 1 (80 MHz)
BSS {OTHER_CHANNEL}(on phy1-ap0)
\tfreq: 5180.0
\tsignal: -60.00 dBm
\tSSID: example-other
\tHT operation:
\t\t * primary channel: 36
BSS {OWN_5G}(on phy1-ap0)
\tfreq: 5200.0
\tsignal: -20.00 dBm
\tHT operation:
\t\t * primary channel: 40
"""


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


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_wlan_optimization": True}
    values.update(overrides)
    return PlatformCapabilities(**values)


def _optimizer(runner):
    notifications = OutboundNotifications()
    optimizer = OpenWrtWlanOptimization(
        notifications.put, runner, start_thread=lambda target: target(), sleep=lambda _: None
    )
    return optimizer, notifications


def _scan_runner():
    return Runner(
        {
            ("iw", "dev", "phy1-ap0", "survey", "dump"): [_survey(100, 10), _survey(250, 70)],
            ("iw", "dev", "phy1-ap0", "scan"): SCAN_5200,
            ("iw", "dev", "phy1-ap0", "info"): IW_INFO_5G,
            ("iw", "dev"): IW_DEV,
        }
    )


def test_mapper_reads_set_and_scan_channel():
    update = parse_config_body(
        {
            "channelDeploy": {
                "setChannel": {"radioId": 1, "channel": 40},
                "scanChannel": {"cmdId": 8, "radioId": 1, "channel": 40, "type": 0},
            }
        }
    )

    assert update.channel_deploy == (
        ChannelDeployRequest(scan=False, radio_id=1, channel=40),
        ChannelDeployRequest(scan=True, radio_id=1, channel=40, cmd_id=8, scan_type=0),
    )
    assert update.unhandled_keys == ()


def test_mapper_rejects_a_scan_without_a_channel():
    with pytest.raises(ValueError):
        parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 1, "radioId": 0}}})


def test_scan_sends_set_notify_with_channel_result():
    runner = _scan_runner()
    optimizer, notifications = _optimizer(runner)
    update = parse_config_body(
        {"channelDeploy": {"scanChannel": {"cmdId": 8, "radioId": 1, "channel": 40, "type": 0}}}
    )

    result = optimizer.reconcile(update, _caps())

    assert result.applied and not result.changed
    assert ("iw", "dev", "phy1-ap0", "scan", "freq", "5200", "ap-force") in runner.calls
    [notification] = notifications.drain()
    assert notification.subject == NOTIFY_SUBJECT_SET_NOTIFY
    assert notification.content == {
        "cmdId": 8,
        "channelDeploy": {
            "scanResult": [
                {
                    "radioId": 1,
                    "chWidth": 5,
                    "channels": [
                        {
                            "ch": 40,
                            # 60 of 150 ms busy during the scan.
                            "cu": 40,
                            "nf": -95,
                            # Own BSSID and other channels are left out.
                            "bss": [
                                {"m": "02-AA-BB-CC-DD-21", "r": -71, "b": 3},
                                {"m": "02-AA-BB-CC-DD-22", "r": -80, "b": 5},
                            ],
                        }
                    ],
                }
            ]
        },
    }


def _scan_request(cmd_id=8):
    return parse_config_body(
        {"channelDeploy": {"scanChannel": {"cmdId": cmd_id, "radioId": 1, "channel": 40, "type": 0}}}
    )


def test_failed_scan_sends_no_result():
    busy = CommandResult(240, "", "command failed: Device or resource busy (-16)")
    runner = _scan_runner()
    runner.responses[("iw", "dev", "phy1-ap0", "scan")] = [busy, busy]
    optimizer, notifications = _optimizer(runner)

    assert optimizer.reconcile(_scan_request(), _caps()).applied
    # Tried twice, then nothing: an empty BSS list would say the channel is free.
    assert runner.calls.count(("iw", "dev", "phy1-ap0", "scan", "freq", "5200", "ap-force")) == 2
    assert notifications.drain() == []


def test_busy_scan_is_retried_once():
    busy = CommandResult(240, "", "command failed: Device or resource busy (-16)")
    runner = _scan_runner()
    runner.responses[("iw", "dev", "phy1-ap0", "scan")] = [busy, SCAN_5200]
    runner.responses[("iw", "dev", "phy1-ap0", "survey", "dump")] = [
        _survey(1, 1), _survey(100, 10), _survey(250, 70)
    ]
    optimizer, notifications = _optimizer(runner)

    optimizer.reconcile(_scan_request(), _caps())

    [notification] = notifications.drain()
    channel = notification.content["channelDeploy"]["scanResult"][0]["channels"][0]
    assert len(channel["bss"]) == 2
    assert channel["cu"] == 40


def test_set_channel_and_channel_zero_change_nothing_and_send_nothing():
    runner = Runner({})
    optimizer, notifications = _optimizer(runner)
    update = parse_config_body(
        {
            "channelDeploy": {
                "setChannel": {"radioId": 1, "channel": 149},
                "scanChannel": {"cmdId": 10, "radioId": 1, "channel": 0, "type": 0},
            }
        }
    )

    result = optimizer.reconcile(update, _caps())

    assert result.applied and not result.changed
    assert runner.calls == []
    assert notifications.drain() == []


def test_scan_on_a_band_without_an_interface_sends_nothing():
    runner = Runner({("iw", "dev"): IW_DEV})
    optimizer, notifications = _optimizer(runner)
    update = parse_config_body(
        {"channelDeploy": {"scanChannel": {"cmdId": 3, "radioId": 3, "channel": 5, "type": 0}}}
    )

    assert optimizer.reconcile(update, _caps()).applied
    assert notifications.drain() == []


def test_scan_is_refused_when_the_feature_is_off():
    optimizer, _ = _optimizer(Runner({}))
    update = parse_config_body(
        {"channelDeploy": {"scanChannel": {"cmdId": 1, "radioId": 0, "channel": 6, "type": 0}}}
    )

    assert not optimizer.reconcile(update, _caps(supports_wlan_optimization=False)).applied


def test_frequencies_for_channels():
    assert frequency_for_channel(RadioBand.TWO_G, 6) == 2437
    assert frequency_for_channel(RadioBand.TWO_G, 14) == 2484
    assert frequency_for_channel(RadioBand.FIVE_G, 149) == 5745
    assert frequency_for_channel(RadioBand.SIX_G, 1) == 5955
    assert frequency_for_channel(RadioBand.TWO_G, 0) is None
    assert frequency_for_channel(RadioBand.FIVE_G, 6) is None


def test_utilization_uses_the_change_across_the_scan():
    before = SurveyEntry(5180, -92, 1000, 100)
    after = SurveyEntry(5180, -92, 1200, 150)

    assert channel_utilization(before, after) == 25
    # No earlier sample: the totals.
    assert channel_utilization(None, after) == 12
    assert channel_utilization(None, SurveyEntry(5200, -95, None, None)) is None
    assert channel_utilization(None, SurveyEntry(5200, -95, 0, 0)) is None


def test_survey_and_width_parsing():
    entries = parse_survey(_survey(143, 7))

    assert entries[5200] == SurveyEntry(5200, -95, 143, 7)
    assert entries[5180].noise == -92
    assert interface_width_code(IW_INFO_5G) == 5
    assert interface_width_code("type AP") is None
    assert bss_width_mhz("\t\t * secondary channel offset: below") == 40
    assert bss_width_mhz("\t\t * channel width: 2 (160 MHz)") == 160
    assert bss_width_mhz("\t\t * channel width: 0 (20 or 40 MHz)") == 20


def test_components_advertise_wlan_optimization():
    components = ap_components_v2(_caps())

    assert components["channelDeploy"] == "1.2"
    assert components["powerControl"] == "1.0"
    off = ap_components_v2(_caps(supports_wlan_optimization=False))
    assert "channelDeploy" not in off and "powerControl" not in off


def test_mapper_reads_a_background_scan():
    update = parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 1, "type": 1}}})

    assert update.channel_deploy == (ChannelDeployRequest(scan=True, radio_id=-1, channel=0, cmd_id=1, scan_type=1),)


def test_background_scan_sends_every_channel_of_each_radio_in_one_notify():
    runner = Runner(
        {
            ("iw", "dev", "phy1-ap0", "survey", "dump"): [_survey(100, 10), _survey(250, 70)],
            ("iw", "dev", "phy1-ap0", "scan", "ap-force"): SCAN_5200,
            ("iw", "dev", "phy1-ap0", "info"): IW_INFO_5G,
            # The 2.4 GHz radio cannot scan: it is left out.
            ("iw", "dev", "phy0-ap0", "survey", "dump"): "",
            ("iw", "dev", "phy0-ap0", "scan"): CommandResult(240, "", "busy"),
            ("iw", "dev"): IW_DEV,
        }
    )
    optimizer, notifications = _optimizer(runner)

    result = optimizer.reconcile(
        parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 1, "type": 1}}}), _caps()
    )

    assert result.applied
    assert ("iw", "dev", "phy1-ap0", "scan", "ap-force") in runner.calls
    [notification] = notifications.drain()
    assert notification.subject == NOTIFY_SUBJECT_SET_NOTIFY
    assert notification.content == {
        "cmdId": 1,
        "channelDeploy": {
            "scanResult": [
                {
                    "radioId": 1,
                    "chWidth": 5,
                    "channels": [
                        {"ch": 36, "cu": 2, "nf": -92, "bss": [{"m": "02-AA-BB-CC-DD-23", "r": -60, "b": 2}]},
                        {
                            "ch": 40,
                            "cu": 40,
                            "nf": -95,
                            "bss": [
                                {"m": "02-AA-BB-CC-DD-21", "r": -71, "b": 3},
                                {"m": "02-AA-BB-CC-DD-22", "r": -80, "b": 5},
                            ],
                        },
                    ],
                }
            ]
        },
    }


def test_background_scan_with_no_radio_sends_nothing():
    runner = Runner({("iw", "dev"): IW_DEV})
    optimizer, notifications = _optimizer(runner)

    optimizer.reconcile(parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 1, "type": 1}}}), _caps())

    assert notifications.drain() == []


def test_dev_cap_reports_background_scan_with_wlan_optimization():
    from open_omada_device_agent.adapters.outbound.openwrt.device_profile import GenericOpenWrtAccessPointProfile

    profile = GenericOpenWrtAccessPointProfile.__new__(GenericOpenWrtAccessPointProfile)
    profile._capabilities = _caps()
    assert profile.dev_cap()["supportBackground"] == 1
    profile._capabilities = _caps(supports_wlan_optimization=False)
    assert "supportBackground" not in profile.dev_cap()


IW_DEV_5G_ONLY = f"""phy#1
\tInterface phy1-ap0
\t\taddr {OWN_5G}
\t\ttype AP
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
"""

IW_PHY = """Wiphy phy1
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (23.0 dBm)
Wiphy phy0
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (30.0 dBm)
\t\t\t* 2437.0 MHz [6] (30.0 dBm)
"""

SURVEY_2G = """Survey data from phy0-scan
\tfrequency:\t\t\t2437 MHz
\tnoise:\t\t\t\t-90 dBm
\tchannel active time:\t\t100 ms
\tchannel busy time:\t\t20 ms
"""

SCAN_2G = f"""BSS {NEAR}(on phy0-scan)
\tfreq: 2437.0
\tsignal: -65.00 dBm
\tDS Parameter set: channel 6
"""


def test_background_scan_scans_a_radio_that_is_off_with_a_temporary_interface():
    # A Jio with 2.4 GHz off got "no scan result" for that band; an EAP650
    # with the radio off did not.
    runner = Runner(
        {
            ("iw", "dev", "phy1-ap0", "survey", "dump"): [_survey(100, 10), _survey(250, 70)],
            ("iw", "dev", "phy1-ap0", "scan", "ap-force"): SCAN_5200,
            ("iw", "dev", "phy1-ap0", "info"): IW_INFO_5G,
            ("iw", "dev", "phy0-scan", "survey", "dump"): SURVEY_2G,
            ("iw", "dev", "phy0-scan", "scan"): SCAN_2G,
            ("iw", "dev", "phy0-scan", "del"): "",
            ("iw", "dev"): IW_DEV_5G_ONLY,
            ("iw", "phy", "phy0", "interface", "add"): "",
            ("iw", "phy"): IW_PHY,
            ("ip", "link", "set", "phy0-scan", "up"): "",
        }
    )
    optimizer, notifications = _optimizer(runner)

    optimizer.reconcile(parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 2, "type": 1}}}), _caps())

    assert ("iw", "phy", "phy0", "interface", "add", "phy0-scan", "type", "managed") in runner.calls
    # The interface is gone before the next radio is scanned.
    assert runner.calls.index(("iw", "dev", "phy0-scan", "del")) < runner.calls.index(
        ("iw", "dev", "phy1-ap0", "scan", "ap-force"))
    [notification] = notifications.drain()
    two_g, five_g = notification.content["channelDeploy"]["scanResult"]
    assert two_g == {
        "radioId": 0,
        "chWidth": 2,
        "channels": [{"ch": 6, "cu": 20, "nf": -90, "bss": [{"m": "02-AA-BB-CC-DD-21", "r": -65, "b": 2}]}],
    }
    assert five_g["radioId"] == 1


def test_scan_interface_is_deleted_when_the_scan_fails():
    runner = Runner(
        {
            ("iw", "dev", "phy0-scan", "survey", "dump"): "",
            ("iw", "dev", "phy0-scan", "scan"): CommandResult(240, "", "busy"),
            ("iw", "dev", "phy0-scan", "del"): "",
            ("iw", "dev"): "",
            ("iw", "phy", "phy0", "interface", "add"): "",
            ("iw", "phy"): IW_PHY,
            ("ip", "link", "set", "phy0-scan", "up"): "",
        }
    )
    optimizer, notifications = _optimizer(runner)

    optimizer.reconcile(parse_config_body({"channelDeploy": {"scanChannel": {"cmdId": 2, "type": 1}}}), _caps())

    assert ("iw", "dev", "phy0-scan", "del") in runner.calls
    assert notifications.drain() == []
