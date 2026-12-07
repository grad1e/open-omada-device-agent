"""Broadcast discovery: the agent finds the controller on the LAN, as an EAP does."""
import json
import socket
from types import SimpleNamespace

import pytest

import open_omada_device_agent.discovery as discovery
from open_omada_device_agent.adapters.inbound.ecsp.protocol import encode_frame
from open_omada_device_agent.bootstrap import AgentSettings
from open_omada_device_agent.contexts.lifecycle.domain import ManagedState
from open_omada_device_agent.contexts.lifecycle.infrastructure.session_state import (
    JsonSessionStateRepository,
)

PRE_ADOPT = int(discovery.MessageType.PRE_ADOPT_REQUEST)
MAC = "02:aa:bb:cc:dd:01"


class _StopLoop(Exception):
    pass


class _FakeSocket:
    def __init__(self, frames, sender="192.0.2.50"):
        self._frames = list(frames)
        self._sender = sender
        self.options = []
        self.sent_to = []

    def setsockopt(self, *option):
        self.options.append(option)

    def bind(self, _addr):
        pass

    def settimeout(self, _timeout):
        pass

    def getsockname(self):
        return ("0.0.0.0", 29810)

    def sendto(self, _frame, target):
        self.sent_to.append(target)

    def recvfrom(self, _size):
        if not self._frames:
            raise _StopLoop
        return self._frames.pop(0), (self._sender, 29810)

    def close(self):
        pass


def _services(controller_id="controller", state=None):
    settings = SimpleNamespace(
        discovery_port=29810,
        local_discovery_port=0,
        controller_id=controller_id,
        site_id="",
        destination_controller_id="",
        mac=MAC,
        discovery_interval=999.0,
        manage_port=29814,
        reconnect_delay=0.5,
        tls_verify=False,
        tls_ca_file="",
        tcp_timeout=5,
    )
    repo = SimpleNamespace(load=lambda: state)
    return SimpleNamespace(settings=settings, state_repository=repo, device_profile=None)


def _run(monkeypatch, services, frames, adopt=None, **kwargs):
    sock = _FakeSocket(frames)
    monkeypatch.setattr(discovery.socket, "socket", lambda *_a: sock)
    monkeypatch.setattr(discovery, "build_discovery", lambda *a, **k: {})
    monkeypatch.setattr(discovery, "run_v2_adoption", adopt or (lambda **_k: None))
    with pytest.raises(_StopLoop):
        discovery.run(services=services, force_discovery=True, **kwargs)
    return sock


def _pre_adopt():
    return encode_frame({"header": {"type": PRE_ADOPT}, "body": {"adoptPort": 29814}})


def _state(host="192.0.2.60"):
    return ManagedState(
        version=1,
        mac=MAC,
        controller_host=host,
        controller_id="controller",
        manage_port=29814,
        site_id="",
        username="",
        config_version=None,
        sequence_id=None,
        updated_at=0,
    )


def test_discovery_goes_to_the_broadcast_address(monkeypatch):
    sock = _run(monkeypatch, _services(), [])

    assert sock.sent_to == [("255.255.255.255", 29810)]
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in sock.options


def test_pre_adopt_from_a_broadcast_is_adopted_by_its_sender(monkeypatch):
    hosts = []

    def adopt(**kwargs):
        hosts.append(kwargs["controller_host"])
        raise discovery.AuthenticationRejected("stop here")

    _run(monkeypatch, _services(), [_pre_adopt()], adopt)

    assert hosts == ["192.0.2.50"]


def test_controller_id_is_asked_from_the_sender(monkeypatch):
    asked = []
    monkeypatch.setattr(
        discovery, "fetch_controller_id", lambda host, **_k: asked.append(host) or "learned"
    )

    def adopt(**kwargs):
        assert kwargs["controller_id"] == "learned"
        raise discovery.AuthenticationRejected("stop here")

    _run(monkeypatch, _services(controller_id=""), [_pre_adopt()], adopt)

    assert asked == ["192.0.2.50"]


def _run_managed_recovery(monkeypatch, frames, adopt=None):
    # The saved controller does not answer, so the agent falls back to
    # managed rediscovery.
    monkeypatch.setattr(discovery, "_run_saved_managed_session", lambda **_k: False)
    sock = _FakeSocket(frames, sender="192.0.2.61")
    monkeypatch.setattr(discovery.socket, "socket", lambda *_a: sock)
    monkeypatch.setattr(discovery, "build_discovery", lambda *a, **k: {})
    monkeypatch.setattr(discovery, "run_v2_adoption", adopt or (lambda **_k: None))
    # A PRE_ADOPT without header.dest makes the agent ask /api/info; no
    # network in tests, so that controller gives no ID.
    monkeypatch.setattr(discovery, "fetch_controller_id", lambda host, **_k: "")
    with pytest.raises(_StopLoop):
        discovery.run(services=_services(state=_state("192.0.2.60")))
    return sock


def test_managed_rediscovery_also_broadcasts(monkeypatch):
    sock = _run_managed_recovery(monkeypatch, [])

    assert sock.sent_to == [("192.0.2.60", 29810), ("255.255.255.255", 29810)]
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in sock.options


def test_controller_with_a_new_address_can_take_the_ap_back(monkeypatch):
    hosts = []

    def adopt(**kwargs):
        hosts.append(kwargs["controller_host"])
        raise discovery.AuthenticationRejected("stop here")

    _run_managed_recovery(monkeypatch, [_pre_adopt()], adopt)

    assert hosts == ["192.0.2.61"]


def test_state_file_keeps_the_controller_that_adopted_the_ap(tmp_path):
    path = tmp_path / "state.json"
    JsonSessionStateRepository(path, device_mac=MAC).save(_state("192.0.2.60"))

    loaded = JsonSessionStateRepository(path, device_mac=MAC).load()
    assert loaded is not None and loaded.controller_host == "192.0.2.60"
    assert json.loads(path.read_text())["controller_host"] == "192.0.2.60"


def test_old_controller_host_setting_is_ignored(monkeypatch):
    monkeypatch.setenv("OMADA_CONTROLLER_HOST", "192.0.2.1")
    sock = _run(monkeypatch, _services(), [])

    assert sock.sent_to == [("255.255.255.255", 29810)]
    assert "controller_host" not in AgentSettings.__dataclass_fields__
