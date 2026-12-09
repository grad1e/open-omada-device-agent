"""INFORM interval from the controller's informInterval (SYSTEM_NEGOTIATION)."""
import importlib

import pytest

from open_omada_device_agent.inform_interval import DEFAULT_SECONDS, inform_interval_seconds

# Shape seen from controller 6.3.0.112 (trimmed).
NEGOTIATION = {
    "configVersion": 0,
    "informInterval": {"base": 3, "wSettings_2G": 15, "chanRec": 6, "bSteerRec": 30},
}


def test_base_steps_are_ten_seconds_each():
    assert inform_interval_seconds(NEGOTIATION, None) == 30.0


def test_other_base_values_scale():
    assert inform_interval_seconds({"informInterval": {"base": 1}}, None) == 10.0


def test_override_wins_over_the_controller():
    assert inform_interval_seconds(NEGOTIATION, 3.0) == 3.0


def test_override_has_a_floor():
    assert inform_interval_seconds(NEGOTIATION, 0.0) == 0.5


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {"informInterval": None},
        {"informInterval": 3},
        {"informInterval": {}},
        {"informInterval": {"base": 0}},
        {"informInterval": {"base": -3}},
        {"informInterval": {"base": "3"}},
        {"informInterval": {"base": True}},
        {"informInterval": {"base": 2.5}},
    ],
)
def test_missing_or_bad_values_fall_back_to_the_eap_default(body):
    assert inform_interval_seconds(body, None) == DEFAULT_SECONDS


@pytest.mark.parametrize(("value", "expected"), [(None, None), ("", None), ("  ", None), ("5", 5.0)])
def test_env_override_is_optional(monkeypatch, value, expected):
    from open_omada_device_agent import config

    if value is None:
        monkeypatch.delenv("OMADA_INFORM_INTERVAL", raising=False)
    else:
        monkeypatch.setenv("OMADA_INFORM_INTERVAL", value)
    try:
        assert importlib.reload(config).INFORM_INTERVAL == expected
    finally:
        monkeypatch.undo()
        importlib.reload(config)
