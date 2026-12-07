"""The controller ID read from ``/api/info`` when PRE_ADOPT has no ``header.dest``."""
import http.client
import json
import ssl
from types import SimpleNamespace

import pytest

import open_omada_device_agent.discovery as discovery
from open_omada_device_agent.adapters.inbound.ecsp.protocol import encode_frame
from open_omada_device_agent.controller_info import (
    fetch_controller_id,
    parse_controller_id,
    tls_context,
)

CONTROLLER = "0123456789abcdef0123456789abcdef"


def _info(controller_id=CONTROLLER):
    return json.dumps({"errorCode": 0, "result": {"controllerVer": "6.3.14.2", "omadacId": controller_id}}).encode()


def test_parse_takes_omadac_id():
    assert parse_controller_id(_info()) == CONTROLLER


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"<html>",
        b"\xff\xfe",
        b"[]",
        b'{"result": []}',
        json.dumps({"result": {}}).encode(),
        _info(""),
        _info("not-an-id"),
        _info(CONTROLLER[:31]),
        _info(12345),
    ],
)
def test_parse_refuses_anything_else(raw):
    assert parse_controller_id(raw) == ""


def test_fetch_tries_the_next_port_after_a_failure():
    urls = []

    def fetch(url, _context, _timeout):
        urls.append(url)
        if ":443/" in url:
            raise ConnectionRefusedError("refused")
        return _info()

    controller_id = fetch_controller_id("192.0.2.1", context=tls_context(False, None), fetch=fetch)

    assert controller_id == CONTROLLER
    assert urls == ["https://192.0.2.1:443/api/info", "https://192.0.2.1:8043/api/info"]


@pytest.mark.parametrize(
    "error", [http.client.BadStatusLine("garbage"), http.client.IncompleteRead(b""), ssl.SSLError("handshake")]
)
def test_fetch_tries_the_next_port_after_a_broken_answer(error):
    def fetch(url, _context, _timeout):
        if ":443/" in url:
            raise error
        return _info()

    assert fetch_controller_id("192.0.2.1", context=tls_context(False, None), fetch=fetch) == CONTROLLER


def test_fetch_stops_at_the_first_port_that_answers():
    urls = []

    def fetch(url, _context, _timeout):
        urls.append(url)
        return _info()

    fetch_controller_id("192.0.2.1", context=tls_context(False, None), fetch=fetch)

    assert urls == ["https://192.0.2.1:443/api/info"]


def test_fetch_gives_nothing_when_no_port_has_an_id():
    def fetch(url, _context, _timeout):
        if ":443/" in url:
            return b"<html>login</html>"
        raise TimeoutError("timed out")

    assert fetch_controller_id("192.0.2.1", context=tls_context(False, None), fetch=fetch) == ""


def test_ipv6_host_is_bracketed():
    urls = []

    fetch_controller_id(
        "2001:db8::1", context=tls_context(False, None), ports=(443,),
        fetch=lambda url, *_a: urls.append(url) or _info(),
    )

    assert urls == ["https://[2001:db8::1]:443/api/info"]


def test_tls_context_follows_the_verify_setting():
    assert tls_context(False, None).verify_mode == ssl.CERT_NONE
    verified = tls_context(True, None)
    assert verified.verify_mode == ssl.CERT_REQUIRED and verified.check_hostname


# --- discovery uses it -----------------------------------------------------

class _StopLoop(Exception):
    pass


class _FakeSocket:
    def __init__(self, frames):
        self._frames = list(frames)

    def bind(self, _addr):
        pass

    def settimeout(self, _timeout):
        pass

    def getsockname(self):
        return ("0.0.0.0", 29810)

    def setsockopt(self, *_option):

        pass


    def sendto(self, _frame, _target):
        pass

    def recvfrom(self, _size):
        if not self._frames:
            raise _StopLoop
        return self._frames.pop(0), ("192.0.2.1", 29810)

    def close(self):
        pass


def _services(controller_id="", saved_state=None):
    settings = SimpleNamespace(
        controller_host="192.0.2.1",
        discovery_port=29810,
        local_discovery_port=0,
        controller_id=controller_id,
        site_id="",
        destination_controller_id="",
        mac="02:aa:bb:cc:dd:01",
        discovery_interval=999.0,
        manage_port=29814,
        reconnect_delay=0.5,
        tcp_timeout=10,
        tls_verify=False,
        tls_ca_file=None,
    )
    return SimpleNamespace(
        settings=settings, state_repository=SimpleNamespace(load=lambda: saved_state), device_profile=None
    )


def _adopt_with(monkeypatch, header, *, controller_id="", api_id=CONTROLLER, saved_state=None):
    used, lookups = [], []
    monkeypatch.setattr(discovery.socket, "socket", lambda *_a: _FakeSocket(
        [encode_frame({"header": {"type": int(discovery.MessageType.PRE_ADOPT_REQUEST), **header},
                       "body": {"adoptPort": 29814}})]
    ))
    monkeypatch.setattr(discovery, "build_discovery", lambda *a, **k: {})
    monkeypatch.setattr(discovery, "fetch_controller_id", lambda host, **_k: lookups.append(host) or api_id)

    def adopt(**kwargs):
        used.append(kwargs["controller_id"])
        raise discovery.AuthenticationRejected("stop here")

    monkeypatch.setattr(discovery, "run_v2_adoption", adopt)
    # A saved state with a failing direct reconnect puts discovery in
    # managed rediscovery, as after the adopting controller went away.
    monkeypatch.setattr(discovery, "_run_saved_managed_session", lambda **_k: False)
    with pytest.raises(_StopLoop):
        discovery.run(
            services=_services(controller_id, saved_state), force_discovery=saved_state is None
        )
    return used, lookups


def test_pre_adopt_without_dest_uses_the_api_info_id(monkeypatch):
    used, lookups = _adopt_with(monkeypatch, {})

    assert used == [CONTROLLER]
    assert lookups == ["192.0.2.1"]


def test_pre_adopt_with_dest_does_not_ask_api_info(monkeypatch):
    other = "fedcba9876543210fedcba9876543210"

    used, lookups = _adopt_with(monkeypatch, {"dest": other})

    assert used == [other]
    assert lookups == []


def test_configured_controller_id_does_not_ask_api_info(monkeypatch):
    used, lookups = _adopt_with(monkeypatch, {}, controller_id=CONTROLLER)

    assert used == [CONTROLLER]
    assert lookups == []


def test_no_id_anywhere_still_reaches_the_adoption_check(monkeypatch):
    used, _ = _adopt_with(monkeypatch, {}, api_id="")

    assert used == [""]


OLD_CONTROLLER = "11111111111111111111111111111111"


def _saved(controller_id=OLD_CONTROLLER):
    return SimpleNamespace(
        controller_id=controller_id,
        controller_host="192.0.2.1",
        manage_port=29814,
        site_id="",
        mac="02:aa:bb:cc:dd:01",
        config_version=0,
        components=(),
    )


def test_pre_adopt_dest_replaces_the_saved_controller_id(monkeypatch):
    # A new controller on the same address adopts an AP that another
    # controller adopted before. The old ID made the new controller drop
    # every INFORM ("deviceImage is missing", Observed: 6.4.0.41).
    used, lookups = _adopt_with(monkeypatch, {"dest": CONTROLLER}, saved_state=_saved())

    assert used == [CONTROLLER]
    assert lookups == []


def test_pre_adopt_dest_replaces_a_configured_controller_id(monkeypatch):
    used, _ = _adopt_with(monkeypatch, {"dest": CONTROLLER}, controller_id=OLD_CONTROLLER)

    assert used == [CONTROLLER]


def test_managed_pre_adopt_without_dest_asks_api_info(monkeypatch):
    used, lookups = _adopt_with(monkeypatch, {}, saved_state=_saved())

    assert used == [CONTROLLER]
    assert lookups == ["192.0.2.1"]


def test_managed_pre_adopt_keeps_the_saved_id_when_api_info_gives_none(monkeypatch):
    used, _ = _adopt_with(monkeypatch, {}, api_id="", saved_state=_saved())

    assert used == [OLD_CONTROLLER]


def test_site_id_dest_does_not_replace_the_saved_controller_id(monkeypatch):
    # A 24-character dest is a Site ID (Controller 6.2), not a controller ID.
    used, _ = _adopt_with(monkeypatch, {"dest": "0123456789abcdef01234567"}, api_id="", saved_state=_saved())

    assert used == [OLD_CONTROLLER]
