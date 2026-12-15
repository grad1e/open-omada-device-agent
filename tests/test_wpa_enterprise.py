"""WPA-Enterprise SSIDs with RADIUS.

The SSID item is shaped like the one Observed in the lab (Controller
6.3.0.112): ``radiusAuth.servers`` from the RADIUS profile, ``wpaServer``,
``wpaPort`` and ``wpaKey`` repeating the first server, ``wpaVer``,
``wpaCipher``, ``wpaKeyUpdate`` and ``wpaEntNasid``. Addresses and secrets
are made up.
"""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci import (
    OpenWrtUciAdapter,
    build_uci_batch,
    validate_update,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

SECRET = "lab-radius-secret"  # made up
OTHER = "other-radius-secret"  # made up
MAC = "02:aa:bb:cc:dd:01"


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G, RadioBand.SIX_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_wpa_enterprise": True,
        "supports_radius": True,
        "supports_80211r": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _item(**overrides):
    item = {
        "index": 2,
        "id": 963,
        "ssidName": "corp-lab",
        "operation": 1,
        "securityMode": 2,
        "wpaVer": 2,
        "wpaCipher": 3,
        "pmfMode": 3,
        "wpaKeyUpdate": 0,
        "wpaEntNasid": {"mode": 0},
        "radiusAuth": {"servers": [{"ip": "192.0.2.10", "port": 1812, "pwd": SECRET}]},
        "radiusAccounting": {"enable": False},
        "macAuth": {"enable": False},
        "wpaServer": "192.0.2.10",
        "wpaPort": 1812,
        "wpaKey": SECRET,
        "fastTransition": {"enable11r": False},
    }
    item.update(overrides)
    return item


def _update(key="ssid_2G", radio_id=0, **overrides):
    return parse_config_body({key: {"radioId": radio_id, "ssid": [_item(**overrides)]}})


def _options(update, caps=None, section="openomada_2g_2"):
    batch = build_uci_batch(update, caps or _caps(), device_mac=MAC, device_name="Lab-AP")
    prefix = f"wireless.{section}."
    options = {}
    for line in batch:
        verb, _, rest = line.partition(" ")
        if not rest.startswith(prefix) or "=" not in rest:
            continue
        name, value = rest[len(prefix):].split("=", 1)
        value = value.strip("'")
        if verb == "add_list":
            options.setdefault(name, []).append(value)
        else:
            options[name] = value
    return options


def test_lab_wpa2_enterprise_ssid_is_applied():
    update = _update()

    assert validate_update(update, _caps()) == ()
    options = _options(update)
    assert options["encryption"] == "wpa2+ccmp"
    assert options["auth_server"] == ["192.0.2.10"]
    assert options["auth_port"] == "1812"
    assert options["auth_secret"] == SECRET
    assert options["nasid"] == "02-AA-BB-CC-DD-01"
    assert options["ieee80211w"] == "0"
    assert "acct_server" not in options
    assert "wpa_group_rekey" not in options


@pytest.mark.parametrize(
    ("version", "cipher", "encryption"),
    [
        (1, 1, "wpa+tkip+ccmp"),
        (1, 3, "wpa+ccmp"),
        (2, 1, "wpa2+tkip+ccmp"),
        (2, 3, "wpa2+ccmp"),
        (3, 1, "wpa-mixed+tkip+ccmp"),
        (3, 3, "wpa-mixed+ccmp"),
        (4, 3, "wpa3-mixed"),
        (4, 6, "wpa3+ccmp"),
        (4, 4, "wpa3+gcmp256"),
        (4, 5, "wpa3-192"),
    ],
)
def test_every_wpa_mode_maps_to_openwrt(version, cipher, encryption):
    update = _update(wpaVer=version, wpaCipher=cipher, pmfMode=1 if version == 4 else 3)
    caps = _caps(supports_wpa3_enterprise_192=True)

    assert validate_update(update, caps) == ()
    assert _options(update, caps)["encryption"] == encryption


def test_wpa3_transition_on_6ghz_is_wpa3_only():
    update = _update(key="ssid_6G", radio_id=2, wpaVer=4, wpaCipher=3, pmfMode=2)

    assert _options(update, section="openomada_6g_2")["encryption"] == "wpa3+ccmp"


def test_wpa3_192_needs_suite_b():
    errors = validate_update(_update(wpaVer=4, wpaCipher=5, pmfMode=1), _caps())

    assert any("Suite-B 192" in error for error in errors)


def test_unknown_mode_codes_are_refused():
    errors = validate_update(_update(wpaVer=4, wpaCipher=1), _caps())

    assert any("unsupported WPA-Enterprise mode (wpaVer 4, wpaCipher 1)" in error for error in errors)


def test_without_full_wpad_it_is_refused_and_not_opened():
    errors = validate_update(_update(), _caps(supports_wpa_enterprise=False))

    assert any("needs hostapd with EAP" in error for error in errors)


def test_pmf_and_group_rekey():
    options = _options(_update(pmfMode=1, wpaKeyUpdate=3600))

    assert options["ieee80211w"] == "2"
    assert options["wpa_group_rekey"] == "3600"


def test_group_rekey_out_of_range_is_refused():
    errors = validate_update(_update(wpaKeyUpdate=10), _caps())

    assert any("group key update period 10 s" in error for error in errors)


def test_wpa_v1_gets_no_pmf():
    assert "ieee80211w" not in _options(_update(wpaVer=1, pmfMode=2))


@pytest.mark.parametrize(
    ("nas", "expected"),
    [
        ({"mode": 0}, "02-AA-BB-CC-DD-01"),
        ({"mode": 1}, "Lab-AP"),
        ({"mode": 2, "nasid": "lab-nas-1"}, "lab-nas-1"),
    ],
)
def test_nas_identifier(nas, expected):
    assert _options(_update(wpaEntNasid=nas))["nasid"] == expected


@pytest.mark.parametrize("nas", [{"mode": 2}, {"mode": 2, "nasid": ""}, {"mode": 7}])
def test_bad_nas_identifier_is_refused(nas):
    assert validate_update(_update(wpaEntNasid=nas), _caps()) != ()


def test_several_servers_with_the_same_port_and_secret():
    servers = [
        {"ip": "192.0.2.10", "port": 1812, "pwd": SECRET},
        {"ip": "radius2.example.test", "port": 1812, "pwd": SECRET},
    ]
    update = _update(radiusAuth={"servers": servers})

    assert validate_update(update, _caps()) == ()
    assert _options(update)["auth_server"] == ["192.0.2.10", "radius2.example.test"]


def test_servers_with_different_secrets_are_refused_without_echoing_them():
    servers = [
        {"ip": "192.0.2.10", "port": 1812, "pwd": SECRET},
        {"ip": "192.0.2.11", "port": 1812, "pwd": OTHER},
    ]
    errors = validate_update(_update(radiusAuth={"servers": servers}), _caps())

    assert any("different ports or secrets" in error for error in errors)
    assert not any(SECRET in error or OTHER in error for error in errors)


@pytest.mark.parametrize(
    "server",
    [
        {"ip": "192.0.2.10", "port": 1812, "pwd": ""},
        {"ip": "192.0.2.10", "port": 0, "pwd": SECRET},
        {"ip": "bad host;reboot", "port": 1812, "pwd": SECRET},
        {"ip": "192.0.2.10", "port": 1812, "pwd": "line\nbreak"},
    ],
)
def test_bad_server_is_refused(server):
    errors = validate_update(_update(radiusAuth={"servers": [server]}, wpaServer=None), _caps())

    assert errors
    assert not any("line\nbreak" in error for error in errors)


def test_legacy_wpa_server_fields_are_used_without_a_server_list():
    update = _update(radiusAuth={"enable": True})

    assert validate_update(update, _caps()) == ()
    assert _options(update)["auth_server"] == ["192.0.2.10"]


def test_no_server_at_all_is_refused():
    errors = validate_update(_update(radiusAuth={"servers": []}, wpaServer=None), _caps())

    assert any("without a RADIUS authentication server" in error for error in errors)


def test_accounting_servers_are_applied():
    # Observed (6.3.0.112): radiusAccounting has the same form as radiusAuth.
    accounting = {"enable": True, "servers": [{"ip": "192.0.2.10", "port": 1813, "pwd": SECRET}]}
    options = _options(_update(radiusAccounting=accounting))

    assert options["acct_server"] == ["192.0.2.10"]
    assert options["acct_port"] == "1813"
    assert options["acct_secret"] == SECRET


def test_accounting_on_without_readable_servers_is_refused():
    errors = validate_update(_update(radiusAccounting={"enable": True}), _caps())

    assert any("no accounting server could be read" in error for error in errors)


def test_mac_authentication_on_enterprise_is_refused():
    errors = validate_update(_update(macAuth={"enable": True}), _caps())

    assert any("RADIUS MAC authentication is not supported on a WPA-Enterprise SSID" in error for error in errors)


def test_fast_roaming_uses_ft_eap_key_holders():
    update = _update(fastTransition={"enable11r": True, "mobilityDomain": "a1b2", "keyRrb": "00" * 16})
    batch = build_uci_batch(update, _caps(), device_mac=MAC)

    assert "set wireless.openomada_2g_2.ieee80211r='1'" in batch
    assert "set wireless.openomada_2g_2.ft_psk_generate_local='0'" in batch
    assert any(".r0kh=" in line for line in batch)


def test_secret_is_not_in_repr():
    update = _update()

    assert SECRET not in repr(update)


class _Runner:
    def __init__(self):
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if tuple(args[:3]) == ("uci", "-q", "show"):
            return CommandResult(0, "", "")
        return CommandResult(0, "", "")


def test_adapter_writes_the_enterprise_ssid():
    runner = _Runner()
    adapter = OpenWrtUciAdapter(runner, device_mac=MAC, device_name="Lab-AP")

    result = adapter.reconcile(_update(), _caps())

    assert result.applied, result.error
    batch = next(text for args, text in runner.calls if args[:3] == ("uci", "-q", "batch"))
    assert "encryption='wpa2+ccmp'" in batch
    assert f"auth_secret='{SECRET}'" in batch


def _detect(succeeding, env=None):
    from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities

    return detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt", **(env or {})},
        command_exists=lambda name: f"/usr/sbin/{name}" if name in {"uci", "ubus", "hostapd"} else None,
        command_output=lambda args: None,
        command_succeeds=lambda args: args in succeeding,
    )


EAP = ("hostapd", "-veap")
SUITE_B = ("hostapd", "-vsuiteb192")


def test_capability_follows_hostapd_eap():
    full = _detect({EAP, SUITE_B})
    basic = _detect(set())

    assert full.supports_wpa_enterprise and full.supports_radius
    assert full.supports_wpa3_enterprise_192
    assert not basic.supports_wpa_enterprise and not basic.supports_radius


def test_capability_switches_turn_it_off():
    caps = _detect({EAP}, {"OMADA_CAP_WPA_ENTERPRISE": "false"})

    assert not caps.supports_wpa_enterprise


def test_stale_wpad_daemon_turns_eap_off(caplog):
    from open_omada_device_agent.adapters.outbound.openwrt.capabilities import STALE_WPAD_PROBE

    caps = _detect({EAP, SUITE_B, STALE_WPAD_PROBE})

    assert not caps.supports_wpa_enterprise
    assert not caps.supports_wpa3_enterprise_192
    assert "/etc/init.d/wpad restart" in caplog.text


def test_suite_b_switch_turns_192_bit_off():
    caps = _detect({EAP, SUITE_B}, {"OMADA_CAP_WPA3_ENTERPRISE_192": "false"})

    assert caps.supports_wpa_enterprise
    assert not caps.supports_wpa3_enterprise_192


def test_stale_probe_counts_only_wpad_and_hostapd():
    from open_omada_device_agent.adapters.outbound.openwrt.capabilities import STALE_WPAD_PROBE

    script = STALE_WPAD_PROBE[2]
    assert "/(wpad|hostapd) [(]deleted[)]$" in script
    assert "ujail" not in script


@pytest.mark.parametrize(
    ("cipher", "pmf", "expected"),
    [
        (3, 3, None),  # wpa3-mixed: Disable is never written
        (3, 2, "1"),
        (3, 1, "2"),
        (6, 2, None),  # wpa3 only: OpenWrt forces mandatory
        (6, 1, "2"),
    ],
)
def test_wpa3_pmf(cipher, pmf, expected):
    options = _options(_update(wpaVer=4, wpaCipher=cipher, pmfMode=pmf))

    assert options.get("ieee80211w") == expected


@pytest.mark.parametrize(
    ("fast_transition", "caps", "message"),
    [
        ({"enable11r": True, "mobilityDomain": "", "keyRrb": "00" * 16}, {}, "4-digit hex mobility domain"),
        ({"enable11r": True, "mobilityDomain": "zz12"}, {}, "4-digit hex mobility domain"),
        ({"enable11r": True, "mobilityDomain": "a1b2", "keyRrb": "abc"}, {}, "not 32 or 64 hex digits"),
        ({"enable11r": True, "mobilityDomain": "a1b2"}, {"supports_80211r": False}, "802.11r capability is disabled"),
    ],
)
def test_fast_roaming_refusals(fast_transition, caps, message):
    errors = validate_update(_update(fastTransition=fast_transition), _caps(**caps))

    assert any(message in error for error in errors)


def test_fast_roaming_is_ignored_for_wpa_v1():
    update = _update(wpaVer=1, fastTransition={"enable11r": True, "mobilityDomain": ""})

    assert validate_update(update, _caps()) == ()
    assert "ieee80211r" not in _options(update)


def test_legacy_wpa_server_without_port_uses_1812():
    update = _update(radiusAuth={"enable": True}, wpaPort=None)

    assert _options(update)["auth_port"] == "1812"


# RADIUS profile options. Interim Update and CoA as Observed in the lab;
# RadSec and Proxy field names Inferred from the controller's message classes.
COA_SECRET = "made-up-coa-secret"  # not a real secret
ACCOUNTING = {
    "enable": True,
    "servers": [{"ip": "192.0.2.10", "port": 1813, "pwd": SECRET}],
    "updateEnable": True,
    "updateInterval": 120,
}


def test_interim_update_is_applied():
    options = _options(_update(radiusAccounting=ACCOUNTING))

    assert options["acct_interval"] == "120"


def test_interim_update_off_writes_nothing():
    options = _options(_update(radiusAccounting={**ACCOUNTING, "updateEnable": False}))

    assert "acct_interval" not in options


@pytest.mark.parametrize("interval", [30, 90000])
def test_interim_update_out_of_range_is_refused(interval):
    errors = validate_update(_update(radiusAccounting={**ACCOUNTING, "updateInterval": interval}), _caps())

    assert any("interim update period" in error for error in errors)


def test_coa_is_refused_when_its_switch_is_off():
    errors = validate_update(_update(radiusCoa={"servers": [{"pwd": COA_SECRET}]}), _caps())

    assert any("OMADA_CAP_RADIUS_COA=false" in error for error in errors)


def test_coa_capability_follows_hostapd_eap():
    assert _detect({EAP}).supports_radius_coa
    assert not _detect({EAP}, {"OMADA_CAP_RADIUS_COA": "false"}).supports_radius_coa
    assert not _detect(set(), {"OMADA_CAP_RADIUS_COA": "true"}).supports_radius_coa


def test_coa_is_applied_for_the_first_auth_server():
    update = _update(radiusCoa={"servers": [{"pwd": COA_SECRET}]})
    caps = _caps(supports_radius_coa=True)

    assert validate_update(update, caps) == ()
    options = _options(update, caps)
    # hostapd listens on a local port; the agent relays port 3799 to it.
    assert options["dae_client"] == "127.0.0.1"
    assert options["openomada_coa_client"] == "192.0.2.10"
    assert options["dae_secret"] == COA_SECRET
    assert options["dae_port"] == "3800"
    assert COA_SECRET not in repr(update)


def test_coa_off_writes_nothing():
    assert "dae_client" not in _options(_update())
    assert "dae_client" not in _options(_update(radiusCoa={"servers": []}))


def test_coa_without_password_is_refused():
    errors = validate_update(_update(radiusCoa={"servers": [{"pwd": ""}]}), _caps(supports_radius_coa=True))

    assert any("RADIUS CoA is on, but it has no password" in error for error in errors)


def test_coa_with_a_host_name_server_is_refused():
    update = _update(
        radiusAuth={"servers": [{"ip": "radius.example.test", "port": 1812, "pwd": SECRET}]},
        radiusCoa={"servers": [{"pwd": COA_SECRET}]},
    )

    errors = validate_update(update, _caps(supports_radius_coa=True))

    assert any("first authentication server as an IP address" in error for error in errors)
    assert not any(COA_SECRET in error for error in errors)


@pytest.mark.parametrize("section", ["radiusAuth", "radiusAccounting"])
def test_radsec_is_refused(section):
    servers = [{"ip": "192.0.2.10", "port": 2083, "pwd": SECRET, "radSecEnable": True}]
    overrides = {section: {"enable": True, "servers": servers}}

    errors = validate_update(_update(**overrides), _caps())

    assert any("RadSec" in error for error in errors)


def test_radsec_false_is_accepted():
    servers = [{"ip": "192.0.2.10", "port": 1812, "pwd": SECRET, "radSecEnable": False}]

    assert validate_update(_update(radiusAuth={"servers": servers}), _caps()) == ()


@pytest.mark.parametrize(
    "overrides",
    [
        {"radiusAuth": {"servers": [{"ip": "192.0.2.10", "port": 1812, "pwd": SECRET}], "proxyId": "p1"}},
        {"radiusAccounting": {**ACCOUNTING, "proxyPort": 1814}},
        {"radiusCoa": {"servers": [{"pwd": COA_SECRET}], "proxyId": "p1"}},
    ],
)
def test_radius_proxy_is_refused_when_its_switch_is_off(overrides):
    errors = validate_update(_update(**overrides), _caps())

    assert any("RADIUS Proxy" in error for error in errors)


def test_vlan_assignment_lets_hostapd_place_clients_on_their_vlan():
    update = _update(dyVlanMode=1)
    caps = _caps(supports_dynamic_vlan=True)

    assert validate_update(update, caps) == ()
    options = _options(update, caps)
    assert options["dynamic_vlan"] == "1"
    assert options["vlan_tagged_interface"] == "br-lan"
    assert options["vlan_bridge"] == "br-ovlan"
    assert options["vlan_naming"] == "0"
    # Clients without a RADIUS VLAN stay on the SSID's own network.
    assert options["network"] == "lan"


def test_no_vlan_assignment_writes_no_dynamic_vlan():
    options = _options(_update(dyVlanMode=0), _caps(supports_dynamic_vlan=True))

    assert "dynamic_vlan" not in options


@pytest.mark.parametrize(
    ("overrides", "caps", "message"),
    [
        ({"dyVlanMode": 1}, {}, "dynamic VLAN requested but platform capability is disabled"),
        ({"dyVlanMode": 2}, {"supports_dynamic_vlan": True}, "unsupported dyVlanMode 2"),
        (
            {"dyVlanMode": 1, "securityMode": 3, "pskKey": "network-passphrase"},
            {"supports_dynamic_vlan": True},
            "dynamic VLAN is only supported with WPA-Enterprise, MAC authentication or PPSK",
        ),
    ],
)
def test_vlan_assignment_is_refused_when_it_cannot_apply(overrides, caps, message):
    assert message in validate_update(_update(**overrides), _caps(**caps))


def test_interim_update_on_without_interval_is_refused():
    accounting = {key: value for key, value in ACCOUNTING.items() if key != "updateInterval"}

    errors = validate_update(_update(radiusAccounting=accounting), _caps())

    assert any("no interval was sent" in error for error in errors)


def _two_band_update(**overrides):
    return parse_config_body(
        {
            "ssid_2G": {"radioId": 0, "ssid": [_item(**overrides)]},
            "ssid_5G": {"radioId": 1, "ssid": [_item(**overrides)]},
        }
    )


def _coa_ports(batch):
    return {line.split(".")[1]: line.split("=")[1].strip("'") for line in batch if ".dae_port=" in line}


def test_each_radio_gets_its_own_coa_port():
    # hostapd crashed when two SSID sections listened on the same CoA port,
    # and each listener finds only its own clients (Observed: lab, OpenWrt
    # 25.12.6).
    update = _two_band_update(radiusCoa={"servers": [{"pwd": COA_SECRET}]})
    caps = _caps(supports_radius_coa=True)

    batch = build_uci_batch(update, caps, device_mac=MAC, device_name="Lab-AP")

    assert validate_update(update, caps) == ()
    assert _coa_ports(batch) == {"openomada_2g_2": "3800", "openomada_5g_2": "3801"}


def test_a_kept_section_moves_to_a_local_coa_port():
    update = _update(radiusCoa={"servers": [{"pwd": COA_SECRET}]})
    state = {
        "openomada_5g_7": {
            ".type": "wifi-iface",
            "openomada_managed": "1",
            "device": "radio1",
            "ssid": "LabOther",
            "dae_client": "192.0.2.10",
            "dae_secret": COA_SECRET,
            "dae_port": "3799",
        }
    }

    batch = build_uci_batch(
        update, _caps(supports_radius_coa=True), wireless_state=state, device_mac=MAC, device_name="Lab-AP"
    )

    assert _coa_ports(batch) == {"openomada_2g_2": "3800", "openomada_5g_7": "3801"}
    assert "set wireless.openomada_5g_7.dae_client='127.0.0.1'" in batch
    assert "set wireless.openomada_5g_7.openomada_coa_client='192.0.2.10'" in batch


def test_a_kept_section_on_its_local_port_is_left_alone():
    update = _update(radiusCoa={"servers": [{"pwd": COA_SECRET}]})
    state = {
        "openomada_5g_7": {
            ".type": "wifi-iface",
            "openomada_managed": "1",
            "device": "radio1",
            "dae_client": "127.0.0.1",
            "dae_secret": COA_SECRET,
            "dae_port": "3801",
            "openomada_coa_client": "192.0.2.10",
        }
    }

    batch = build_uci_batch(
        update, _caps(supports_radius_coa=True), wireless_state=state, device_mac=MAC, device_name="Lab-AP"
    )

    assert not any(line.startswith("set wireless.openomada_5g_7.") for line in batch)
