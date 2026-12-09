"""A radio's client count is the sum over its SSIDs."""
import json

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    collect_openwrt_wireless_inform,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities

from fakes import drop_ubus_timeout

STATUS = {
    "radio0": {
        "config": {"channel": 36, "htmode": "VHT80", "band": "5g"},
        "interfaces": [
            {"ifname": "phy0-ap0", "section": "openomada_5g_1", "config": {"ssid": "staff", "mode": "ap"}},
            {"ifname": "phy0-ap1", "section": "openomada_5g_2", "config": {"ssid": "guest", "mode": "ap"}},
        ],
    }
}
CLIENTS = {
    "phy0-ap0": ["02:aa:bb:cc:dd:01", "02:aa:bb:cc:dd:02"],
    "phy0-ap1": ["02:aa:bb:cc:dd:03", "02:aa:bb:cc:dd:04", "02:aa:bb:cc:dd:05"],
}


class _Runner:
    def run(self, args, *, input_text=None):
        args = drop_ubus_timeout(args)
        command = tuple(args)
        if command[:2] == ("ubus", "call") and command[2].startswith("hostapd."):
            macs = CLIENTS[command[2].removeprefix("hostapd.")]
            return CommandResult(returncode=0, stdout=json.dumps({"clients": {mac: {} for mac in macs}}))
        if command[0] == "ubus":
            return CommandResult(returncode=0, stdout=json.dumps(STATUS))
        return CommandResult(returncode=1)


def test_radio_client_count_adds_up_all_ssids():
    caps = PlatformCapabilities(platform="openwrt", has_ubus=True)

    payload = collect_openwrt_wireless_inform(capabilities=caps, runner=_Runner())

    assert [item["clntNum"] for item in payload["ssidStats_5G"]] == [2, 3]
    assert payload["wSettings_5G"]["staNum"] == 5
