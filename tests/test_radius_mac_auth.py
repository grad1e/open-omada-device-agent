"""RADIUS MAC authentication (``macAuth``) on open and WPA-Personal SSIDs.

The ``macAuth`` section is shaped like the one Observed in the lab
(Controller 6.3.0.112, MAC-Based Authentication with a RADIUS profile).
Addresses, names and secrets are made up.
"""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter, build_uci_batch, validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

SECRET = "lab-mac-auth-secret"  # made up
ACCT = "lab-mac-acct-secret"  # made up
PSK = "made-up-passphrase-1"  # made up
SECTION = "openomada_2g_4"


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_radius": True,
        "supports_radius_mac_auth": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _mac_auth(**overrides):
    data = {
        "enable": True,
        "ip": "192.0.2.10",
        "port": 1812,
        "pwd": SECRET,
        "macFmt": 0,
        "emptyPwd": False,
        "macFailOver": False,
        "authType": 0,
        "acctEnable": True,
        "acctIp": "192.0.2.10",
        "acctPort": 1813,
        "acctPwd": ACCT,
        "acctUpdateEnable": True,
        "acctUpdateInterval": 120,
        "requireMessageAuthenticator": 0,
        "radiusServer": [{"ip": "192.0.2.10", "port": 1812, "pwd": SECRET}],
        "radiusAcctServer": [{"ip": "192.0.2.10", "port": 1813, "pwd": ACCT}],
    }
    data.update(overrides)
    return data


def _update(mac_auth=None, **overrides):
    item = {
        "index": 4,
        "id": 1004,
        "ssidName": "LabMacAuth",
        "operation": 1,
        "securityMode": 0,
        "macAuth": _mac_auth() if mac_auth is None else mac_auth,
    }
    item.update(overrides)
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


def _options(update, caps=None):
    prefix = f"wireless.{SECTION}."
    options = {}
    for line in build_uci_batch(update, caps or _caps()):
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


def test_open_ssid_gets_radius_servers_for_mac_authentication():
    update = _update()

    assert validate_update(update, _caps()) == ()
    options = _options(update)
    assert options["encryption"] == "none"
    assert options["auth_server"] == ["192.0.2.10"]
    assert options["auth_port"] == "1812"
    assert options["auth_secret"] == SECRET
    assert options["acct_server"] == ["192.0.2.10"]
    assert options["acct_port"] == "1813"
    assert options["acct_secret"] == ACCT
    assert options["acct_interval"] == "120"
    assert "nasid" not in options


def test_wpa_personal_ssid_keeps_its_key_and_gets_mac_authentication():
    update = _update(securityMode=3, pskVer=2, pskCipher=3, pskKey=PSK)

    assert validate_update(update, _caps()) == ()
    options = _options(update)
    assert options["encryption"].startswith("psk2")
    assert options["key"] == PSK
    assert options["auth_server"] == ["192.0.2.10"]


def test_top_level_server_is_used_without_a_server_list():
    update = _update(_mac_auth(radiusServer=None, radiusAcctServer=None, acctEnable=False))

    options = _options(update)
    assert options["auth_server"] == ["192.0.2.10"]
    assert "acct_server" not in options


def test_nas_id_is_written_when_set():
    options = _options(_update(_mac_auth(nasId="lab-nas-2")))

    assert options["nasid"] == "lab-nas-2"


def test_off_writes_nothing():
    update = _update({"enable": False})

    assert update.wlans[0].security.radius_mac_auth is None
    assert "auth_server" not in _options(update)


def test_secrets_stay_out_of_repr():
    auth = _update().wlans[0].security.radius_mac_auth

    assert SECRET not in repr(auth)
    assert ACCT not in repr(auth)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"macFmt": 2}, "MAC Address Format aa:bb:cc:dd:ee:ff is not supported"),
        ({"macFmt": 5}, "MAC Address Format AA:BB:CC:DD:EE:FF is not supported"),
        ({"emptyPwd": True}, "empty password is not supported"),
        ({"authType": 1}, "LDAP is not supported"),
        ({"proxyId": "abc"}, "RADIUS Proxy"),
        ({"radiusServer": [], "ip": None}, "without a RADIUS server"),
        ({"acctUpdateInterval": 30}, "outside 60-86400"),
        ({"radiusServer": [{"ip": "192.0.2.10", "port": 1812, "pwd": ""}]}, "has no shared secret"),
    ],
)
def test_settings_openwrt_cannot_apply_are_refused(overrides, message):
    errors = validate_update(_update(_mac_auth(**overrides)), _caps())

    assert any(message in error for error in errors), errors


def test_ppsk_ssid_with_mac_authentication_is_refused():
    errors = validate_update(_update(securityMode=4), _caps(supports_ppsk=True))

    assert any("only supported on open and WPA-Personal SSIDs" in error for error in errors)


def test_portal_ssid_with_mac_authentication_is_refused():
    update = _update()
    wlan = update.wlans[0]
    portal = type(wlan.portal)(enabled=True)
    update = type(update)(**{**update.__dict__, "wlans": (type(wlan)(**{**wlan.__dict__, "portal": portal}),)})

    errors = validate_update(update, _caps(supports_portal=True))
    assert any("together with a portal" in error for error in errors)


def test_capability_off_refuses_it():
    errors = validate_update(_update(), _caps(supports_radius_mac_auth=False))

    assert any("OMADA_CAP_RADIUS_MAC_AUTH" in error for error in errors)


def test_vlan_assignment_with_mac_authentication_is_refused():
    errors = validate_update(_update(dyVlanMode=1), _caps(supports_dynamic_vlan=True))

    assert any("VLAN Assignment with MAC authentication is not supported" in error for error in errors)


class _Runner:
    def __init__(self, show):
        self.calls = []
        self.show = show

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.show, "")
        return CommandResult(0, "", "")


def test_open_ssid_whose_mac_authentication_is_refused_is_removed():
    # The SSID is up open from before; MAC authentication with a format
    # OpenWrt cannot send must not leave it open with no MAC check.
    show = (
        f"wireless.{SECTION}=wifi-iface\n"
        f"wireless.{SECTION}.openomada_managed='1'\n"
        f"wireless.{SECTION}.encryption='none'\n"
    )
    runner = _Runner(show)
    result = OpenWrtUciAdapter(runner).reconcile(_update(_mac_auth(macFmt=5)), _caps())

    assert not result.applied
    batches = [text for args, text in runner.calls if args == ("uci", "-q", "batch")]
    assert batches == [f"delete wireless.{SECTION}\ncommit wireless\n"]
