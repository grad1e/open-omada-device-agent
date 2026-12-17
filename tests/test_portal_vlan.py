"""A portal SSID may not put clients on a VLAN: openNDS would never see them."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

CAPS = PlatformCapabilities(
    platform="openwrt",
    has_uci=True,
    radio_bands=(RadioBand.TWO_G,),
    max_ssids=4,
    supports_wlan_config=True,
    supports_wpa2_psk=True,
    supports_portal=True,
    supports_ssid_vlan=True,
    supports_dynamic_vlan=True,
    supports_ppsk=True,
)
RADIOS = "wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n"
OLD_SECTION = (
    "wireless.openomada_2g_1=wifi-iface\n"
    "wireless.openomada_2g_1.openomada_managed='1'\n"
    "wireless.openomada_2g_1.network='openomada_vlan30'\n"
    "wireless.openomada_2g_1.encryption='none'\n"
)


class Runner:
    def __init__(self, show=RADIOS):
        self.show = show
        self.batches = []

    def run(self, args, *, input_text=None):
        if list(args[:3]) == ["uci", "-q", "show"]:
            return CommandResult(0, self.show, "")
        if list(args) == ["uci", "-q", "batch"]:
            self.batches.append(input_text)
        return CommandResult(0, "", "")


def _apply(runner, **ssid):
    item = {"index": 1, "id": 1, "ssidName": "guest-lab", "securityMode": 0, "operation": 1, **ssid}
    update = parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [item]}})
    return OpenWrtUciAdapter(runner, portal_network="guest").reconcile(update, CAPS)


@pytest.mark.parametrize(
    ("ssid", "reason"),
    [
        ({"vlanId": 30}, "VLAN 30"),
        ({"dyVlanMode": 1}, "a VLAN from RADIUS"),
        (
            {
                "securityMode": 4,
                "dyVlanMode": 1,
                "pskVer": 2,
                "pskCipher": 3,
                "ppsk": {"psks": [{"pwd": "made-up-key-1"}, {"pwd": "made-up-key-2", "vlan": 20}]},
            },
            "a VLAN on a PPSK key",
        ),
    ],
)
def test_portal_with_a_vlan_is_refused_and_writes_nothing(ssid, reason):
    runner = Runner()
    result = _apply(runner, portal=True, **ssid)
    assert not result.applied
    assert f"{reason} together with a portal is not supported" in result.error
    assert runner.batches == []


def test_portal_without_a_vlan_goes_on_the_portal_network():
    runner = Runner()
    assert _apply(runner, portal=True).applied
    assert "set wireless.openomada_2g_1.network='guest'" in runner.batches[0]


def test_vlan_without_a_portal_still_works():
    runner = Runner()
    assert _apply(runner, vlanId=30).applied
    assert "set wireless.openomada_2g_1.network='openomada_vlan30'" in runner.batches[0]


def test_open_portal_ssid_an_older_agent_put_on_a_vlan_is_removed():
    runner = Runner(RADIOS + OLD_SECTION)
    result = _apply(runner, portal=True, vlanId=30)
    assert not result.applied
    assert "delete wireless.openomada_2g_1" in runner.batches[0]


PSK_SECTION = OLD_SECTION.replace("encryption='none'", "encryption='psk2'")
PSK = {"securityMode": 3, "pskVer": 2, "pskCipher": 3, "pskKey": "made-up-key-1"}


def test_portal_ssid_with_a_password_on_a_vlan_is_removed():
    runner = Runner(RADIOS + PSK_SECTION)
    result = _apply(runner, portal=True, vlanId=30, **PSK)
    assert not result.applied and result.changed
    assert "delete wireless.openomada_2g_1\n" in runner.batches[0]


def test_portal_ssid_with_a_ppsk_key_on_a_vlan_is_removed_with_its_keys():
    station = "wireless.openomada_ppsk_2g_1_0"
    runner = Runner(
        RADIOS + PSK_SECTION.replace("openomada_vlan30", "guest")
        + f"{station}=wifi-station\n{station}.openomada_managed='1'\n"
        f"{station}.openomada_iface='openomada_2g_1'\n{station}.vid='20'\n"
    )
    _apply(runner, portal=True, vlanId=30, **PSK)
    assert "delete wireless.openomada_2g_1\n" in runner.batches[0]
    assert f"delete {station}" in runner.batches[0]


@pytest.mark.parametrize(("section", "ssid"), [(PSK_SECTION, PSK), (OLD_SECTION, {})])
def test_a_working_portal_ssid_stays_when_a_vlan_is_refused(section, ssid):
    runner = Runner(RADIOS + section.replace("openomada_vlan30", "guest"))
    assert not _apply(runner, portal=True, vlanId=30, **ssid).applied
    assert runner.batches == []


@pytest.mark.parametrize(("portal_network", "moved"), [("guest", False), ("", False), ("", True)])
def test_the_portal_check_looks_at_the_network_the_ssid_joins(portal_network, moved):
    """With a management VLAN, an untagged SSID does not join ``lan``."""
    network = "network.lan=interface\nnetwork.lan.device='br-lan'\n"
    if moved:
        network += "network.lan.openomada_mvlan_device='br-lan'\n"

    class Networks(Runner):
        def run(self, args, *, input_text=None):
            if list(args) == ["uci", "-q", "show", "network"]:
                return CommandResult(0, network)
            return super().run(args, input_text=input_text)

    runner = Networks()
    adapter = OpenWrtUciAdapter(runner, portal_network=portal_network)
    expected = portal_network or ("openomada_untagged" if moved else "lan")
    assert adapter.portal_ssid_network() == expected
    ssid = {"index": 1, "id": 1, "ssidName": "guest-lab", "securityMode": 0, "operation": 1, "portal": True}
    update = parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [ssid]}})
    assert adapter.reconcile(update, CAPS).applied
    assert f".network='{expected}'" in runner.batches[0]
