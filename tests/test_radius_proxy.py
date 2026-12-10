"""RADIUS Proxy: the AP sends RADIUS to the controller's RADIUS Proxy Server.

Shapes as Observed in the lab (Controller 6.3.0.112): ``proxyId`` and
``proxyPort`` in ``radiusAuth``, ``radiusAccounting`` and ``macAuth``.
Addresses, ids and secrets are made up.
"""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch, validate_update
from open_omada_device_agent.adapters.outbound.openwrt.uci_security import proxy_attribute
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand, RadiusProxy, RadiusServer
from open_omada_device_agent.shared.domain import SecretValue

SECRET = "made-up-radius-secret"
PROXY_ID = "0123456789abcdef01234567"
CONTROLLER = "192.0.2.1"
SERVER = "192.0.2.10"


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_wpa_enterprise": True,
        "supports_radius": True,
        "supports_radius_mac_auth": True,
        "supports_radius_proxy": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _enterprise(**overrides):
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
        "radiusAuth": {
            "servers": [{"ip": SERVER, "port": 1812, "pwd": SECRET}],
            "proxyId": PROXY_ID,
            "proxyPort": 1912,
        },
        "radiusAccounting": {
            "enable": True,
            "servers": [{"ip": SERVER, "port": 1813, "pwd": SECRET}],
            "updateEnable": True,
            "updateInterval": 120,
            "proxyId": PROXY_ID,
            "proxyPort": 1912,
        },
        "macAuth": {"enable": False},
    }
    item.update(overrides)
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


def _mac_auth():
    item = {
        "index": 4,
        "id": 1004,
        "ssidName": "LabMacAuth",
        "operation": 1,
        "securityMode": 0,
        "macAuth": {
            "enable": True,
            "authType": 0,
            "macFmt": 0,
            "emptyPwd": False,
            "radiusServer": [{"ip": SERVER, "port": 1812, "pwd": SECRET}],
            "acctEnable": False,
            "proxyId": PROXY_ID,
            "proxyPort": 1912,
        },
    }
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


def _options(update, section):
    prefix = f"wireless.{section}."
    options = {}
    for line in build_uci_batch(update, _caps(), controller_host=CONTROLLER):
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


def test_attribute_names_the_profile_and_the_real_server():
    server = RadiusServer(host=SERVER, port=1812, secret=SecretValue(SECRET))
    value = proxy_attribute(RadiusProxy(proxy_id="p1", port=1912), server)

    # Vendor 11863, then sub-attributes 11 (id), 12 (server), 13 (port).
    assert value == "26:x:00002e57" + "0b04" + b"p1".hex() + "0c0c" + SERVER.encode().hex() + "0d06" + "00000714"


def test_enterprise_ssid_sends_radius_to_the_controller():
    update = _enterprise()

    assert validate_update(update, _caps(), CONTROLLER) == ()
    options = _options(update, "openomada_2g_2")
    assert options["auth_server"] == [CONTROLLER]
    assert options["auth_port"] == "1912"
    assert options["auth_secret"] == SECRET
    assert options["radius_auth_req_attr"] == [proxy_attribute(RadiusProxy(PROXY_ID, 1912), _server(1812))]
    assert options["acct_server"] == [CONTROLLER]
    assert options["acct_port"] == "1912"
    assert options["radius_acct_req_attr"] == [proxy_attribute(RadiusProxy(PROXY_ID, 1912), _server(1813))]
    assert options["acct_interval"] == "120"


def test_mac_authentication_goes_through_the_proxy_too():
    update = _mac_auth()

    assert validate_update(update, _caps(), CONTROLLER) == ()
    options = _options(update, "openomada_2g_4")
    assert options["auth_server"] == [CONTROLLER]
    assert options["auth_port"] == "1912"
    assert options["radius_auth_req_attr"] == [proxy_attribute(RadiusProxy(PROXY_ID, 1912), _server(1812))]
    assert "acct_server" not in options


def test_unknown_controller_address_is_refused():
    errors = validate_update(_enterprise(), _caps(), "")

    assert any("controller's IP address" in error for error in errors)


def test_coa_with_proxy_is_refused():
    update = _enterprise(radiusCoa={"servers": [{"pwd": "made-up-coa"}], "proxyId": PROXY_ID, "proxyPort": 1912})

    errors = validate_update(update, _caps(supports_radius_coa=True), CONTROLLER)
    assert any("CoA together with RADIUS Proxy" in error for error in errors)


def test_bad_proxy_id_or_port_is_refused():
    auth = {"servers": [{"ip": SERVER, "port": 1812, "pwd": SECRET}], "proxyId": "bad\nid", "proxyPort": 0}
    errors = validate_update(_enterprise(radiusAuth=auth, radiusAccounting={"enable": False}), _caps(), CONTROLLER)

    assert any("no valid port" in error for error in errors)
    assert any("not plain text" in error for error in errors)


def test_without_proxy_the_real_server_is_used():
    auth = {"servers": [{"ip": SERVER, "port": 1812, "pwd": SECRET}]}
    update = _enterprise(radiusAuth=auth, radiusAccounting={"enable": False})

    options = _options(update, "openomada_2g_2")
    assert options["auth_server"] == [SERVER]
    assert "radius_auth_req_attr" not in options


def _server(port):
    return RadiusServer(host=SERVER, port=port, secret=SecretValue(SECRET))
