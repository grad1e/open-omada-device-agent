"""Reset to factory state after a resetting Forget (factory_reset.py)."""
from pathlib import Path

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.factory_reset import (
    FactoryReset,
    factory_config_body,
    factory_dhcp_lines,
    factory_network_batch,
    factory_radio_lines,
    factory_ssid_name,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.adapters.outbound.openwrt.uci_syntax import parse_uci_show
from open_omada_device_agent.adoption import _reset_after_forget
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

MAC = "02:aa:bb:cc:dd:01"
BANDS = (RadioBand.TWO_G, RadioBand.FIVE_G)
CAPS = PlatformCapabilities(
    platform="openwrt",
    radio_bands=BANDS,
    max_ssids=4,
    supports_wlan_config=True,
    supports_wpa2_psk=True,
)


def test_ssid_names_follow_the_eap():
    # EAP225: Omada_5GHz_ and the last six hex digits of the MAC (Observed).
    assert factory_ssid_name("Omada_5GHz_", MAC) == "Omada_5GHz_CCDD01"
    assert factory_ssid_name("Omada_2.4GHz_", "02-AA-BB-CC-DD-01") == "Omada_2.4GHz_CCDD01"


def test_body_is_a_full_sync_with_one_open_ssid_per_band():
    update = parse_config_body(factory_config_body(MAC, BANDS))
    assert update.wlan_lists_complete
    assert {w.band for w in update.wlans} == set(BANDS)
    assert {w.name for w in update.wlans} == {"Omada_2.4GHz_CCDD01", "Omada_5GHz_CCDD01"}
    assert not update.wlans_off


def test_controller_ssids_are_replaced_by_open_ones():
    state = parse_uci_show(
        "\n".join(
            [
                "wireless.radio0=wifi-device",
                "wireless.radio0.band='2g'",
                "wireless.radio1=wifi-device",
                "wireless.radio1.band='5g'",
                "wireless.openomada_2g_3=wifi-iface",
                "wireless.openomada_2g_3.device='radio0'",
                "wireless.openomada_2g_3.openomada_managed='1'",
                "wireless.openomada_2g_3.ssid='LabSsid'",
                "wireless.openomada_2g_3.encryption='psk2'",
            ]
        )
        + "\n"
    )
    batch = build_uci_batch(parse_config_body(factory_config_body(MAC, BANDS)), CAPS, wireless_state=state)
    assert "delete wireless.openomada_2g_3" in batch
    assert "set wireless.openomada_2g_1.ssid='Omada_2.4GHz_CCDD01'" in batch
    assert "set wireless.openomada_5g_1.ssid='Omada_5GHz_CCDD01'" in batch
    assert "set wireless.openomada_2g_1.encryption='none'" in batch


STATIC_LAN = "\n".join(
    [
        "network.lan=interface",
        "network.lan.device='br-lan'",
        "network.lan.proto='static'",
        "network.lan.ipaddr='192.0.2.10/24'",
        "network.lan.gateway='192.0.2.1'",
        "network.lan.dns='192.0.2.1'",
    ]
) + "\n"


def test_network_goes_back_to_dhcp_with_the_eap_fallback():
    lines, error = factory_network_batch(STATIC_LAN, "", interface="lan", lan_bridge="br-lan")
    assert error == ""
    assert "set network.lan.proto='dhcp'" in lines
    assert "delete network.lan.ipaddr" in lines
    assert "delete network.lan.gateway" in lines
    assert "set network.lan.openomada_fallback='192.168.0.254/24'" in lines
    assert lines[-1] == "commit network"


def test_network_already_factory_needs_no_change():
    dhcp = "network.lan=interface\nnetwork.lan.proto='dhcp'\nnetwork.lan.openomada_fallback='192.168.0.254/24'\n"
    assert factory_network_batch(dhcp, "", interface="lan", lan_bridge="br-lan") == ([], "")


class _Runner:
    def __init__(self):
        self.calls = []

    def run(self, command, input_text=None):
        self.calls.append(command)
        if command[:3] == ["uci", "-q", "show"] and command[3] == "network":
            return CommandResult(0, STATIC_LAN, "")
        return CommandResult(0, "", "")


def _reset(tmp_path: Path, runner):
    files = [tmp_path / ".omada-acl-x.json", tmp_path / ".omada-missing-x.json"]
    files[0].write_text("{}")
    reset = FactoryReset(
        mac=MAC,
        bands=BANDS,
        state_files=files,
        runner=runner,
        start=lambda target: target(),
        sleep=lambda seconds: None,
    )
    return reset, files


def test_run_applies_resets_network_deletes_state_and_reboots(tmp_path):
    runner = _Runner()
    reset, files = _reset(tmp_path, runner)
    bodies = []
    assert reset.request(lambda body: bodies.append(body) or True)
    assert bodies and bodies[0]["configVersion"] == 0
    assert ["uci", "-q", "batch"] in runner.calls
    assert not files[0].exists()
    assert runner.calls[-1] == ["reboot"]
    assert not reset.request(lambda body: True)  # once only


def test_run_still_reboots_when_the_apply_fails(tmp_path):
    runner = _Runner()
    reset, _files = _reset(tmp_path, runner)

    def boom(body):
        raise RuntimeError("apply failed")

    reset.request(boom)
    assert runner.calls[-1] == ["reboot"]


class _Services:
    def __init__(self):
        self.requests = []
        self.factory_reset = type("R", (), {"request": lambda _self, apply: self.requests.append(apply) or True})()


def test_only_the_resetting_forget_resets():
    services = _Services()
    assert not _reset_after_forget(int(MessageType.FORGET_REQUEST_NO_RESET), services)
    assert services.requests == []
    assert _reset_after_forget(int(MessageType.FORGET_REQUEST), services)
    assert len(services.requests) == 1


def test_no_reset_without_the_capability():
    services = _Services()
    services.factory_reset = None
    assert not _reset_after_forget(int(MessageType.FORGET_REQUEST), services)


RADIOS = "\n".join(
    [
        "wireless.radio0=wifi-device",
        "wireless.radio0.band='2g'",
        "wireless.radio0.htmode='HE40'",
        "wireless.radio0.channel='6'",
        "wireless.radio0.channels='1 6 11'",
        "wireless.radio0.txpower='12'",
        "wireless.radio0.disabled='1'",
        "wireless.radio0.country='IN'",
        "wireless.radio1=wifi-device",
        "wireless.radio1.band='5g'",
        "wireless.radio1.htmode='VHT40'",
    ]
) + "\n"


def test_radios_go_back_to_defaults():
    lines = factory_radio_lines(RADIOS)
    assert "set wireless.radio0.disabled='0'" in lines
    assert "set wireless.radio0.channel='auto'" in lines
    assert "delete wireless.radio0.channels" in lines
    assert "delete wireless.radio0.txpower" in lines
    assert "set wireless.radio0.htmode='HE20'" in lines
    assert "set wireless.radio1.htmode='VHT80'" in lines
    assert not any("country" in line for line in lines)


def test_radio_lines_are_committed_with_the_network():
    lines, error = factory_network_batch(STATIC_LAN, RADIOS, interface="lan", lan_bridge="br-lan")
    assert error == ""
    assert lines.index("commit network") < lines.index("set wireless.radio0.channel='auto'")
    assert lines[-1] == "commit wireless"


def test_dhcp_server_is_turned_off_on_the_lan_only():
    dhcp = "\n".join(
        [
            "dhcp.lan=dhcp",
            "dhcp.lan.interface='lan'",
            "dhcp.lan.dhcpv6='server'",
            "dhcp.guest=dhcp",
            "dhcp.guest.interface='guest'",
        ]
    ) + "\n"
    lines = factory_dhcp_lines(dhcp, "lan")
    assert lines == ["set dhcp.lan.ignore='1'", "set dhcp.lan.dhcpv6='disabled'", "set dhcp.lan.ra='disabled'", "commit dhcp"]
    off = "dhcp.lan=dhcp\ndhcp.lan.interface='lan'\ndhcp.lan.ignore='1'\ndhcp.lan.dhcpv6='disabled'\ndhcp.lan.ra='disabled'\n"
    assert factory_dhcp_lines(off, "lan") == []


def test_reset_now_runs_on_this_thread(tmp_path):
    runner = _Runner()
    reset, _files = _reset(tmp_path, runner)
    reset.reset_now(lambda body: True)
    assert runner.calls[-1] == ["reboot"]
    assert ["uci", "-q", "show", "dhcp"] in runner.calls
