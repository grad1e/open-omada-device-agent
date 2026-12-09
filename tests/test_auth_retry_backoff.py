"""A rejected Device Account is retried less and less often."""
from types import SimpleNamespace

import pytest

from open_omada_device_agent import discovery


class _Stop(Exception):
    pass


def _services(delay=3.0):
    state = SimpleNamespace(
        mac="02:aa:bb:cc:dd:01",
        controller_host="192.0.2.1",
        manage_port=29814,
        controller_id="controller-id",
        config_version=None,
        components=None,
    )
    return SimpleNamespace(
        settings=SimpleNamespace(reconnect_delay=delay, managed_reconnect_attempts=3),
        state_repository=SimpleNamespace(load=lambda: state),
    )


def _run(monkeypatch, outcomes):
    """Run the saved-session loop over ``outcomes``; returns the sleeps."""
    sleeps = []
    queue = list(outcomes)

    def adopt(**_k):
        outcome = queue.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def sleep(seconds):
        sleeps.append(seconds)
        if not queue:
            raise _Stop

    monkeypatch.setattr(discovery, "run_v2_adoption", adopt)
    monkeypatch.setattr(discovery.time, "sleep", sleep)
    with pytest.raises(_Stop):
        discovery._run_saved_managed_session(dump_tx=False, services=_services())
    return sleeps


def test_rejections_in_a_row_double_the_wait_up_to_a_minute(monkeypatch):
    rejected = discovery.AuthenticationRejected("bad account")
    assert _run(monkeypatch, [rejected] * 7) == [3, 6, 12, 24, 48, 60, 60]


def test_a_session_that_gets_past_auth_resets_the_wait(monkeypatch):
    rejected = discovery.AuthenticationRejected("bad account")
    synced = SimpleNamespace(reached_system_verify=True, inform_answered=True)
    assert _run(monkeypatch, [rejected, rejected, synced, rejected]) == [3, 6, 3, 3]
