from __future__ import annotations

import pytest

from open_omada_device_agent import adoption


@pytest.fixture(autouse=True)
def _fresh_session_seq():
    # The ECSP header seq carries over between sessions of one process.
    # Each test starts as a fresh agent.
    adoption.SESSION_SEQ.last = 0
    yield
    adoption.SESSION_SEQ.last = 0
