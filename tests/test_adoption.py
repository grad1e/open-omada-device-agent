import time
from types import SimpleNamespace

from open_omada_device_agent import config
from open_omada_device_agent.adapters.outbound.openwrt.device_profile import (
    GenericOpenWrtAccessPointProfile,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.application.configuration import ApplyConfigurationResult
from open_omada_device_agent.bootstrap import AgentSettings, build_runtime
from open_omada_device_agent.adoption_handlers import (
    _apply_config_update,
    _handle_portal_auth_request,
    _handle_managed_get_request,
    _send_forget_response,
    _send_get_response,
    _send_device_notify,
    _send_notify_reply,
    _send_portal_query,
    _send_set_response,
)
from open_omada_device_agent.adoption_messages import (
    CONFIG_ERROR,
    _describe_config_update,
    _device_negotiation_body,
    _get_response_body,
    _project_inform_body,
    _notify_reply_body,
    _preconnect_body,
    _set_response_body,
)
from open_omada_device_agent.discovery import build_discovery
from open_omada_device_agent.capabilities import AP_COMPONENTS_V2, AP_WLAN_COMPONENTS_V2
from open_omada_device_agent.contexts.wireless.domain import RadioBand
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType, decode_frame


class RecordingSocket:
    def __init__(self):
        self.sent = b""

    def sendall(self, data):
        self.sent += data


class RecordingConfiguration:
    def __init__(self, result=None):
        self.result = result or ApplyConfigurationResult(applied=True, changed=True)
        self.updates = []

    def execute(self, update):
        self.updates.append(update)
        return self.result


def _recording_services(configuration):
    return SimpleNamespace(
        configuration=configuration,
        settings=AgentSettings.from_environment(),
    )


def test_device_negotiation_has_required_non_null_v2_fields():
    body = _device_negotiation_body("0123456789abcdef0123456789abcdef", profile=build_runtime(AgentSettings.from_environment()).device_profile)

    assert body["configVersion"] == 0
    assert isinstance(body["devCap"], dict)
    assert body["devCap"]["meshChainNum"] == 0
    for key, version in AP_COMPONENTS_V2.items():
        assert body["components_v2"][key] == version
    assert body["components_v2"]
    assert isinstance(body["radioCap"], list)
    assert isinstance(body["channelInfo"], list)
    assert body["controllerSetting"] == {
        "controllerId": "0123456789abcdef0123456789abcdef"
    }
    assert body["deviceInfo"]["model"]
    assert "ip" not in body["deviceInfo"]
    assert "isFactory" not in body["deviceInfo"]
    assert isinstance(body["deviceMisc"], dict)


def test_advertised_v2_component_versions_have_ecsp_major_minor_shape():
    for name, version in (AP_COMPONENTS_V2 | AP_WLAN_COMPONENTS_V2).items():
        major, minor = version.split(".")
        assert name
        assert major.isdigit()
        assert minor.isdigit()


def test_device_negotiation_advertises_openwrt_wlan_capabilities():
    profile = GenericOpenWrtAccessPointProfile(
        AgentSettings.from_environment(),
        ip_address=lambda: "192.0.2.10",
        capabilities=PlatformCapabilities(
            platform="openwrt",
            has_uci=True,
            has_ubus=True,
            radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
            max_ssids=4,
            supports_wlan_config=True,
            supports_wpa2_psk=True,
            supports_dhcp_tracking=True,
        ),
    )

    body = _device_negotiation_body("controller-id", profile=profile)

    assert body["components_v2"]["wlanBasic"] == "2.2"
    assert body["components_v2"]["ssid"] == "2.20"
    assert body["components_v2"]["wlanInform"] == "2.1"
    assert body["components_v2"]["ssidInform"] == "2.0"
    assert body["components_v2"]["clientInform"] == "2.0"
    assert body["radioCap"][0]["radioId"] == 0
    assert body["radioCap"][0]["supportSsidNum"] == 4
    assert body["channelInfo"][0]["radioId"] == 0
    assert body["channelInfo"][0]["band"] == "2.4G"
    assert body["channelInfo"][0]["channelList"][0] == {
        "fr": 2412,
        "vl": 1,
        "mPow": 20,
        "cFlag": 0x10000 | 0x20000 | 0x40000 | 0xE0,
        "dFlag": 0,
        "lm": 1,
        "mPowOd": 0,
        "cFlagOd": 0,
    }
    for radio in body["channelInfo"]:
        for channel in radio["channelList"]:
            assert channel["cFlag"] & 0x10000, (radio["band"], channel["vl"])


def test_post_adoption_inform_is_not_factory_and_requests_reply_when_asked():
    body = _project_inform_body(services=build_runtime(AgentSettings.from_environment()), need_reply=True, started_at=time.monotonic() - 5)

    assert body["needReply"] == 1
    assert body["deviceInfo"]["isFactory"] is False
    days, clock = body["deviceInfo"]["upTime"].split(" days ")
    hours, minutes, seconds = (int(part) for part in clock.split(":"))
    assert int(days) * 86400 + hours * 3600 + minutes * 60 + seconds >= 4
    assert body["deviceInfo"]["model"]


def test_inform_enriches_active_hostapd_clients_with_dhcp_leases(tmp_path, monkeypatch):
    from open_omada_device_agent.contexts.clients.domain import WirelessClientState

    leases = tmp_path / "dhcp.leases"
    leases.write_text(
        "1000 aa:bb:cc:dd:ee:ff 192.0.2.10 phone *\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "DHCP_LEASE_FILE", str(leases))
    monkeypatch.setattr(
        "open_omada_device_agent.bootstrap.runtime.collect_openwrt_wireless_clients",
        lambda **_kwargs: (
            WirelessClientState(mac="aa:bb:cc:dd:ee:ff", ssid="guest", rssi=-55),
        ),
    )
    monkeypatch.setattr(
        "open_omada_device_agent.bootstrap.runtime.collect_opennds_clients",
        lambda **_kwargs: (),
    )

    from open_omada_device_agent.bootstrap import AgentSettings, build_runtime
    build_runtime.cache_clear()
    body = _project_inform_body(services=build_runtime(AgentSettings.from_environment()), need_reply=False, started_at=time.monotonic())

    assert body["clients"][0]["mac"] == "AA-BB-CC-DD-EE-FF"
    assert body["clients"][0]["ip"] == "192.0.2.10"
    assert body["clients"][0]["name"] == "phone"


def test_managed_reconnect_preconnect_uses_v2_rebuild_shape():
    controller_id = "0123456789abcdef0123456789abcdef"
    body = _preconnect_body(controller_id, profile=build_runtime(AgentSettings.from_environment()).device_profile, managed_reconnect=True)

    assert body["rebuild"] == 1
    assert body["deviceInfo"]["isFactory"] is False
    assert body["controllerSetting"]["controllerId"] == controller_id


def test_first_adoption_preconnect_keeps_prelink_shape():
    controller_id = "0123456789abcdef0123456789abcdef"
    body = _preconnect_body(controller_id, profile=build_runtime(AgentSettings.from_environment()).device_profile)

    assert body["rebuild"] == 0
    assert body["controllerSetting"]["controllerId"] == controller_id


def test_inform_reports_minimal_wired_lan_info():
    body = _project_inform_body(services=build_runtime(AgentSettings.from_environment()), need_reply=False, started_at=time.monotonic())

    assert float(body["lanInfo"]["rate"]) > 0
    assert isinstance(body["lanInfo"]["duplex"], int)
    assert body["lanInfo"]["port"]


def test_set_response_uses_request_body_sequence_and_config_version():
    request = {
        "header": {"seq": 77, "type": 4096},
        "body": {
            "sequenceId": 2,
            "configVersion": 1,
            "led": {"enable": "on"},
        },
    }

    assert _set_response_body(request) == {
        "sequenceId": 2,
        "errcode": 0,
        "configVersion": 1,
        "led": {"errCode": 0},
    }


def test_set_response_can_report_local_config_failure_without_advancing_version():
    request = {
        "header": {"seq": 88, "type": 4096},
        "body": {
            "sequenceId": 14,
            "configVersionInc": 1,
            "ssid_2G": {"ssid": [{"ssidName": "unsupported"}]},
        },
    }

    assert _set_response_body(
        request, current_config_version=2, errcode=CONFIG_ERROR
    ) == {
        "sequenceId": 14,
        "errcode": 1,
        "configVersion": 2,
        "ssid_2G": {"errCode": 1, "ssid": []},
    }


def test_set_failed_only_by_unknown_keys_marks_only_those_sections():
    request = {
        "header": {"seq": 88, "type": 4096},
        "body": {
            "sequenceId": 14,
            "configVersion": 7,
            "ssid_2G": {"ssid": [{"id": 5, "ssidName": "example"}]},
            "led": {"enable": 1},
            "futureFeature": {"enable": 1},
        },
    }

    body = _set_response_body(
        request, current_config_version=2, errcode=CONFIG_ERROR, failed_keys=("futureFeature",)
    )

    assert body["errcode"] == 1
    assert body["ssid_2G"] == {"errCode": 0, "ssid": [{"id": 5, "errCode": 0}]}
    assert body["led"] == {"errCode": 0}
    assert body["futureFeature"] == {"errCode": 1}


def test_failed_keys_come_only_from_unknown_keys_when_ports_succeed():
    from open_omada_device_agent.application.configuration import ApplyDeviceConfiguration

    def port(result):
        return SimpleNamespace(reconcile=lambda _u, _c: result)

    def execute(result):
        update = parse_config_body({"led": {"enable": 1}, "futureFeature": {"enable": 1}})
        return ApplyDeviceConfiguration(
            capability_detector=lambda: None, platform_ports=(), command_ports=(port(result),)
        ).execute(update)

    assert execute(ApplyConfigurationResult(True, True)).failed_keys == ("futureFeature",)
    # A port error cannot be tied to a section: every section fails.
    assert execute(ApplyConfigurationResult(True, True, "partly failed")).failed_keys == ()


def test_set_response_derives_absolute_version_from_config_version_inc():
    request = {
        "header": {"seq": 88, "type": 4096},
        "body": {
            "sequenceId": 14,
            "configVersionInc": 1,
            "led": {"enable": "on", "locate": False},
        },
    }

    assert _set_response_body(request, current_config_version=2) == {
        "sequenceId": 14,
        "errcode": 0,
        "configVersion": 3,
        "led": {"errCode": 0},
    }


def test_forget_response_uses_confirmed_response_type_without_seq():
    sock = RecordingSocket()

    response_type = _send_forget_response(
        sock,
        {"header": {"type": int(MessageType.FORGET_REQUEST), "seq": 99}},
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert response_type is MessageType.FORGET_RESPONSE
    assert message["header"]["type"] == int(MessageType.FORGET_RESPONSE)
    assert "seq" not in message["header"]
    assert message["header"]["dest"] == "controller-id"
    assert message["body"] == {}


def test_forget_no_reset_response_uses_no_reset_type():
    sock = RecordingSocket()

    response_type = _send_forget_response(
        sock,
        {"header": {"type": int(MessageType.FORGET_REQUEST_NO_RESET), "seq": 99}},
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert response_type is MessageType.FORGET_RESPONSE_NO_RESET
    assert message["header"]["type"] == int(MessageType.FORGET_RESPONSE_NO_RESET)
    assert "seq" not in message["header"]


def test_get_response_reports_unsupported_keys_without_success():
    request = {
        "header": {"type": int(MessageType.GET_REQUEST), "seq": 42},
        "body": {"sequenceId": 12, "powerControl": {}},
    }

    assert _get_response_body(request) == {
        "sequenceId": 12,
        "errcode": 1,
        "unsupportedKeys": ["powerControl"],
    }


def test_send_get_response_preserves_header_sequence():
    sock = RecordingSocket()

    sequence_id, errcode = _send_get_response(
        sock,
        {
            "header": {"type": int(MessageType.GET_REQUEST), "seq": 42},
            "body": {"sequenceId": 12, "gps": {}},
        },
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert sequence_id == 12
    assert errcode == 1
    assert message["header"]["type"] == int(MessageType.GET_RESPONSE)
    assert message["header"]["seq"] == 42
    assert message["body"]["unsupportedKeys"] == ["gps"]


def test_managed_get_request_passes_session_services_to_response_handler():
    sock = RecordingSocket()
    services = build_runtime(AgentSettings.from_environment())

    sequence_id, errcode = _handle_managed_get_request(
        sock,
        {
            "header": {"type": int(MessageType.GET_REQUEST), "seq": 91},
            "body": {"sequenceId": 17, "powerControl": {}},
        },
        controller_id="controller-id",
        dump_json=False,
        services=services,
    )

    response = decode_frame(sock.sent)
    assert (sequence_id, errcode) == (17, 1)
    assert response["header"]["seq"] == 91
    assert response["body"]["unsupportedKeys"] == ["powerControl"]


def test_notify_reply_body_preserves_notify_id_and_subject():
    request = {
        "header": {"type": int(MessageType.NOTIFY_REQUEST), "seq": 7},
        "body": {"nid": 99, "sub": 15, "ctnt": {"value": True}},
    }

    assert _notify_reply_body(request) == {
        "nid": 99,
        "sub": 15,
        "err": 1,
        "rst": {"error": "unsupported notify request"},
    }


def test_send_notify_reply_uses_v2_reply_for_v2_request():
    sock = RecordingSocket()

    replied = _send_notify_reply(
        sock,
        {
            "header": {"type": int(MessageType.NOTIFY_REQUEST_V2), "seq": 7},
            "body": {"nid": 99, "sub": 15, "ctnt": {"value": True}},
        },
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert replied is True
    assert message["header"]["type"] == int(MessageType.NOTIFY_REPLY_V2)
    assert message["header"]["seq"] == 7
    assert message["body"]["nid"] == 99
    assert message["body"]["sub"] == 15
    assert message["body"]["err"] == 1


def test_device_notify_uses_plain_notify_type_for_troubleshooting():
    # 6.3.0.111 only handles NOTIFY_REQUEST_V2 from OLTs ("Not supported
    # device type: ap"); AP troubleshooting must use NOTIFY_REQUEST (80).
    sock = RecordingSocket()

    _send_device_notify(
        sock,
        seq=3,
        notify_id=1,
        subject=5,
        content={"cmdId": "c1", "troubleshooting": {"msg": "", "seq": 0, "finish": 1}},
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert message["header"]["type"] == int(MessageType.NOTIFY_REQUEST) == 80
    assert message["body"] == {
        "nid": 1,
        "sub": 5,
        "nre": 1,
        "ctnt": {"cmdId": "c1", "troubleshooting": {"msg": "", "seq": 0, "finish": 1}},
    }


def test_send_notify_reply_honors_no_reply_flag():
    sock = RecordingSocket()

    replied = _send_notify_reply(
        sock,
        {
            "header": {"type": int(MessageType.NOTIFY_REQUEST), "seq": 7},
            "body": {"nid": 99, "sub": 15, "nre": 1},
        },
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    assert replied is False
    assert sock.sent == b""


def test_portal_auth_request_applies_hyphenated_omada_mac_and_replies():
    sock = RecordingSocket()
    configuration = RecordingConfiguration()

    sequence_id, errcode = _handle_portal_auth_request(
        sock,
        {
            "header": {"type": int(MessageType.EVENT_PORTAL_AUTH), "seq": 501},
            "body": {
                "authedUsers": [
                    {
                        "mac": "02-AA-BB-CC-DD-01",
                        "rst": 1,
                        "ssid": "Example - Guest Café",
                        "rid": 1,
                        "start": 1787784794,
                        "end": 1787788394,
                    }
                ]
            },
        },
        controller_id="controller-id",
        dump_json=False,
        services=_recording_services(configuration),
    )

    assert (sequence_id, errcode) == (501, 0)
    assert len(configuration.updates) == 1
    client_config = configuration.updates[0].client_configs[0]
    assert client_config.client_mac == "02-AA-BB-CC-DD-01"
    assert client_config.unauthenticated is False
    assert client_config.session_timeout_seconds == 3600
    assert client_config.raw["ssid"] == "Example - Guest Café"
    message = decode_frame(sock.sent)
    assert message["header"]["type"] == int(MessageType.EVENT_PORTAL_AUTH_RESPONSE)
    assert message["header"]["seq"] == 501
    assert message["header"]["dest"] == "controller-id"
    assert message["body"] == {"err": 0}


def test_portal_auth_request_without_sequence_applies_without_response():
    sock = RecordingSocket()
    configuration = RecordingConfiguration()

    sequence_id, errcode = _handle_portal_auth_request(
        sock,
        {
            "header": {"type": int(MessageType.EVENT_PORTAL_AUTH)},
            "body": {"authedUsers": [{"mac": "02-AA-BB-CC-DD-01", "rst": 0}]},
        },
        controller_id="controller-id",
        dump_json=False,
        services=_recording_services(configuration),
    )

    assert (sequence_id, errcode) == (None, 0)
    assert configuration.updates[0].client_configs[0].unauthenticated is True
    assert sock.sent == b""


def test_portal_auth_request_skips_ppsk_results_not_supported_by_opennds():
    sock = RecordingSocket()
    configuration = RecordingConfiguration()

    sequence_id, errcode = _handle_portal_auth_request(
        sock,
        {
            "header": {"type": int(MessageType.EVENT_PORTAL_AUTH), "seq": 502},
            "body": {"authedUsers": [{"mac": "02-AA-BB-CC-DD-01", "rst": 2}]},
        },
        controller_id="controller-id",
        dump_json=False,
        services=_recording_services(configuration),
    )

    assert (sequence_id, errcode) == (502, 0)
    assert configuration.updates[0].client_configs == ()
    assert decode_frame(sock.sent)["body"] == {"err": 0}


def test_set_response_rejects_increment_when_current_version_is_unknown():
    request = {
        "header": {"seq": 89, "type": 4096},
        "body": {"sequenceId": 15, "configVersionInc": 1},
    }

    try:
        _set_response_body(request)
    except RuntimeError as exc:
        assert "local config version is unknown" in str(exc)
    else:
        raise AssertionError("incremental SET without a current version must fail")


def test_device_negotiation_reports_persisted_config_version_on_reconnect():
    body = _device_negotiation_body("controller-id", profile=build_runtime(AgentSettings.from_environment()).device_profile, config_version=7)
    assert body["configVersion"] == 7


def test_managed_rediscovery_is_not_factory_new():
    msg = build_discovery(
        1,
        "0123456789abcdef0123456789abcdef",
        "0123456789abcdef01234567",
        settings=build_runtime(AgentSettings.from_environment()).settings,
        profile=build_runtime(AgentSettings.from_environment()).device_profile,
        managed_restart=True,
    )
    assert msg["body"]["deviceInfo"]["isFactory"] is False
    assert msg["header"]["dest"] == "0123456789abcdef01234567"


def test_initial_discovery_keeps_factory_identity():
    msg = build_discovery(
        1,
        "0123456789abcdef0123456789abcdef",
        "0123456789abcdef01234567",
        settings=build_runtime(AgentSettings.from_environment()).settings,
        profile=build_runtime(AgentSettings.from_environment()).device_profile,
    )
    assert msg["body"]["deviceInfo"]["isFactory"] is True


def test_describe_config_update_reports_domains_without_secrets():
    update = parse_config_body(
        {
            "sequenceId": 10,
            "configVersionInc": 1,
            "wirelessBasic_2G": {"radioId": 1, "radioEnable": True},
            "ssid_2G": {
                "radioId": 1,
                "ssid": [{"ssidName": "private", "pskKey": "do-not-log"}],
            },
            "managementVlan": {
                "managementVlanEnable": "on",
                "managementVlanId": 20,
            },
            "portalFreePolicyConfig": {
                "portalFreePolicy": [{}],
                "urlPortalFreePolicy": [{}, {}],
            },
        }
    )

    description = _describe_config_update(update)

    assert "sequenceId=10" in description
    assert "radios=1[2g]" in description
    assert "wlans=1[2g]" in description
    assert "managementVlan=on:20" in description
    assert "portalFreePolicy=l2:1,url:2" in description
    assert "private" not in description
    assert "do-not-log" not in description


def test_apply_config_update_rejects_unhandled_keys_without_fake_ack():
    update = parse_config_body({"unsupportedCommand": {"enabled": True}})

    assert _apply_config_update(update, services=build_runtime(AgentSettings.from_environment())) == (
        CONFIG_ERROR,
        ("unsupportedCommand",),
    )


def test_set_response_keeps_version_for_one_off_commands():
    # Controller 6.3.0.111 sends Interference Detection "Scan" as
    # {"sequenceId": n, "rogueApScan": {...}} with no version at all.
    request = {
        "header": {"seq": 90, "type": 4096},
        "body": {"sequenceId": 3, "rogueApScan": {"type": 0}},
    }

    assert _set_response_body(request, current_config_version=15) == {
        "sequenceId": 3,
        "errcode": 0,
        "configVersion": 15,
        "rogueApScan": {"errCode": 0},
    }


def test_negotiation_reports_lan_setting_only_when_managed():
    def profile(**kwargs):
        return GenericOpenWrtAccessPointProfile(
            AgentSettings.from_environment(),
            ip_address=lambda: "192.0.2.10",
            capabilities=PlatformCapabilities(platform="openwrt"),
            **kwargs,
        )

    report = {"connType": 0, "ipAddr": "192.0.2.2", "netMask": "255.255.255.0"}
    managed = _device_negotiation_body("controller-id", profile=profile(lan_setting=lambda: report))
    unmanaged = _device_negotiation_body("controller-id", profile=profile())

    assert managed["lanSetting"] == report
    assert "lanSetting" not in unmanaged


def test_incremental_set_with_unknown_config_version_is_answered_as_failed():
    # An adoption whose first full sync failed saves no version. The next
    # small SET must get a failed answer, not end the agent.
    sock = RecordingSocket()
    configuration = RecordingConfiguration()
    request = {
        "header": {"seq": 90, "type": int(MessageType.SET_REQUEST)},
        "body": {"sequenceId": 16, "configVersionInc": 1},
    }

    version, sequence_id, errcode = _send_set_response(
        sock,
        request,
        controller_id="controller-id",
        current_config_version=None,
        dump_json=False,
        services=_recording_services(configuration),
    )

    assert (version, sequence_id, errcode) == (0, 16, 1)
    assert decode_frame(sock.sent)["body"] == {"sequenceId": 16, "errcode": 1, "configVersion": 0}


def test_set_with_an_unusable_header_seq_changes_nothing():
    sock = RecordingSocket()
    configuration = RecordingConfiguration()
    request = {
        "header": {"seq": "x", "type": int(MessageType.SET_REQUEST)},
        "body": {"sequenceId": 16, "configVersion": 6, "led": {"enable": 1}},
    }
    _, _, errcode = _send_set_response(
        sock, request, controller_id="controller-id", current_config_version=5, dump_json=False,
        services=SimpleNamespace(configuration=NeverRun(), settings=_recording_services(configuration).settings),
    )
    assert errcode == 1
    assert not sock.sent


class NeverRun:
    def execute(self, update):
        raise AssertionError("the SET was applied")


def test_set_without_sequence_id_sends_nothing_and_does_not_raise():
    sock = RecordingSocket()
    request = {"header": {"seq": 91, "type": int(MessageType.SET_REQUEST)}, "body": {"configVersionInc": 1}}

    _, _, errcode = _send_set_response(
        sock,
        request,
        controller_id="controller-id",
        current_config_version=5,
        dump_json=False,
        services=_recording_services(RecordingConfiguration()),
    )

    assert errcode == 1
    assert sock.sent == b""


def test_reconnect_asks_for_full_sync_when_components_changed():
    from open_omada_device_agent.adoption import component_fingerprint, negotiation_version

    before = component_fingerprint({"ssid": "2.0", "wlanBasic": "2.0"})
    after = component_fingerprint({"ssid": "2.0", "wlanBasic": "2.0", "roaming": "1.3"})

    def version(known, now, *, reconnect=True, saved=11):
        return negotiation_version(
            managed_reconnect=reconnect, known_config_version=saved,
            known_components=known, components=now,
        )

    assert version(before, before) == 11
    assert version(before, after) == 0
    # A state file from before components were saved: one full sync.
    assert version((), after) == 0
    assert version(before, before, reconnect=False) == 0
    assert version(before, before, saved=None) == 0


def test_saved_components_change_only_after_a_full_sync_is_applied():
    from open_omada_device_agent.adoption import (
        components_after_set,
        components_to_save_at_start,
    )

    old = ("ssid=2.0",)
    new = ("roaming=1.3", "ssid=2.0")

    # A reconnect that asked for a full sync keeps the old list for now.
    start = components_to_save_at_start(
        managed_reconnect=True, negotiation_config_version=0,
        known_components=old, components=new,
    )
    assert start == old
    # No sync asked (same list), or a first adoption: the current list.
    assert components_to_save_at_start(
        managed_reconnect=True, negotiation_config_version=11,
        known_components=new, components=new,
    ) == new
    assert components_to_save_at_start(
        managed_reconnect=False, negotiation_config_version=0,
        known_components=(), components=new,
    ) == new

    # An incremental SET or a failed full SET leaves it unchanged.
    assert components_after_set(start, new, applied=True, body={"configVersionInc": 1}) == old
    assert components_after_set(start, new, applied=False, body={"configVersion": 12}) == old
    assert components_after_set(start, new, applied=True, body=None) == old
    # An applied full sync saves the new list.
    assert components_after_set(start, new, applied=True, body={"configVersion": 12}) == new


def test_turning_on_ip_settings_asks_for_full_sync():
    from open_omada_device_agent.adoption import negotiation_version, session_fingerprint

    def profile(report):
        return GenericOpenWrtAccessPointProfile(
            AgentSettings.from_environment(),
            ip_address=lambda: "192.0.2.10",
            capabilities=PlatformCapabilities(platform="openwrt"),
            lan_setting=report,
        )

    off = session_fingerprint(profile(None))
    on = session_fingerprint(profile(lambda: {"connType": 1}))
    # LAN proto Omada has no name for (or uci failed): still managed.
    unknown = session_fingerprint(profile(lambda: None))

    assert "local:lanSetting" not in off
    assert on == unknown == (*off, "local:lanSetting")
    assert negotiation_version(
        managed_reconnect=True, known_config_version=11, known_components=off, components=on
    ) == 0


def test_first_adoption_saves_no_config_version_until_a_set_applies():
    from open_omada_device_agent.adoption import version_to_save_at_start

    assert version_to_save_at_start(managed_reconnect=False, config_version=7) is None
    assert version_to_save_at_start(managed_reconnect=True, config_version=7) == 7


def test_portal_query_asks_about_guests_at_the_portal():
    # Type 64 with queryInfos, as the home EAP650s send it (Observed).
    sock = RecordingSocket()

    _send_portal_query(
        sock,
        seq=4,
        query_infos=[{"mac": "02-AA-BB-CC-DD-01", "ssid": "guest-portal", "rid": 1}],
        controller_id="controller-id",
        dump_json=False,
        services=build_runtime(AgentSettings.from_environment()),
    )

    message = decode_frame(sock.sent)
    assert message["header"]["type"] == int(MessageType.EVENT_PORTAL_QUERY) == 64
    assert message["header"]["seq"] == 4
    assert message["body"] == {
        "queryInfos": [{"mac": "02-AA-BB-CC-DD-01", "ssid": "guest-portal", "rid": 1}]
    }
