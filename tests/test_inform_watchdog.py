from open_omada_device_agent.inform_watchdog import MISSED_INFORM_LIMIT, InformWatchdog


def test_expires_after_the_limit_of_unanswered_informs():
    watchdog = InformWatchdog()
    for _ in range(MISSED_INFORM_LIMIT - 1):
        watchdog.sent()
    assert not watchdog.expired()
    watchdog.sent()
    assert watchdog.expired()
    assert watchdog.unanswered == MISSED_INFORM_LIMIT


def test_an_answer_resets_the_count():
    watchdog = InformWatchdog(limit=2)
    watchdog.sent()
    watchdog.answered()
    watchdog.sent()
    assert not watchdog.expired()
    assert watchdog.unanswered == 1
