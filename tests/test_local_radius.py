"""SSID VLAN pools: the agent's own RADIUS server (local_radius.py).

The pool rule was Observed on an EAP225 (docs/protocol-status.md). MACs,
addresses and secrets are made up.
"""
import hashlib
import socket

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt import radius_packet as radius
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.local_radius import (
    LocalRadiusSection,
    LocalRadiusServer,
    local_radius_ports,
    parse_local_radius,
    pool_vlan,
    with_mac_login,
    with_nas_ip,
    with_pool_vlan,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch, validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import MacFilterState, RadioBand

SECRET = b"made-up-secret"
MAC = "02-AA-BB-CC-DD-01"
POOL = (31, 32, 33, 40)
NONCE = bytes(range(16))
SECTION = "openomada_2g_1"


def _request(identifier=7, *extra, secret=SECRET, mac=MAC):
    attributes = [
        (radius.USER_NAME, b"lab-user"),
        (radius.NAS_IP_ADDRESS, bytes((127, 0, 0, 1))),
        (radius.CALLING_STATION_ID, mac.encode()),
        *extra,
        (radius.MESSAGE_AUTHENTICATOR, bytes(16)),
    ]
    return radius.build_request(identifier, NONCE, attributes, secret)


def _accept(identifier=7, *attributes, code=radius.ACCESS_ACCEPT, secret=SECRET):
    return radius.build_reply(
        code, identifier, NONCE, [*attributes, (radius.MESSAGE_AUTHENTICATOR, bytes(16))], secret
    )


def _vlan(packet):
    value = radius.first(radius.parse(packet)[3], radius.TUNNEL_PRIVATE_GROUP_ID)
    return None if value is None else int(value)


# --- packets ------------------------------------------------------------

@pytest.mark.parametrize(
    "packet",
    [b"", b"\x01\x02\x00\x14", bytes(20), b"\x01\x01\x00\x16" + bytes(16) + b"\x01\x09", b"\x01\x01\x00\x15" + bytes(17)],
)
def test_broken_packets_are_refused(packet):
    with pytest.raises(radius.InvalidRadiusPacket):
        radius.parse(packet)


def test_reply_is_signed_as_rfc_2865_says():
    packet = radius.build_reply(radius.ACCESS_ACCEPT, 7, NONCE, [(radius.USER_NAME, b"a")], SECRET)

    assert packet[4:20] == hashlib.md5(packet[:4] + NONCE + packet[20:] + SECRET).digest()
    assert radius.reply_is_valid(packet, NONCE, SECRET)
    assert not radius.reply_is_valid(packet, NONCE, b"other")


def test_a_changed_message_authenticator_is_not_valid():
    packet = radius._build(  # right response authenticator, wrong message authenticator
        2, 7, NONCE, [(radius.MESSAGE_AUTHENTICATOR, bytes(16))]
    )
    packet = packet[:4] + hashlib.md5(packet + SECRET).digest() + packet[20:]

    assert not radius.reply_is_valid(packet, NONCE, SECRET)


# --- pool rule ----------------------------------------------------------

@pytest.mark.parametrize(
    ("mac", "vlan"),
    [("02aabbccdd00", 40), ("02aabbccdd01", 31), ("02aabbccdd02", 32), ("02aabbccdd03", 33)],
)
def test_the_vlan_depends_on_the_mac_as_on_an_eap(mac, vlan):
    assert pool_vlan(bytes.fromhex(mac), POOL) == vlan


# --- replies ------------------------------------------------------------

def _section(**overrides):
    values = {"port": 1, "pool": POOL, "servers": (("192.0.2.10", 1812),), "secret": SECRET, **overrides}
    return LocalRadiusSection(**values)


def test_the_pool_vlan_is_added_to_the_servers_yes():
    reply = with_pool_vlan(_accept(), _request(), _section())

    assert _vlan(reply) == 31
    assert radius.reply_is_valid(reply, NONCE, SECRET)


@pytest.mark.parametrize(("server_vlan", "expected"), [(True, 45), (False, 31)])
def test_the_servers_vlan_stays_only_with_vlan_assignment(server_vlan, expected):
    reply = with_pool_vlan(_accept(7, *radius.vlan_attributes(45)), _request(), _section(server_vlan=server_vlan))

    assert _vlan(reply) == expected


def test_a_no_is_passed_on_as_it_is():
    reject = _accept(code=3)

    assert with_pool_vlan(reject, _request(), _section()) == reject


def test_a_forged_yes_is_not_signed_again():
    assert with_pool_vlan(_accept(secret=b"guess"), _request(), _section()) is None


def test_the_request_names_the_ap_and_stays_valid():
    changed = with_nas_ip(_request(), "192.0.2.5", SECRET)
    attributes = radius.parse(changed)[3]

    assert radius.first(attributes, radius.NAS_IP_ADDRESS) == bytes((192, 0, 2, 5))
    # The same signature as a request made with that address from the start.
    plain = [(kind, value) for kind, value in attributes if kind != radius.MESSAGE_AUTHENTICATOR]
    again = radius.build_request(7, NONCE, [*plain, (radius.MESSAGE_AUTHENTICATOR, bytes(16))], SECRET)
    assert changed == again
    assert with_nas_ip(_request(), "2001:db8::5", SECRET) == _request()


def _password(packet):
    """User-Password in clear, as the server reads it (RFC 2865, 5.2)."""
    _, _, previous, attributes = radius.parse(packet)
    hidden, clear = radius.first(attributes, radius.USER_PASSWORD), b""
    for at in range(0, len(hidden), 16):
        mask = hashlib.md5(SECRET + previous).digest()
        previous = hidden[at:at + 16]
        clear += bytes(a ^ b for a, b in zip(previous, mask, strict=True))
    return clear.rstrip(b"\0")


def _mac_check():
    name = b"02aabbccdd01"
    password = radius.encrypt_password(name, NONCE, SECRET)
    attributes = [(radius.USER_NAME, name), (radius.USER_PASSWORD, password), (radius.MESSAGE_AUTHENTICATOR, bytes(16))]
    return radius.build_request(7, NONCE, attributes, SECRET)


@pytest.mark.parametrize(
    ("code", "name"),
    [
        (0, b"02aabbccdd01"),
        (1, b"02-aa-bb-cc-dd-01"),
        (2, b"02:aa:bb:cc:dd:01"),
        (3, b"02AABBCCDD01"),
        (4, b"02-AA-BB-CC-DD-01"),
        (5, b"02:AA:BB:CC:DD:01"),
    ],
)
@pytest.mark.parametrize("empty", [False, True])
def test_a_mac_check_uses_the_format_the_controller_asks_for(code, name, empty):
    changed = with_mac_login(_mac_check(), _section(mac_format=code, empty_password=empty))

    assert radius.first(radius.parse(changed)[3], radius.USER_NAME) == name
    assert _password(changed) == (b"" if empty else name)


def test_a_login_with_eap_keeps_its_name():
    request = _request(7, (radius.EAP_MESSAGE, b"x"))

    assert with_mac_login(request, _section(mac_format=5)) == request


# --- settings and sockets -----------------------------------------------

class _Runner:
    def __init__(self, uci):
        self.uci = uci
        self.calls = 0

    def run(self, args, **_):
        self.calls += 1
        return CommandResult(0, self.uci)


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _uci(port, *extra):
    options = {"openomada_managed": "1", "auth_port": str(port), "auth_secret": SECRET.decode(), **dict(extra)}
    options.setdefault("openomada_radius_pool", "31-33 40")
    return "\n".join(f"wireless.{SECTION}.{name}='{value}'" for name, value in options.items())


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(uci, **options):
        config = tmp_path / "wireless"
        config.write_text("x")
        server = LocalRadiusServer(runner=_Runner(uci), config=config, **options)
        servers.append(server)
        server.sync()
        return server

    yield start
    for server in servers:
        server.close()


def _udp(timeout=2.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(timeout)
    return sock


def test_a_mac_check_is_answered_with_the_vlan(serve):
    port = _free_port()
    server = serve(_uci(port))
    with _udp() as hostapd:
        hostapd.sendto(_request(), ("127.0.0.1", port))
        server.step(1)
        reply = hostapd.recv(4096)

    assert reply[0] == radius.ACCESS_ACCEPT
    assert _vlan(reply) == 31
    assert radius.reply_is_valid(reply, NONCE, SECRET)


def test_settings_are_read_again_only_when_the_file_changed(serve, tmp_path):
    server = serve(_uci(_free_port()))
    server.sync()
    assert server._runner.calls == 1

    server._runner.uci = ""
    (tmp_path / "wireless").write_text("changed")
    server.sync()
    assert server._listeners == {}


def test_a_silent_server_is_left_after_one_try(serve):
    now = [0.0]
    with _udp(0.1) as silent, _udp() as backup, _udp() as hostapd:
        # Picked after the sockets above, so none of them can get this port.
        port = _free_port()
        real = {"192.0.2.10": silent, "192.0.2.11": backup}

        def connect(address):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(real[address[0]].getsockname())
            return sock

        uci = _uci(
            port, ("openomada_radius_hosts", "192.0.2.10 192.0.2.11"), ("openomada_radius_port", "1812")
        )
        server = serve(uci, connect=connect, clock=lambda: now[0])

        def ask(identifier):
            hostapd.sendto(_request(identifier), ("127.0.0.1", port))
            server.step(1)

        ask(7)
        assert silent.recv(4096)[1] == 7
        ask(7)  # hostapd got no answer and sends it again
        packet, client = backup.recvfrom(4096)
        assert packet[1] == 7
        backup.sendto(_accept(7), client)
        server.step(1)
        assert _vlan(hostapd.recv(4096)) == 31

        ask(8)  # stays on the backup
        assert backup.recv(4096)[1] == 8
        now[0] = 601.0
        ask(9)  # then tries the first one again
        assert silent.recv(4096)[1] == 9


def test_broken_settings_do_not_stop_the_others():
    broken = _uci(1, ("openomada_radius_pool", "x")).replace(SECTION, "openomada_2g_2")

    assert list(parse_local_radius(_uci(18120) + "\n" + broken)) == [SECTION]


def test_a_section_keeps_its_port():
    state = {"openomada_2g_2": {"openomada_radius_pool": "20-21", "auth_port": "18120"}, "other": {"auth_port": "1812"}}

    assert local_radius_ports({"openomada_2g_1", "openomada_2g_2"}, state) == {
        "openomada_2g_1": 18121,
        "openomada_2g_2": 18120,
    }


# --- UCI ----------------------------------------------------------------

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
        "supports_ssid_vlan": True,
        "supports_dynamic_vlan": True,
        "supports_vlan_pool": True,
        **overrides,
    }
    return PlatformCapabilities(**values)


def _update(**overrides):
    item = {
        "index": 1,
        "id": 1001,
        "ssidName": "pool",
        "operation": 1,
        "securityMode": 3,
        "pskVer": 2,
        "pskKey": "made-up-passphrase",
        "vlanId": 31,
        "vlanPoolIds": ["31-33", "40"],
        **overrides,
    }
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


SERVER = {"ip": "192.0.2.10", "port": 1812, "pwd": SECRET.decode()}
ENTERPRISE = {
    "securityMode": 2,
    "wpaVer": 2,
    "wpaCipher": 3,
    "pmfMode": 3,
    "radiusAuth": {"servers": [SERVER, {**SERVER, "ip": "192.0.2.11"}]},
}
MAC_AUTH = {"enable": True, **SERVER, "macFmt": 0, "radiusServer": [SERVER]}


def _options(update, **kwargs):
    assert validate_update(update, _caps()) == ()
    prefix = f"wireless.{SECTION}."
    options = {}
    for line in build_uci_batch(update, _caps(), **kwargs):
        verb, _, rest = line.partition(" ")
        if rest.startswith(prefix) and "=" in rest:
            name, value = rest[len(prefix):].split("=", 1)
            if verb == "add_list":
                options.setdefault(name, []).append(value.strip("'"))
            else:
                options[name] = value.strip("'")
    return options


def test_a_pool_makes_hostapd_ask_the_agent():
    options = _options(_update())

    assert options["network"] == "openomada_vlan31"
    assert options["auth_server"] == ["127.0.0.1"]
    assert options["auth_port"] == "18120"
    assert options["openomada_radius_pool"] == "31-33 40"
    assert options["dynamic_vlan"] == "1"
    assert "hostapd_bss_options" not in options
    assert "openomada_radius_hosts" not in options


def test_an_open_ssid_gets_the_vlan_settings_as_hostapd_lines():
    options = _options(_update(securityMode=0, pskKey=None))

    assert options["hostapd_bss_options"] == [
        "dynamic_vlan=1",
        "vlan_naming=0",
        "vlan_bridge=br-ovlan",
        "vlan_tagged_interface=br-lan",
    ]


@pytest.mark.parametrize("ssid", [ENTERPRISE, {"macAuth": MAC_AUTH}])
def test_requests_for_the_real_server_go_through_the_agent(ssid):
    options = _options(_update(**ssid))

    assert options["auth_server"] == ["127.0.0.1"]
    assert options["auth_port"] == "18120"
    assert options["auth_secret"] == SECRET.decode()
    assert options["openomada_radius_hosts"].startswith("192.0.2.10")
    assert options["openomada_radius_port"] == "1812"


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ({"macFmt": 0}, None),
        ({"macFmt": 5}, (5, False)),
        ({"macFmt": 0, "emptyPwd": True}, (0, True)),
    ],
)
def test_only_another_mac_login_goes_through_the_agent(setting, expected):
    options = _options(_update(vlanId=None, vlanPoolIds=None, macAuth={**MAC_AUTH, **setting}))
    if expected is None:
        assert options["auth_server"] == ["192.0.2.10"]
        return
    assert options["auth_server"] == ["127.0.0.1"]
    show = "\n".join(
        f"wireless.{SECTION}.{name}='{value if isinstance(value, str) else ' '.join(value)}'"
        for name, value in {**options, "openomada_managed": "1"}.items()
    )
    section = parse_local_radius(show)[SECTION]
    assert (section.mac_format, section.empty_password) == expected
    assert section.servers == (("192.0.2.10", 1812),)
    assert section.pool == ()


def _mac_filter(action):
    body = {
        "macFilterGlobal": {"enable": True},
        "macFilterList": {
            "rule": [
                {"operation": 1, "listId": 5},
                {"operation": 1, "ruleId": 1, "mac": "02-AA-BB-CC-DD-00", "listId": 5},
            ]
        },
        "macFilterAssoc": {
            "rule": [{"operation": 1, "ssidId": 1001, "band": 0, "listId": 5, "action": action, "type": 0}]
        },
    }
    return MacFilterState().apply(parse_config_body(body).mac_filter, full_sync=True)


@pytest.mark.parametrize("ssid", [{}, {"macAuth": MAC_AUTH, "vlanId": None, "vlanPoolIds": []}])
def test_a_deny_list_does_not_turn_the_radius_check_off(ssid):
    options = _options(_update(**ssid), mac_filter=_mac_filter(0))

    assert options["macfilter"] == "deny"
    assert options["hostapd_bss_options"] == ["macaddr_acl=2"]


def test_an_allow_list_carries_each_clients_vlan():
    options = _options(_update(), mac_filter=_mac_filter(1))

    assert options["macfilter"] == "allow"
    assert options["maclist"] == ["02:aa:bb:cc:dd:00 40"]
    assert "hostapd_bss_options" not in options


def test_a_mac_filter_change_keeps_the_pool_of_an_ssid_it_does_not_rebuild():
    state = {
        SECTION: {
            ".type": "wifi-iface",
            "openomada_managed": "1",
            "openomada_ssid_id": "1001",
            "encryption": "psk2+ccmp",
            "auth_server": "127.0.0.1",
            "openomada_radius_pool": "31-33 40",
        }
    }
    for action, expected in (
        (0, f"add_list wireless.{SECTION}.hostapd_bss_options='macaddr_acl=2'"),
        (1, f"add_list wireless.{SECTION}.maclist='02:aa:bb:cc:dd:00 40'"),
    ):
        batch = build_uci_batch(
            parse_config_body({"macFilterGlobal": {"enable": True}}),
            _caps(),
            wireless_state=state,
            mac_filter=_mac_filter(action),
            mac_filter_changed=True,
        )
        assert f"del_list wireless.{SECTION}.hostapd_bss_options='macaddr_acl=2'" in batch
        assert expected in batch


@pytest.mark.parametrize(
    ("caps", "message"),
    [({"supports_vlan_pool": False}, "OMADA_CAP_VLAN_POOL is off")],
)
def test_a_pool_is_refused_when_it_cannot_apply(caps, message):
    assert any(message in error for error in validate_update(_update(), _caps(**caps)))


def test_a_pool_with_owe_transition_is_refused():
    update = _update(securityMode=9, pskKey=None, oweSsidName="pool-owe")

    assert any("OWE transition" in error for error in validate_update(update, _caps(supports_owe=True)))
