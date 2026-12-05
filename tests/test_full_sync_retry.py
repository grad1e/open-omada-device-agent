from open_omada_device_agent.adoption_messages import CONFIG_ERROR, CONFIG_OK
from open_omada_device_agent.adoption import (
    FULL_SYNC_RETRY_SECONDS,
    SetOutcome,
    negotiation_version,
    outcome_after_set,
)

FULL = {"sequenceId": 3, "configVersion": 1}
INC = {"sequenceId": 4, "configVersionInc": 1}


def _outcome(body, errcode, *, version=1, pending=False, now=1000.0, last=None):
    return outcome_after_set(
        body=body,
        errcode=errcode,
        applied_version=version,
        full_sync_pending=pending,
        now=now,
        last_retry_at=last,
    )


def test_applied_full_sync_saves_its_version():
    assert _outcome(FULL, CONFIG_OK, version=5) == SetOutcome(True, 5, False, False)


def test_applied_full_sync_clears_a_pending_one():
    assert _outcome(FULL, CONFIG_OK, version=5, pending=True) == SetOutcome(True, 5, False, False)


def test_failed_full_sync_saves_version_zero_and_marks_pending():
    # The answer keeps the old version; the state file gets 0 so a restart
    # asks for a full sync.
    assert _outcome(FULL, CONFIG_ERROR, version=0) == SetOutcome(True, 0, True, False)


def test_failed_incremental_set_changes_nothing():
    assert _outcome(INC, CONFIG_ERROR, version=4) == SetOutcome(False, 4, False, False)
    assert _outcome(INC, CONFIG_ERROR, version=4, pending=True) == SetOutcome(False, 4, True, False)


def test_incremental_set_in_sync_saves_its_version():
    assert _outcome(INC, CONFIG_OK, version=6) == SetOutcome(True, 6, False, False)


def test_incremental_set_after_failed_full_sync_keeps_zero_and_reconnects():
    # Lab case: full sync refused (an SSID the AP cannot run), the user turns
    # that SSID off, and the incremental SET applies. Adding its
    # configVersionInc to the old version would hide the missed full sync.
    assert _outcome(INC, CONFIG_OK, version=1, pending=True) == SetOutcome(True, 0, True, True)


def test_reconnect_retry_is_rate_limited():
    early = 1000.0 + FULL_SYNC_RETRY_SECONDS - 1
    late = 1000.0 + FULL_SYNC_RETRY_SECONDS
    assert _outcome(INC, CONFIG_OK, pending=True, now=early, last=1000.0).reconnect is False
    assert _outcome(INC, CONFIG_OK, pending=True, now=early, last=1000.0).saved_version == 0
    assert _outcome(INC, CONFIG_OK, pending=True, now=late, last=1000.0).reconnect is True


def test_one_off_command_after_failed_full_sync_does_not_reconnect():
    # rogueApScan and similar carry no version and change no config.
    body = {"sequenceId": 5, "rogueApScan": {}}
    assert _outcome(body, CONFIG_OK, pending=True) == SetOutcome(True, 0, True, False)


def test_saved_version_zero_asks_for_full_sync_on_reconnect():
    assert negotiation_version(
        managed_reconnect=True, known_config_version=0, known_components=(), components=()
    ) == 0
