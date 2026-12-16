"""One bad message or telemetry fault must not end the managed session."""
from types import SimpleNamespace

import pytest

import open_omada_device_agent.adoption_handlers as handlers
from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType, decode_frame
from open_omada_device_agent.adoption_messages import CONFIG_ERROR
from open_omada_device_agent.bootstrap import AgentSettings


class _Socket:
    def __init__(self):
        self.sent = b""

    def sendall(self, data):
        self.sent += data


class _FailingConfiguration:
    def __init__(self, error):
        self._error = error

    def execute(self, _update):
        raise self._error


def _services(configuration=None):
    return SimpleNamespace(configuration=configuration, settings=AgentSettings.from_environment())


def _set_request(**body):
    return {
        "header": {"seq": 7, "type": int(MessageType.SET_REQUEST)},
        "body": {"sequenceId": 3, "configVersion": 5, **body},
    }


def _send_set(request, *, configuration=None):
    sock = _Socket()
    result = handlers._send_set_response(
        sock,
        request,
        controller_id="controller-id",
        current_config_version=4,
        dump_json=False,
        services=_services(configuration),
    )
    return result, decode_frame(sock.sent)


def test_set_with_a_value_of_the_wrong_json_type_is_answered_as_failed():
    request = _set_request(ssid_2G={"ssid": [{"ssidName": "example", "vlanId": [1]}]})

    (_version, sequence_id, errcode), response = _send_set(request)

    assert (sequence_id, errcode) == (3, CONFIG_ERROR)
    assert response["header"]["type"] == int(MessageType.SET_RESPONSE)
    assert response["body"]["errcode"] == CONFIG_ERROR


@pytest.mark.parametrize("error", [TypeError("boom"), RuntimeError("boom"), KeyError("boom")])
def test_set_that_fails_while_applying_is_answered_as_failed(error):
    request = _set_request(led={"enable": "on"})

    (_version, _sequence_id, errcode), response = _send_set(
        request, configuration=_FailingConfiguration(error)
    )

    assert errcode == CONFIG_ERROR
    assert response["body"]["errcode"] == CONFIG_ERROR


def test_portal_auth_that_fails_while_applying_is_answered_as_failed():
    sock = _Socket()
    request = {
        "header": {"type": int(MessageType.EVENT_PORTAL_AUTH), "seq": 9},
        "body": {"authedUsers": [{"mac": "02-AA-BB-CC-DD-01", "rst": 1, "ssid": "example", "rid": 1}]},
    }

    _sequence_id, errcode = handlers._handle_portal_auth_request(
        sock,
        request,
        controller_id="controller-id",
        dump_json=False,
        services=_services(_FailingConfiguration(TypeError("boom"))),
    )

    assert errcode == CONFIG_ERROR
    assert decode_frame(sock.sent)["body"] == {"err": CONFIG_ERROR}


def test_inform_that_cannot_be_built_is_skipped(monkeypatch):
    def broken(**_kwargs):
        raise ValueError("bad telemetry")

    monkeypatch.setattr(handlers, "_project_inform_body", broken)
    sock = _Socket()

    sent = handlers._send_inform(
        sock,
        seq=1,
        controller_id="controller-id",
        started_at=0.0,
        need_reply=False,
        dump_json=False,
        services=_services(),
    )

    # Not counted as an unanswered INFORM by the session's watchdog.
    assert sent is False
    assert sock.sent == b""


def test_set_with_a_non_numeric_config_version_is_answered_as_failed():
    request = _set_request(configVersion="v2", led={"enable": 1})

    (_version, sequence_id, errcode), response = _send_set(request)

    assert (sequence_id, errcode) == (3, CONFIG_ERROR)
    assert response["body"]["errcode"] == CONFIG_ERROR
    assert response["body"]["configVersion"] == 4


def test_set_with_a_non_numeric_sequence_id_sends_nothing_and_keeps_going():
    request = _set_request(sequenceId="abc")

    sock = _Socket()
    result = handlers._send_set_response(
        sock,
        request,
        controller_id="controller-id",
        current_config_version=4,
        dump_json=False,
        services=_services(),
    )

    assert result[2] == CONFIG_ERROR
    assert sock.sent == b""


def test_notify_with_a_non_numeric_id_raises_a_bad_message_error():
    # The managed loop catches these and skips the message.
    from open_omada_device_agent.adoption import BAD_MESSAGE_ERRORS

    request = {
        "header": {"type": int(MessageType.NOTIFY_REQUEST), "seq": 7},
        "body": {"nid": "x", "sub": 15},
    }

    with pytest.raises(BAD_MESSAGE_ERRORS):
        handlers._send_notify_reply(
            _Socket(), request, controller_id="controller-id", dump_json=False, services=_services()
        )


class _RecordingConfiguration:
    def __init__(self):
        self.updates = []

    def execute(self, update):
        self.updates.append(update)
        raise AssertionError("must not be applied")


@pytest.mark.parametrize("bad", [{"configVersion": ""}, {"sequenceId": None}, {"sequenceId": "abc"}])
def test_set_that_cannot_be_answered_is_not_applied(bad):
    configuration = _RecordingConfiguration()
    result = handlers._send_set_response(
        _Socket(),
        _set_request(**{"led": {"enable": 1}, **bad}),
        controller_id="controller-id",
        current_config_version=4,
        dump_json=False,
        services=_services(configuration),
    )

    assert result[2] == CONFIG_ERROR
    assert configuration.updates == []
