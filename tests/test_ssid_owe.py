"""OWE (Enhanced Open): Security None with OWE ticked in the controller.

On 2.4 and 5 GHz the controller sends securityMode 9 and ``oweSsidName``
(Observed, lab). The SSID config also has ``oweEnable``, sent with
securityMode 0 (Inferred: 6 GHz).

With the OWE capability on, the SSID is written as OpenWrt ``encryption owe``
with ``owe_transition``: an open SSID plus a hidden OWE twin. Without it the
SSID is refused, as before.
"""
from types import SimpleNamespace

import pytest

from open_omada_device_agent.adapters.outbound.openwrt.capabilities import (
    OPENWRT_AP_UC,
    detect_platform_capabilities,
)
from open_omada_device_agent.adapters.outbound.openwrt.device_profile import GenericOpenWrtAccessPointProfile
from open_omada_device_agent.ap_config import parse_config_body
from open_omada_device_agent.domain import RadioBand
from open_omada_device_agent.openwrt import CommandResult, OpenWrtUciAdapter, build_uci_batch, validate_update
from open_omada_device_agent.platform_capabilities import PlatformCapabilities


# The shape a lab controller sent for an OWE SSID on 2.4 and 5 GHz (made-up name).
OWE_FIELDS = {"securityMode": 9, "oweSsidName": "_owe2_lab-open"}


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G, RadioBand.SIX_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_owe": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _update(*items, key="ssid_2G", radio_id=0):
    ssids = [{"index": 1, "ssidName": "lab-open", **OWE_FIELDS, **item} for item in items]
    return parse_config_body({key: {"radioId": radio_id, "ssid": ssids}})


def _options(batch, section="openomada_2g_1"):
    prefix = f"set wireless.{section}."
    return dict(line.removeprefix(prefix).split("=", 1) for line in batch if line.startswith(prefix))


def test_owe_is_written_in_transition_mode():
    update = _update({})

    assert validate_update(update, _caps()) == ()
    options = _options(build_uci_batch(update, _caps()))
    assert options["encryption"] == "'owe'"
    assert options["owe_transition"] == "'1'"
    assert options["ssid"] == "'lab-open'"
    assert "key" not in options


@pytest.mark.parametrize("fields", [{"securityMode": 0, "oweEnable": True}, {"securityMode": 0, "oweEnable": "true"}])
def test_none_with_owe_enable_is_owe_too(fields):
    update = _update(fields)

    assert validate_update(update, _caps()) == ()
    assert _options(build_uci_batch(update, _caps()))["encryption"] == "'owe'"


def test_owe_on_6ghz_has_no_open_twin():
    update = _update({"securityMode": 0, "oweEnable": True}, key="ssid_6G", radio_id=2)

    assert validate_update(update, _caps()) == ()
    options = _options(build_uci_batch(update, _caps()), "openomada_6g_1")
    assert options["encryption"] == "'owe'"
    assert "owe_transition" not in options


def test_owe_off_in_the_controller_stays_open():
    options = _options(build_uci_batch(_update({"securityMode": 0, "oweEnable": False}), _caps()))

    assert options["encryption"] == "'none'"
    assert "owe_transition" not in options


def test_owe_is_refused_without_the_capability():
    update = _update({})

    errors = validate_update(update, _caps(supports_owe=False))

    assert any("OWE (Enhanced Open) is not supported" in error for error in errors)


def test_owe_name_must_leave_room_for_the_owe_suffix():
    assert validate_update(_update({"ssidName": "x" * 29}), _caps()) == ()
    errors = validate_update(_update({"ssidName": "x" * 30}), _caps())

    assert any("29 bytes or less" in error for error in errors)


def test_owe_name_length_counts_bytes():
    # 10 two-byte characters = 20 bytes; 15 of them = 30 bytes.
    assert validate_update(_update({"ssidName": "é" * 10}), _caps()) == ()
    assert validate_update(_update({"ssidName": "é" * 15}), _caps()) != ()


def test_hidden_owe_ssid_is_refused():
    errors = validate_update(_update({"ssidBcast": False}), _caps())

    assert any("Hide SSID with OWE is not supported" in error for error in errors)


def test_hidden_owe_ssid_on_6ghz_is_allowed():
    update = _update({"ssidBcast": False}, key="ssid_6G", radio_id=2)

    assert validate_update(update, _caps()) == ()


def test_owe_ssid_takes_two_slots():
    update = _update({"index": 1, "ssidName": "first"}, {"index": 2, "ssidName": "second", "securityMode": 0})

    # 2 + 1 slots fit in 3, not in 2.
    batch = build_uci_batch(update, _caps(max_ssids=3))
    assert _options(batch, "openomada_2g_2")["ssid"] == "'second'"

    batch = build_uci_batch(update, _caps(max_ssids=2))
    assert _options(batch)["ssid"] == "'first'"
    assert "delete wireless.openomada_2g_2" in batch
    assert not _options(batch, "openomada_2g_2")


def test_owe_ssid_that_does_not_fit_is_dropped_not_half_written():
    update = _update({"index": 1, "ssidName": "plain", "securityMode": 0}, {"index": 2, "ssidName": "enhanced"})

    batch = build_uci_batch(update, _caps(max_ssids=2))

    assert _options(batch)["ssid"] == "'plain'"
    assert not _options(batch, "openomada_2g_2")


def test_owe_6ghz_ssid_takes_one_slot():
    update = _update({"index": 1, "ssidName": "a"}, {"index": 2, "ssidName": "b"}, key="ssid_6G", radio_id=2)

    batch = build_uci_batch(update, _caps(max_ssids=2))

    assert _options(batch, "openomada_6g_2")["encryption"] == "'owe'"


def test_capacity_warning_counts_owe_twins(caplog):
    update = _update({"index": 1, "ssidName": "a"}, {"index": 2, "ssidName": "b"})
    caplog.set_level("WARNING")

    OpenWrtUciAdapter(_Runner()).reconcile(update, _caps(max_ssids=3))

    assert "controller requested 2 SSIDs (4 with OWE twins) but platform max is 3 per radio; applied 1" in caplog.text


def test_ssid_limit_is_per_radio():
    # The lab SET: a WPA2 SSID and an OWE SSID on each band, 3 slots per radio.
    items = [{"index": 1, "ssidName": "corp", "securityMode": 0}, {"index": 2, "ssidName": "enhanced"}]
    body = {
        "ssid_2G": {"radioId": 0, "ssid": [{**OWE_FIELDS, **item} for item in items]},
        "ssid_5G": {"radioId": 1, "ssid": [{**OWE_FIELDS, **item} for item in items]},
    }
    update = parse_config_body(body)

    batch = build_uci_batch(update, _caps(max_ssids=4))

    for section in ("openomada_2g_1", "openomada_2g_2", "openomada_5g_1", "openomada_5g_2"):
        assert _options(batch, section), section
    batch = build_uci_batch(update, _caps(max_ssids=2))
    assert _options(batch, "openomada_5g_1")
    assert "delete wireless.openomada_5g_2" in batch


class _Runner:
    def __init__(self, show=""):
        self.calls = []
        self.show = show

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.show, "")
        return CommandResult(0, "", "")


def test_refused_owe_removes_the_open_section_an_older_agent_left():
    show = (
        "wireless.openomada_2g_1=wifi-iface\n"
        "wireless.openomada_2g_1.openomada_managed='1'\n"
        "wireless.openomada_2g_1.encryption='none'\n"
    )
    runner = _Runner(show)

    result = OpenWrtUciAdapter(runner).reconcile(_update({}), _caps(supports_owe=False))

    assert not result.applied
    assert "removed the open SSID" in result.error


def _detect(succeeding, env=None):
    tools = {"uci", "ubus", "hostapd"}
    return detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt", **(env or {})},
        command_exists=lambda name: f"/usr/bin/{name}" if name in tools else None,
        command_output=lambda args: None,
        command_succeeds=lambda args: args in succeeding,
    )


HOSTAPD_OWE = ("hostapd", "-vowe")
OPENWRT_TRANSITION = ("grep", "-q", "owe-transition", OPENWRT_AP_UC)


@pytest.mark.parametrize(
    ("succeeding", "expected"),
    [
        ({HOSTAPD_OWE, OPENWRT_TRANSITION}, True),
        ({HOSTAPD_OWE}, False),  # OpenWrt without owe_transition in ap.uc
        ({OPENWRT_TRANSITION}, False),  # hostapd built without OWE
        (set(), False),
    ],
)
def test_owe_capability_needs_hostapd_and_openwrt_support(succeeding, expected):
    assert _detect(succeeding).supports_owe is expected


def test_owe_capability_can_be_switched_off_and_on():
    assert _detect({HOSTAPD_OWE, OPENWRT_TRANSITION}, env={"OMADA_CAP_OWE": "false"}).supports_owe is False
    assert _detect(set(), env={"OMADA_CAP_OWE": "true"}).supports_owe is True


@pytest.mark.parametrize("supported", [True, False])
def test_dev_cap_reports_owe_support(supported):
    # Without devCap.supportOwe the controller sends the SSID as plain None.
    profile = GenericOpenWrtAccessPointProfile.__new__(GenericOpenWrtAccessPointProfile)
    profile._capabilities = _caps(supports_owe=supported, radio_bands=())
    profile._settings = SimpleNamespace()

    assert profile.dev_cap().get("supportOwe") is (True if supported else None)
