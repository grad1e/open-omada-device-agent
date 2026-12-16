from open_omada_device_agent.adapters.inbound.ecsp.mappers.portal_auth import (
    parse_portal_auth_request,
)


def _session(user, **header):
    message = {"header": header, "body": {"authedUsers": [{"mac": "AA-BB-CC-DD-EE-FF", **user}]}}
    return parse_portal_auth_request(message).client_configs[0].session_timeout_seconds


def test_portal_session_length_from_epoch_seconds():
    assert _session({"rst": 1, "start": 1795666583, "end": 1795666583 + 8 * 3600}) == 28800


def test_portal_session_length_from_epoch_milliseconds():
    start = 1795666583000
    assert _session({"rst": 1, "start": start, "end": start + 3_600_000}) == 3600


def test_portal_session_length_missing_or_invalid_falls_back_to_default():
    assert _session({"rst": 1}) is None
    assert _session({"rst": 1, "start": 100, "end": 50}) is None
    assert _session({"rst": 1, "start": "x", "end": 50}) is None


def test_a_guest_who_logged_in_earlier_gets_the_time_that_is_left():
    start = 1795666583
    user = {"rst": 1, "start": start, "end": start + 8 * 3600}
    later = start + 3 * 3600
    assert _session(user, timestamp=later * 1000) == 5 * 3600
    in_ms = {"rst": 1, "start": start * 1000, "end": (start + 8 * 3600) * 1000}
    assert _session(in_ms, timestamp=later * 1000) == 5 * 3600


def test_the_ap_clock_is_used_without_a_timestamp_and_ignored_when_wrong(monkeypatch):
    start = 1795666583
    user = {"rst": 1, "start": start, "end": start + 3600}
    for now, left in ((start + 600, 3000), (0, 3600), (start + 999_999, 3600)):
        monkeypatch.setattr("time.time", lambda now=now: now)
        assert _session(user) == left


def test_a_login_that_is_over_by_the_controllers_clock_gets_no_full_session():
    start = 1795666583
    user = {"rst": 1, "start": start, "end": start + 3600}
    for now in (start + 3600, start + 9000):
        assert _session(user, timestamp=now * 1000) == 1
