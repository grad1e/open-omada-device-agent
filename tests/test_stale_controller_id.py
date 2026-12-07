"""An adopted AP whose saved controller ID no longer matches its controller.

A controller installed on the same address has a new ID. An AP adopted with
the old one gets through the initial sync, then the controller closes the
session before it answers an INFORM (Observed: 6.4.0.41, "deviceImage is
missing"). The agent then asks ``/api/info`` for the current ID and moves its
state and Device Account to it.
"""
from dataclasses import replace
from types import SimpleNamespace

import open_omada_device_agent.discovery as discovery
from open_omada_device_agent.adoption import AdoptionResult
from open_omada_device_agent.contexts.lifecycle.domain import ManagedState
from open_omada_device_agent.device_account import DeviceAccount, load_account, move_account, save_account

OLD = "11111111111111111111111111111111"
NEW = "0123456789abcdef0123456789abcdef"
HASH = "0" * 32


class _Stop(Exception):
    pass


def _state(controller_id=OLD):
    return ManagedState(
        version=1,
        mac="02:aa:bb:cc:dd:01",
        controller_host="192.0.2.1",
        controller_id=controller_id,
        manage_port=29814,
    )


def _services(tmp_path, state):
    holder = {"state": state}
    settings = SimpleNamespace(
        managed_reconnect_attempts=3,
        reconnect_delay=0.5,
        device_account_file=tmp_path / "account.json",
        tcp_timeout=10,
        tls_verify=False,
        tls_ca_file=None,
    )
    repo = SimpleNamespace(load=lambda: holder["state"], save=lambda s: holder.update(state=s) or True)
    return SimpleNamespace(settings=settings, state_repository=repo, device_profile=None), holder


def _run(monkeypatch, services, results, api_id=NEW, during=None):
    """Run the reconnect loop over ``results``; return the IDs it used and /api/info lookups."""
    used, lookups = [], []
    results = list(results)

    def adopt(**kwargs):
        used.append(kwargs["controller_id"])
        if not results:
            raise _Stop
        if during is not None:
            during()  # what the session itself saved or cleared
        return results.pop(0)

    monkeypatch.setattr(discovery, "run_v2_adoption", adopt)
    monkeypatch.setattr(discovery, "fetch_controller_id", lambda host, **_k: lookups.append(host) or api_id)
    monkeypatch.setattr(discovery.time, "sleep", lambda _s: None)
    try:
        discovery._run_saved_managed_session(dump_tx=False, services=services)
    except _Stop:
        pass
    return used, lookups


def test_unanswered_session_moves_state_and_account_to_the_new_id(monkeypatch, tmp_path):
    services, holder = _services(tmp_path, _state())
    save_account(services.settings.device_account_file, DeviceAccount("admin", HASH, OLD))

    used, lookups = _run(monkeypatch, services, [AdoptionResult(True, OLD, "admin", inform_answered=False)])

    assert used == [OLD, NEW]
    assert lookups == ["192.0.2.1"]
    assert holder["state"].controller_id == NEW
    assert load_account(services.settings.device_account_file).controller_id == NEW


def test_answered_session_does_not_ask_api_info(monkeypatch, tmp_path):
    services, holder = _services(tmp_path, _state())

    used, lookups = _run(monkeypatch, services, [AdoptionResult(True, OLD, "admin", inform_answered=True)])

    assert used == [OLD, OLD]
    assert lookups == []
    assert holder["state"].controller_id == OLD


def test_same_id_keeps_the_state(monkeypatch, tmp_path):
    # The controller closed the session for another reason (a restart).
    services, holder = _services(tmp_path, _state())

    used, _ = _run(monkeypatch, services, [AdoptionResult(True, OLD, "admin")], api_id=OLD)

    assert used == [OLD, OLD]
    assert holder["state"].controller_id == OLD


def test_no_id_from_api_info_keeps_the_state(monkeypatch, tmp_path):
    services, holder = _services(tmp_path, _state())

    used, _ = _run(monkeypatch, services, [AdoptionResult(True, OLD, "admin")], api_id="")

    assert used == [OLD, OLD]
    assert holder["state"].controller_id == OLD


def test_api_info_is_asked_at_most_once_a_minute(monkeypatch, tmp_path):
    services, _ = _services(tmp_path, _state())
    unanswered = [AdoptionResult(True, OLD, "admin")] * 3

    _, lookups = _run(monkeypatch, services, unanswered, api_id=OLD)

    assert lookups == ["192.0.2.1"]


def test_move_account_only_moves_the_old_controllers_account(tmp_path):
    path = tmp_path / "account.json"
    save_account(path, DeviceAccount("admin", HASH, "22222222222222222222222222222222"))

    assert move_account(path, OLD, NEW) is False
    assert load_account(path).controller_id == "22222222222222222222222222222222"


def test_move_account_without_a_file_does_nothing(tmp_path):
    assert move_account(tmp_path / "missing.json", OLD, NEW) is False
    assert move_account(None, OLD, NEW) is False


def test_forget_in_the_session_is_not_undone(monkeypatch, tmp_path):
    # The controller sent FORGET before answering the INFORM: the state is
    # cleared and must stay cleared, even though /api/info gives a new ID.
    services, holder = _services(tmp_path, _state())

    _run(
        monkeypatch,
        services,
        [AdoptionResult(True, OLD, "admin")],
        during=lambda: holder.update(state=None),
    )

    assert holder["state"] is None


def test_the_switch_keeps_what_the_session_saved(monkeypatch, tmp_path):
    services, holder = _services(tmp_path, _state())

    _run(
        monkeypatch,
        services,
        [AdoptionResult(True, OLD, "admin")],
        during=lambda: holder.update(state=replace(holder["state"], config_version=7)),
    )

    assert holder["state"].controller_id == NEW
    assert holder["state"].config_version == 7
