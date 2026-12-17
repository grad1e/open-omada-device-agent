from __future__ import annotations

import pytest

from open_omada_device_agent import adoption
from open_omada_device_agent.adapters.outbound.openwrt.guest_guard import RequiredGuard


@pytest.fixture(autouse=True)
def _fresh_session_seq():
    # The ECSP header seq carries over between sessions of one process.
    # Each test starts as a fresh agent.
    adoption.SESSION_SEQ.last = 0
    yield
    adoption.SESSION_SEQ.last = 0


@pytest.fixture(autouse=True)
def _no_guest_guard_required(monkeypatch):
    # The bootstrap sets this for the whole process.
    monkeypatch.setattr(RequiredGuard, "script", None)
