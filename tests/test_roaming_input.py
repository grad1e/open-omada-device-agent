"""SET keys ``roaming`` and ``bandSteering`` as the controller sends them."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.contexts.wireless.steering import BandSteeringMode

# Observed: lab, Controller 6.3.0.112, Non-Stick and Ping-Pong on.
ROAMING_ON = {
    "fastRoaming": 1,
    "dualBand": 1,
    "forceDisassoc": 0,
    "nonPingpangRoaming": 1,
    "pingpangParameter": {"unstableConnectTimeTh": 300, "unstableConnectCntTh": 4},
    "aiRoaming": 0,
    "nonStickRoaming": 1,
}


def test_roaming_switches_are_read():
    update = parse_config_body({"roaming": ROAMING_ON})

    assert update.roaming.non_stick is True
    assert update.roaming.ping_pong_suppression is True
    assert update.roaming.ai_roaming is False
    assert update.roaming.fast_roaming is True
    assert update.roaming.force_disassociation is False
    assert "roaming" not in update.unhandled_keys


def test_roaming_off_body_without_pingpong_parameters():
    body = {"fastRoaming": 1, "dualBand": 1, "forceDisassoc": 0,
            "nonPingpangRoaming": 0, "aiRoaming": 0, "nonStickRoaming": 0}

    roaming = parse_config_body({"roaming": body}).roaming

    assert roaming.non_stick is False
    assert roaming.ping_pong_suppression is False


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(0, BandSteeringMode.DISABLE), (1, BandSteeringMode.PREFER_HIGH_BAND), (2, BandSteeringMode.BALANCE)],
)
def test_band_steering_mode(mode, expected):
    update = parse_config_body({"bandSteering": {"mode": mode}})

    assert update.band_steering.mode is expected
    assert "bandSteering" not in update.unhandled_keys


@pytest.mark.parametrize(("enable", "expected"), [(True, BandSteeringMode.PREFER_HIGH_BAND), (False, BandSteeringMode.DISABLE)])
def test_band_steering_version_1_0_body_is_read_as_on_off(enable, expected):
    body = {"enable": enable, "connectionThreshold": 30, "differenceThreshold": 4, "maxFailures": 5}

    assert parse_config_body({"bandSteering": body}).band_steering.mode is expected


def test_unknown_band_steering_mode_is_refused():
    with pytest.raises(ValueError, match="unknown bandSteering mode 7"):
        parse_config_body({"bandSteering": {"mode": 7}})


def test_keys_absent_leave_settings_unset():
    update = parse_config_body({"led": {"enable": True}})

    assert update.roaming is None
    assert update.band_steering is None
