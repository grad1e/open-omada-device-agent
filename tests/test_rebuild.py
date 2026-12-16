"""Managed reconnect with a session rebuild, as an EAP650 does."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from open_omada_device_agent import adoption, adoption_handlers, rebuild
from open_omada_device_agent.adapters.inbound.ecsp.crypto import calculate_md5_hash_auth
from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType
from open_omada_device_agent.contexts.lifecycle.domain import ManagedState

PASSWORD_MD5 = "0" * 32
CONTROLLER_ID = "c0ffee"


class FakeController:
    """Answers the agent's handshake; ``rebuild_reply`` is the 0xA000 reply (None: no answer)."""

    def __init__(self, rebuild_reply=None, rebuild_error=0):
        self.sent: list[dict] = []
        self._queue: list[dict] = []
        self.rebuild_reply = rebuild_reply
        self.rebuild_error = rebuild_error

    def _reply(self, msg_type, body=None, error=0):
        self._queue.append({"header": {"type": int(msg_type), "error": error}, "body": body or {}})

    def send(self, _sock, message):
        self.sent.append(message)
        kind = message["header"]["type"]
        body = message.get("body") or {}
        if kind == MessageType.PRE_CONNECT_INFO:
            self._reply(MessageType.PRE_CONNECT_INFO_RESPONSE, {"randomKeyForDeviceVerify": "k" * 36})
        elif kind == MessageType.DEVICE_VERIFY_INFO:
            auth = calculate_md5_hash_auth("user", PASSWORD_MD5, body["randomKeyForSystemVerify"])
            self._reply(MessageType.DEVICE_VERIFY_RESPONSE, {"auth": auth})
        elif kind == MessageType.SYSTEM_VERIFY_RESULT:
            self._reply(MessageType.VERIFY_RESULT_ACK)
        elif kind == MessageType.REBUILD_REQUEST and self.rebuild_reply is not None:
            self._reply(MessageType.REBUILD_RESPONSE, self.rebuild_reply, self.rebuild_error)
        elif kind == MessageType.DEVICE_NEGOTIATION:
            self._reply(
                MessageType.SYSTEM_NEGOTIATION,
                {"configVersion": 12, "sequenceId": 3, "informInterval": {"base": 3, "chanRec": 6, "bad": "x"}},
            )
        elif kind == MessageType.INIT_SYNC_RESULT:
            self._reply(MessageType.INIT_SYNC_RESULT_ACK)
        return b""

    def recv(self, _sock):
        if not self._queue:
            raise EOFError("controller closed")
        return self._queue.pop(0), b""

    def types(self):
        return [m["header"]["type"] for m in self.sent]


class Repo:
    def __init__(self, state):
        self.state = state
        self.saved: list[ManagedState] = []

    def load(self):
        return self.state

    def save(self, state):
        self.saved.append(state)
        self.state = state
        return state


class Configuration:
    def __init__(self, applied=True):
        self.commands = []
        self.applied = applied

    def execute(self, command):
        self.commands.append(command)
        return SimpleNamespace(applied=self.applied, changed=False, error="boom", failed_keys=())


class Profile:
    def __init__(self, channels=(36, 40, 44, 48), region=841, up_time=100, common="1.1"):
        self.channels = channels
        self.common = common
        self.region = region
        self.up_time = up_time

    def channel_info(self):
        return ({"radioId": 1, "channelList": [{"vl": ch} for ch in self.channels]},)

    def radio_cap(self):
        return ({"radioId": 1},)

    def dev_cap(self):
        return {"supportDfs": 0}

    def components_v2(self):
        return {"common": self.common}

    def device_misc(self):
        return {"customizeRegion": self.region}

    def device_info(self):
        return {"model": "EAP683 UR", "modelVersion": "1.0", "firmwareVersion": "5.0.4",
                "hardwareVersion": "1.0", "upTime": self.up_time, "cpuUti": 3}


SAVED_DEVICE_REPORT = adoption.device_report(Profile())


def _state(version=11, inform_interval=None, device_report=SAVED_DEVICE_REPORT):
    return ManagedState(
        inform_interval=inform_interval,
        device_report=device_report,
        version=1, mac="02:aa:bb:cc:dd:01", controller_host="192.0.2.10", controller_id=CONTROLLER_ID,
        manage_port=29814, site_id="", username="user", config_version=version, sequence_id=5,
        updated_at=0, components=("c=1",), portal_http_port=8088, portal_https_port=8843,
    )


def _services(*, enabled=True, applied=True, inform_interval=None, profile=None, device_report=SAVED_DEVICE_REPORT):
    if inform_interval is None:
        inform_interval = {"base": 3}
    settings = SimpleNamespace(
        mac="02:aa:bb:cc:dd:01", ecsp_version="2.3.0", ecsp_ver_cap=2, tcp_timeout=1.0, tls_verify=False,
        tls_ca_file=None, device_cipher_type=5, inform_interval=None, state_file="state.json",
        device_account_file=None, site_id="", ecsp_rebuild=enabled,
    )
    return SimpleNamespace(
        settings=settings,
        device_profile=profile or Profile(),
        state_repository=Repo(_state(inform_interval=inform_interval, device_report=device_report)),
        configuration=Configuration(applied), notifications=None, session_reset=None, portal_queries=None,
    )


@pytest.fixture
def controller(monkeypatch):
    def make(**kwargs):
        fake = FakeController(**kwargs)
        for module in (adoption, rebuild):
            monkeypatch.setattr(module, "send_tcp_message", fake.send)
        for module in (adoption, adoption_handlers):
            monkeypatch.setattr(module, "recv_tcp_message", fake.recv)
        monkeypatch.setattr(adoption, "open_ecsp_tls", lambda *a, **k: SimpleNamespace(
            settimeout=lambda _t: None, close=lambda: None))
        monkeypatch.setattr(adoption, "_device_credentials", lambda *_a: ("user", PASSWORD_MD5))
        monkeypatch.setattr(adoption, "session_fingerprint", lambda _p: ("c=1",))
        monkeypatch.setattr(adoption, "_preconnect_body", lambda *_a, **_k: {})
        monkeypatch.setattr(adoption, "_device_negotiation_body", lambda *_a, **_k: {"components_v2": {}})
        monkeypatch.setattr(adoption, "_send_inform", lambda *_a, **_k: fake.sent.append(
            {"header": {"type": int(MessageType.INFORM_REQUEST)}}) or True)
        rebuild.reset_rebuild_block()
        return fake
    yield make
    rebuild.reset_rebuild_block()


def _run(services, *, managed_reconnect=True, version=11):
    return adoption.run_v2_adoption(
        controller_host="192.0.2.10", adopt_port=29814, controller_id=CONTROLLER_ID,
        managed_reconnect=managed_reconnect, known_config_version=version, known_components=("c=1",),
        services=services,
    )


REBUILD_BODY = {
    "configVersion": 18, "errorCode": 0, "reset": True, "controllerInfo": {"rollback": 0},
    "dhcpSrvChanged": {"enable": False}, "dst": {"enable": 0},
    "timeSetting": {"timeZone": 0},
    "common": {"name": "YXAtdGVzdA=="},
}


def test_managed_reconnect_rebuilds_instead_of_negotiating(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services()

    result = _run(services)

    assert result.reached_system_verify
    types = fake.types()
    assert MessageType.REBUILD_REQUEST in types
    assert MessageType.DEVICE_NEGOTIATION not in types
    request = next(m for m in fake.sent if m["header"]["type"] == MessageType.REBUILD_REQUEST)
    assert request["body"] == {"configVersion": 11}
    # The config in the reply is applied; nothing is sent back for it.
    assert services.configuration.commands
    assert types[types.index(MessageType.REBUILD_REQUEST) + 1] == MessageType.INFORM_REQUEST
    saved = services.state_repository.saved[0]
    assert saved.config_version == 18
    assert saved.sequence_id == 5
    assert saved.portal_http_port == 8088
    assert saved.components == ("c=1",)


def test_a_new_session_asks_about_waiting_guests_again(controller):
    class Queries:
        started = 0

        def session_started(self):
            self.started += 1

        def __call__(self):
            return []

    controller(rebuild_reply=REBUILD_BODY)
    services = _services()
    services.portal_queries = Queries()
    _run(services)
    assert services.portal_queries.started == 1


def test_rebuild_failure_negotiates_on_the_next_reconnect(controller):
    fake = controller(rebuild_reply=REBUILD_BODY, rebuild_error=-1)
    with pytest.raises(rebuild.RebuildFailed):
        _run(_services())

    fake = controller(rebuild_reply=None)
    rebuild.block_rebuild()
    _run(_services())
    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert MessageType.DEVICE_NEGOTIATION in fake.types()


def test_no_rebuild_reply_blocks_rebuilds(controller):
    controller(rebuild_reply=None)
    assert not _run(_services()).reached_system_verify
    assert not rebuild.rebuild_allowed(enabled=True, managed_reconnect=True, negotiation_config_version=11)
    assert not rebuild.rebuild_allowed(enabled=True, managed_reconnect=True, negotiation_config_version=11)


def test_failed_config_in_rebuild_asks_for_a_full_sync_next_time(controller):
    controller(rebuild_reply=REBUILD_BODY)
    services = _services(applied=False)
    _run(services)
    assert services.state_repository.saved[0].components == ()


@pytest.mark.parametrize(
    ("enabled", "managed", "version"),
    [(False, True, 11), (True, False, 11), (True, True, 0)],
)
def test_negotiates_when_rebuild_does_not_apply(controller, enabled, managed, version):
    fake = controller(rebuild_reply=REBUILD_BODY)
    _run(_services(enabled=enabled), managed_reconnect=managed, version=version)
    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert MessageType.DEVICE_NEGOTIATION in fake.types()


def test_apply_rebuild_applies_a_full_sync():
    services = _services()
    errcode = rebuild.apply_rebuild(REBUILD_BODY, services=services, controller_id=CONTROLLER_ID)
    assert errcode == 0
    command = services.configuration.commands[-1]
    assert command.config_version == 18
    assert command.wlan_lists_complete
    assert command.common is not None
    assert not command.unhandled_keys


def test_apply_rebuild_with_only_session_keys_changes_nothing():
    services = _services()
    body = {key: value for key, value in REBUILD_BODY.items() if key != "common"}
    assert rebuild.apply_rebuild(body, services=services, controller_id=CONTROLLER_ID) == 0
    # Only the site time zone is applied, not a config.
    assert [c.time_zone is not None for c in services.configuration.commands] == [True]


def test_rebuild_uses_the_saved_inform_schedule(controller, caplog):
    controller(rebuild_reply=REBUILD_BODY)
    services = _services(inform_interval={"base": 6, "chanRec": 12})
    caplog.set_level("INFO", logger="open_omada.adoption")

    _run(services)

    assert "Sending INFORM every 60 s (informInterval.base=6)" in caplog.text
    assert services.state_repository.saved[0].inform_interval == {"base": 6, "chanRec": 12}


def test_negotiation_saves_the_inform_schedule(controller):
    controller(rebuild_reply=None)
    services = _services(enabled=False)

    _run(services)

    assert services.state_repository.saved[0].inform_interval == {"base": 3, "chanRec": 6}


def test_inform_schedule_survives_the_state_file(tmp_path):
    from open_omada_device_agent.contexts.lifecycle.infrastructure.session_state import (
        JsonSessionStateRepository,
    )

    repo = JsonSessionStateRepository(tmp_path / "state.json", device_mac="02:aa:bb:cc:dd:01")
    repo.save(_state(inform_interval={"base": 3, "wSettings_2G": 15}))
    assert repo.load().inform_interval == {"base": 3, "wSettings_2G": 15}
    repo.save(_state())
    assert repo.load().inform_interval is None
    assert repo.load().device_report == SAVED_DEVICE_REPORT
    repo.save(_state(device_report=None))
    assert repo.load().device_report is None


def test_state_without_a_schedule_negotiates_once(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services()
    services.state_repository.state = _state()  # an older agent's state file

    _run(services)

    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert services.state_repository.saved[0].inform_interval == {"base": 3, "chanRec": 6}


def test_new_channel_list_negotiates_once(controller):
    # A new Wi-Fi country adds DFS channels: only a negotiation sends them.
    fake = controller(rebuild_reply=REBUILD_BODY)
    new_profile = Profile(channels=(36, 40, 44, 48, 52, 56, 60, 64))
    services = _services(profile=new_profile)

    _run(services)

    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert MessageType.DEVICE_NEGOTIATION in fake.types()
    assert services.state_repository.saved[0].device_report == adoption.device_report(new_profile)


def test_state_without_a_device_report_negotiates_once(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services(device_report=None)  # an older agent's state file

    _run(services)

    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert services.state_repository.saved[0].device_report == SAVED_DEVICE_REPORT


def test_rebuild_keeps_the_device_report(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services()

    _run(services)

    assert MessageType.REBUILD_REQUEST in fake.types()
    assert services.state_repository.saved[0].device_report == SAVED_DEVICE_REPORT


def test_device_report_changes_with_the_channel_list():
    assert adoption.device_report(Profile()) == adoption.device_report(Profile())
    assert adoption.device_report(Profile()) != adoption.device_report(Profile(channels=(36, 40)))


def test_device_report_follows_the_region_not_the_uptime():
    assert adoption.device_report(Profile(up_time=5)) == adoption.device_report(Profile(up_time=9000))
    assert adoption.device_report(Profile(region=841)) != adoption.device_report(Profile(region=276))


def test_device_report_follows_component_versions():
    assert adoption.device_report(Profile(common="1.0")) != adoption.device_report(Profile(common="1.1"))


def test_new_region_negotiates_once(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services(profile=Profile(region=276))

    _run(services)

    assert MessageType.REBUILD_REQUEST not in fake.types()
    assert MessageType.DEVICE_NEGOTIATION in fake.types()


def test_seq_keeps_counting_across_reconnects(controller):
    fake = controller(rebuild_reply=REBUILD_BODY)
    services = _services()

    _run(services)
    first_session = [m["header"]["seq"] for m in fake.sent if m["header"].get("seq") is not None]
    fake.sent.clear()
    _run(services)
    second_session = [m["header"]["seq"] for m in fake.sent if m["header"].get("seq") is not None]

    assert first_session[0] == 1
    # The last seq of the first session may be an INFORM, which this fake
    # does not record.
    assert second_session[0] > max(first_session)


def test_seq_starts_again_near_the_limit():
    counter = adoption._SeqCounter()
    assert counter.first() == 1
    counter.end(41)
    assert counter.first() == 42
    counter.end(counter.MAX)
    assert counter.first() == 1


def test_rebuild_result_matches_the_eap650_entry():
    from open_omada_device_agent.adoption_messages import rebuild_result_body

    body = dict(REBUILD_BODY, ssid_2G={"ssid": [{"id": 7, "name": "lab-test"}]})
    result = rebuild_result_body(body, errcode=0)

    assert result["errcode"] == 0
    assert not {"configVersion", "errorCode", "reset", "sequenceId"} & result.keys()
    assert result["controllerInfo"] == {"errCode": 0}
    assert result["dst"] == {"errCode": 0}
    assert result["ssid_2G"] == {"errCode": 0, "ssid": [{"id": 7, "errCode": 0}]}


@pytest.fixture
def ledger(monkeypatch):
    from open_omada_device_agent.set_results import SetResultLedger

    fresh = SetResultLedger()
    monkeypatch.setattr(rebuild, "SET_RESULTS", fresh)
    return fresh


def test_rebuild_result_goes_in_the_next_inform(ledger):
    rebuild.apply_rebuild(REBUILD_BODY, services=_services(), controller_id=CONTROLLER_ID)

    assert ledger.needs_reply()
    [entry] = ledger.take_for_inform(5)
    assert entry["errcode"] == 0
    assert entry["common"] == {"errCode": 0}
    ledger.confirm(5)
    assert len(ledger) == 0


def test_failed_rebuild_config_reports_the_error(ledger):
    rebuild.apply_rebuild(REBUILD_BODY, services=_services(applied=False), controller_id=CONTROLLER_ID)

    [entry] = ledger.take_for_inform(5)
    assert entry["errcode"] != 0


def test_rebuild_without_config_records_nothing(ledger):
    rebuild.apply_rebuild({"errorCode": 0, "reset": 1}, services=_services(), controller_id=CONTROLLER_ID)

    assert len(ledger) == 0


def test_rebuild_reply_with_err_code_and_reset_config_changes_nothing(ledger):
    """The lab controller's reply just after it restarted (Observed, 2026-12-14)."""
    errcode = rebuild.apply_rebuild(
        {"errCode": 0, "resetConfig": 0}, services=_services(), controller_id=CONTROLLER_ID
    )

    assert errcode == 0
    assert len(ledger) == 0


def test_rebuild_reply_with_an_err_code_negotiates_next_time(controller):
    controller(rebuild_reply={"errCode": 1, "resetConfig": 1})
    with pytest.raises(rebuild.RebuildFailed):
        _run(_services())
    assert not rebuild.rebuild_allowed(enabled=True, managed_reconnect=True, negotiation_config_version=11)
