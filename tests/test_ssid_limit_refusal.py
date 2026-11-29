"""An SSID that does not fit the per-radio SSID limit refuses the SET.

Observed (lab, controller 6.3.0.112, AP limit 4 per band): the controller let
an OWE SSID (2 slots), a plain SSID and a third plain SSID be added, which is
5 slots. The agent used to leave the last one out and answer success, so the
controller listed an SSID the AP did not broadcast.
"""
from types import SimpleNamespace

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.portal_runtime import OpenWrtPortalRuntime
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from open_omada_device_agent.application.configuration import ApplyDeviceConfiguration
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

CAPS = PlatformCapabilities(
    platform="openwrt",
    has_uci=True,
    radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
    max_ssids=4,
    supports_wlan_config=True,
    supports_wpa2_psk=True,
    supports_owe=True,
    supports_portal=True,
)


class Runner:
    def __init__(self, show=""):
        self.show = show
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if tuple(args[:3]) == ("uci", "-q", "show"):
            return CommandResult(0, self.show, "")
        return CommandResult(0, "", "")

    def writes(self):
        return [call for call in self.calls if call[0][:3] != ("uci", "-q", "show")]


def _show(*ssids):
    """Agent SSIDs on 2.4 GHz given as (index, owe twin)."""
    lines = [
        "wireless.radio0=wifi-device",
        "wireless.radio0.band='2g'",
        "wireless.radio1=wifi-device",
        "wireless.radio1.band='5g'",
    ]
    for index, twin in ssids:
        section = f"openomada_2g_{index}"
        lines += [
            f"wireless.{section}=wifi-iface",
            f"wireless.{section}.device='radio0'",
            f"wireless.{section}.openomada_managed='1'",
        ]
        if twin:
            lines.append(f"wireless.{section}.owe_transition='1'")
    return "\n".join(lines) + "\n"


def _item(index, name, **extra):
    return {"index": index, "id": 100 + index, "ssidName": name, "securityMode": 0, "operation": 1, **extra}


def _inc(*items):
    return parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": list(items)}})


def test_lab_case_owe_plus_plain_ssids_refuses_what_does_not_fit():
    # LimitTest1 (OWE, 2 slots) and LimitTest2 are on the AP: 3 of 4 slots.
    runner = Runner(_show((1, True), (2, False)))
    result = OpenWrtUciAdapter(runner).reconcile(_inc(_item(3, "LimitTest3"), _item(4, "LimitTest4")), CAPS)

    assert result.applied is False
    assert result.changed is False
    assert "SSID 'LimitTest4' does not fit" in result.error
    assert "2g allows 4 SSIDs per radio, 4 slots are used and it needs 1" in result.error
    assert runner.writes() == []


def test_add_into_the_last_free_slot_is_applied():
    runner = Runner(_show((1, True), (2, False)))

    assert OpenWrtUciAdapter(runner).reconcile(_inc(_item(3, "LimitTest3")), CAPS).applied is True


def test_add_to_a_full_radio_is_refused():
    runner = Runner(_show(*((index, False) for index in range(1, 5))))

    result = OpenWrtUciAdapter(runner).reconcile(_inc(_item(5, "LimitTest5")), CAPS)

    assert result.applied is False
    assert runner.writes() == []


def test_adding_an_owe_ssid_needs_two_slots():
    runner = Runner(_show((1, False), (2, False), (3, False)))
    owe = _item(4, "Enhanced", securityMode=9, oweEnable=1)

    result = OpenWrtUciAdapter(runner).reconcile(_inc(owe), CAPS)

    assert result.applied is False
    assert "3 slots are used and it needs 2 (an OWE SSID takes two slots)" in result.error
    assert runner.writes() == []


def test_edit_of_an_existing_ssid_that_no_longer_fits_is_refused():
    runner = Runner(_show(*((index, False) for index in range(1, 5))))
    edit = _item(4, "Enhanced", securityMode=9, oweEnable=1, operation=3)

    result = OpenWrtUciAdapter(runner).reconcile(_inc(edit), CAPS)

    assert result.applied is False
    assert "3 slots are used and it needs 2" in result.error
    assert runner.writes() == []


def test_edit_that_still_fits_is_applied():
    runner = Runner(_show(*((index, False) for index in range(1, 5))))

    result = OpenWrtUciAdapter(runner).reconcile(_inc(_item(4, "Renamed", operation=3)), CAPS)

    assert result.applied is True


def test_refusal_does_not_echo_the_wifi_key():
    runner = Runner(_show(*((index, False) for index in range(1, 5))))
    item = _item(5, "Extra", securityMode=3, pskKey="not-a-real-key", pskVersion=2)

    result = OpenWrtUciAdapter(runner).reconcile(_inc(item), CAPS)

    assert result.applied is False
    assert "not-a-real-key" not in result.error


def test_limit_is_per_radio():
    runner = Runner(_show(*((index, False) for index in range(1, 5))))
    update = parse_config_body({"configVersionInc": 1, "ssid_5G": {"radioId": 1, "ssid": [_item(1, "five")]}})

    assert OpenWrtUciAdapter(runner).reconcile(update, CAPS).applied is True


def _full(*items):
    return parse_config_body({"configVersion": 3, "ssid_2G": {"radioId": 0, "ssid": list(items)}})


def test_full_sync_over_the_limit_applies_what_fits_and_still_fails():
    # Observed in the lab: refusing the whole full sync left every setting
    # out of date, and the controller marked every feature failed.
    runner = Runner(_show((1, False)))
    update = _full(*(_item(index, f"s{index}") for index in range(1, 6)))

    result = OpenWrtUciAdapter(runner).reconcile(update, CAPS)

    assert result.applied is True
    assert result.changed is True
    assert "SSID 's5' does not fit" in result.error
    batch = next(text for _, text in runner.writes() if text)
    assert "set wireless.openomada_2g_4=wifi-iface" in batch
    assert "set wireless.openomada_2g_5=wifi-iface" not in batch


def test_full_sync_over_the_limit_on_a_band_without_ssids_applies_what_fits():
    runner = Runner(_show())
    update = _full(*(_item(index, f"s{index}") for index in range(1, 6)))

    result = OpenWrtUciAdapter(runner).reconcile(update, CAPS)

    assert result.applied is True
    assert "SSID 's5' does not fit" in result.error
    batch = next(text for _, text in runner.writes() if text)
    assert "set wireless.openomada_2g_4=wifi-iface" in batch
    assert "set wireless.openomada_2g_5=wifi-iface" not in batch


def test_full_sync_names_every_ssid_after_the_first_that_does_not_fit():
    # The OWE SSID needs 2 of the last 1 free slot; the plain one after it
    # would fit by count, but active_wlans leaves out everything after the
    # first SSID that does not fit, so the error must name both.
    runner = Runner(_show())
    update = _full(
        _item(1, "a"),
        _item(2, "b"),
        _item(3, "c"),
        _item(4, "Enhanced", securityMode=9, oweEnable=1),
        _item(5, "d"),
    )

    result = OpenWrtUciAdapter(runner).reconcile(update, CAPS)

    assert "SSID 'Enhanced' does not fit" in result.error
    assert "SSID 'd' is left out: an earlier SSID on 2g did not fit" in result.error
    batch = next(text for _, text in runner.writes() if text)
    assert "set wireless.openomada_2g_5=wifi-iface" not in batch


def test_full_sync_within_the_limit_has_no_error():
    runner = Runner(_show((1, False)))

    result = OpenWrtUciAdapter(runner).reconcile(_full(_item(1, "s1"), _item(2, "s2")), CAPS)

    assert result.applied is True
    assert result.error == ""


def test_over_limit_full_sync_fails_the_set_after_the_other_ports_ran():
    runner = Runner(_show((1, False)))
    other = PortalPort()
    use_case = ApplyDeviceConfiguration(
        capability_detector=lambda: CAPS,
        platform_ports=(OpenWrtUciAdapter(runner), other),
        command_ports=(),
    )

    result = use_case.execute(_full(*(_item(index, f"s{index}") for index in range(1, 6))))

    assert result.applied is False
    assert result.changed is True
    assert "SSID 's5' does not fit" in result.error
    assert other.calls == 1


class PortalPort:
    """Stands in for the portal runtime: records whether it was asked to set up a portal."""

    def __init__(self):
        self.calls = 0

    def reconcile(self, update, capabilities):
        self.calls += 1
        return SimpleNamespace(applied=True, changed=False, error="")


def test_refused_portal_ssid_does_not_reach_the_portal_runtime():
    # The real portal runtime shares the runner, so any write it made shows up.
    uci_runner = Runner(_show(*((index, False) for index in range(1, 5))))
    update = _inc(_item(5, "Guest", portal=True))
    assert update.wlans[0].portal.enabled

    use_case = ApplyDeviceConfiguration(
        capability_detector=lambda: CAPS,
        platform_ports=(OpenWrtUciAdapter(uci_runner), OpenWrtPortalRuntime(uci_runner)),
        command_ports=(),
    )
    result = use_case.execute(update)

    assert result.applied is False
    assert "does not fit" in result.error
    assert uci_runner.writes() == []


def test_ssid_after_a_full_radio_is_reported_as_left_out_not_as_not_fitting():
    # 3 of 4 slots used: the OWE SSID needs 2 and fails, the plain one would fit.
    runner = Runner(_show(*((index, False) for index in range(1, 4))))
    owe = {**_item(4, "owe"), "securityMode": 9, "oweEnable": 1}
    update = _inc(owe, _item(5, "plain"))

    result = OpenWrtUciAdapter(runner).reconcile(update, CAPS)

    assert result.applied is False
    assert "SSID 'owe' does not fit" in result.error
    assert "SSID 'plain' is left out: an earlier SSID on 2g did not fit" in result.error
    assert "needs 1" not in result.error


def test_incremental_add_is_refused_when_the_wireless_state_cannot_be_read():
    class Failing(Runner):
        def run(self, args, *, input_text=None):
            self.calls.append((tuple(args), input_text))
            return CommandResult(1, "", "uci: Entry not found")

    runner = Failing()

    result = OpenWrtUciAdapter(runner).reconcile(_inc(_item(5, "late")), CAPS)

    assert result.applied is False
    assert "cannot read the wireless config" in result.error
    assert runner.writes() == []
