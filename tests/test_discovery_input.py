"""Discovery must survive bad UDP datagrams and a failed adoption connect."""
from types import SimpleNamespace

import pytest

import open_omada_device_agent.discovery as discovery
from open_omada_device_agent.adapters.inbound.ecsp.protocol import encode_frame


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


def _services():
    settings = SimpleNamespace(
        discovery_port=29810,
        local_discovery_port=0,
        controller_id="controller",
        site_id="",
        destination_controller_id="",
        mac="02:aa:bb:cc:dd:01",
        discovery_interval=999.0,
        manage_port=29814,
        reconnect_delay=0.5,
    )
    repo = SimpleNamespace(load=lambda: None)
    return SimpleNamespace(settings=settings, state_repository=repo, device_profile=None)


def _run(monkeypatch, frames, adopt):
    monkeypatch.setattr(discovery.socket, "socket", lambda *_a: _FakeSocket(frames))
    monkeypatch.setattr(discovery, "build_discovery", lambda *a, **k: {})
    monkeypatch.setattr(discovery, "run_v2_adoption", adopt)
    with pytest.raises(_StopLoop):
        discovery.run(services=_services(), force_discovery=True)


PRE_ADOPT = int(discovery.MessageType.PRE_ADOPT_REQUEST)


@pytest.mark.parametrize(
    "message",
    [
        {"header": [1]},
        {"header": {"type": None}},
        {"header": {"type": "x"}},
        {"header": {"type": PRE_ADOPT}, "body": [1]},
        {"header": {"type": PRE_ADOPT}, "body": {"adoptPort": "x"}},
        {"header": {"type": PRE_ADOPT}, "body": {"adoptPort": [29814]}},
        {"header": {"type": PRE_ADOPT}, "body": {"adoptPort": 70000}},
        {"header": {"type": PRE_ADOPT}, "body": {"adoptPort": float("inf")}},
    ],
)
def test_datagram_with_wrong_json_types_is_dropped(monkeypatch, message):
    attempts = []

    _run(monkeypatch, [encode_frame(message)], lambda **_k: attempts.append(1))

    assert attempts == []


def test_good_pre_adopt_after_a_bad_datagram_still_adopts(monkeypatch):
    attempts = []
    frames = [
        encode_frame({"header": {"type": "x"}}),
        encode_frame({"header": {"type": PRE_ADOPT}, "body": {"adoptPort": 29814}}),
    ]

    def adopt(**kwargs):
        attempts.append(kwargs["adopt_port"])
        raise discovery.AuthenticationRejected("stop here")

    _run(monkeypatch, frames, adopt)

    assert attempts == [29814]


@pytest.mark.parametrize("error", [ConnectionRefusedError("refused"), TimeoutError("timed out"), OSError("tls")])
def test_failed_adoption_connect_keeps_discovery_running(monkeypatch, error):
    attempts = []

    def adopt(**_kwargs):
        attempts.append(1)
        raise error

    frame = encode_frame({"header": {"type": PRE_ADOPT}, "body": {"adoptPort": 29814}})
    _run(monkeypatch, [frame], adopt)

    assert attempts == [1]


@pytest.mark.parametrize("error", [ValueError("bad length"), TypeError("boom"), AttributeError("boom")])
def test_garbled_reply_during_adoption_keeps_discovery_running(monkeypatch, error):
    attempts = []

    def adopt(**_kwargs):
        attempts.append(1)
        raise error

    _run(monkeypatch, [encode_frame({"header": {"type": PRE_ADOPT}, "body": {"adoptPort": 29814}})], adopt)

    assert attempts == [1]
