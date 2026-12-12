import json

from open_omada_device_agent import config
from open_omada_device_agent.adapters.inbound.ecsp.protocol import normalize_mac
from open_omada_device_agent.contexts.lifecycle.infrastructure.session_state import JsonSessionStateRepository
from open_omada_device_agent.contexts.lifecycle.domain import ManagedState


def _state(**fields):
    return ManagedState(
        version=1,
        mac=normalize_mac(config.MAC),
        controller_host="192.0.2.1",
        controller_id="0123456789abcdef0123456789abcdef",
        manage_port=29814,
        **fields,
    )


def test_managed_state_round_trip_does_not_persist_password(tmp_path):
    path = tmp_path / "state.json"
    repository = JsonSessionStateRepository(path, device_mac=config.MAC)
    saved = repository.save(
        _state(site_id="0123456789abcdef01234567", username="lab-user", config_version=7, sequence_id=9)
    )

    assert repository.load() == saved
    raw = json.loads(path.read_text())
    assert raw["manage_port"] == 29814
    assert "password" not in raw
    assert "device_password" not in raw


def test_clear_managed_state(tmp_path):
    repository = JsonSessionStateRepository(tmp_path / "state.json", device_mac=config.MAC)
    repository.save(_state())
    assert repository.clear() is True
    assert repository.load() is None
    assert repository.clear() is False


def test_json_repository_implements_lifecycle_persistence_port(tmp_path):
    repository = JsonSessionStateRepository(
        tmp_path / "managed.json",
        device_mac=config.MAC,
    )
    saved = repository.save(ManagedState(
        version=1,
        mac=normalize_mac(config.MAC),
        controller_host="192.0.2.1",
        controller_id="controller",
        manage_port=29814,
    ))

    assert repository.load() == saved
    assert repository.clear() is True
    assert repository.load() is None


def test_advertised_components_survive_a_restart(tmp_path):
    repository = JsonSessionStateRepository(
        tmp_path / "managed.json",
        device_mac=config.MAC,
    )
    saved = repository.save(ManagedState(
        version=1,
        mac=normalize_mac(config.MAC),
        controller_host="192.0.2.1",
        controller_id="controller",
        manage_port=29814,
        config_version=11,
        components=("roaming=1.3", "ssid=2.0"),
    ))

    assert repository.load() == saved
    raw = json.loads((tmp_path / "managed.json").read_text())
    del raw["components"]
    (tmp_path / "managed.json").write_text(json.dumps(raw))
    assert repository.load().components == ()


def test_controller_portal_ports_are_read_and_saved(tmp_path):
    from open_omada_device_agent.adoption import controller_portal_ports

    body = {"controllerSetting": {"portalHttpPort": 18088, "portalHttpsPort": 18843}}
    assert controller_portal_ports(body) == (18088, 18843)
    assert controller_portal_ports({"controllerSetting": {"portalHttpPort": 0}}) == (None, None)
    assert controller_portal_ports({}) == (None, None)

    repository = JsonSessionStateRepository(tmp_path / "managed.json", device_mac=config.MAC)
    saved = repository.save(ManagedState(
        version=1,
        mac=normalize_mac(config.MAC),
        controller_host="192.0.2.1",
        controller_id="controller",
        manage_port=29814,
        portal_http_port=18088,
        portal_https_port=18843,
    ))
    assert repository.load() == saved
    raw = json.loads((tmp_path / "managed.json").read_text())
    del raw["portal_http_port"], raw["portal_https_port"]
    (tmp_path / "managed.json").write_text(json.dumps(raw))
    assert repository.load().portal_http_port is None
