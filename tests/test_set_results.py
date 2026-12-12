from open_omada_device_agent.adoption_messages import _set_response_body
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.set_results import SetResultLedger


def test_set_reply_lists_each_section_and_ssid_id():
    request = {
        "header": {"seq": 9, "type": 4096},
        "body": {
            "sequenceId": 7,
            "configVersionInc": 1,
            "ssid_2G": {"ssid": [{"id": 5, "ssidName": "lab"}, {"id": 6}]},
            "wirelessBasic_2G": {"channel": 6},
            "someList": [1, 2],
        },
    }

    body = _set_response_body(request, current_config_version=10)

    assert body == {
        "sequenceId": 7,
        "errcode": 0,
        "configVersion": 11,
        "ssid_2G": {"errCode": 0, "ssid": [{"id": 5, "errCode": 0}, {"id": 6, "errCode": 0}]},
        "wirelessBasic_2G": {"errCode": 0},
    }


def test_set_reply_lists_each_rate_limit_entry():
    request = {
        "header": {"seq": 9, "type": 4096},
        "body": {
            "sequenceId": 7,
            "configVersion": 12,
            "limits_5G": [
                {"id": 3, "limitType": 0, "enable": 0, "upLimit": 0, "downLimit": 0},
                {"id": 3, "limitType": 1, "enable": 0, "upLimit": 0, "downLimit": 0},
            ],
        },
    }

    body = _set_response_body(request, current_config_version=10, errcode=1, failed_keys=("limits_5G",))

    assert body["limits_5G"] == {
        "settings": [
            {"id": 3, "limitType": 0, "errCode": 1},
            {"id": 3, "limitType": 1, "errCode": 1},
        ],
        "errCode": 1,
    }


def test_failed_set_marks_every_section_failed():
    request = {"body": {"sequenceId": 8, "configVersionInc": 1, "lanSetting": {"mode": "dhcp"}}}

    body = _set_response_body(request, current_config_version=10, errcode=1)

    assert body["lanSetting"] == {"errCode": 1}
    assert body["configVersion"] == 10


def test_ui_config_sync_component_is_reported():
    assert ap_components_v2()["uiConfigSync"] == "1.1"


def test_reply_answered_in_the_same_session_is_never_reported():
    ledger = SetResultLedger()
    ledger.record({"sequenceId": 1, "errcode": 0})

    assert ledger.needs_reply()
    assert ledger.take_for_inform(10) == []
    assert not ledger.needs_reply()
    ledger.confirm(10)

    assert len(ledger) == 0
    ledger.start_session()
    assert ledger.take_for_inform(2) == []


def test_unconfirmed_reply_is_reported_in_the_next_session_until_answered():
    ledger = SetResultLedger()
    ledger.record({"sequenceId": 3, "errcode": 0, "lanSetting": {"errCode": 0}})
    ledger.take_for_inform(20)  # the session drops before INFORM_RESPONSE

    ledger.start_session()
    assert ledger.needs_reply()
    assert ledger.take_for_inform(2) == [{"sequenceId": 3, "errcode": 0, "lanSetting": {"errCode": 0}}]
    assert ledger.take_for_inform(3) == []  # sent once per session
    ledger.confirm(2)

    assert len(ledger) == 0


def test_a_later_answer_confirms_earlier_replies():
    ledger = SetResultLedger()
    ledger.record({"sequenceId": 1})
    ledger.take_for_inform(5)
    ledger.record({"sequenceId": 2})
    ledger.take_for_inform(6)

    ledger.confirm(6)

    assert len(ledger) == 0


def test_ledger_keeps_only_the_newest_entries():
    ledger = SetResultLedger(limit=2)
    for sequence_id in range(5):
        ledger.record({"sequenceId": sequence_id})
    ledger.start_session()

    assert [r["sequenceId"] for r in ledger.take_for_inform(1)] == [3, 4]
