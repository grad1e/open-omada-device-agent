from open_omada_device_agent.contexts.clients.domain import ClientPortalState, WirelessClientState
from open_omada_device_agent.projections.inform import InformAssembler, LanObservation


def test_inform_assembler_separates_observation_from_wire_projection():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap", "isFactory": True},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (WirelessClientState(mac="aa:bb:cc:dd:ee:ff", rssi=-60),),
        client_projection=lambda clients: [{"mac": clients[0].mac}],
        wireless_projection=lambda: {"wSettings_2G": {"ch": "6"}},
    )

    body = assembler.build(need_reply=True, uptime=12)

    assert body["deviceInfo"]["upTime"] == "0 days 00:00:12"
    assert body["deviceInfo"]["isFactory"] is False
    assert body["clients"] == [{"mac": "aa:bb:cc:dd:ee:ff"}]
    assert body["wSettings_2G"] == {"ch": "6"}


def test_inform_assembler_projects_portal_auth_clients():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (
            WirelessClientState(
                mac="aa:bb:cc:dd:ee:ff",
                rssi=-60,
                portal_state=ClientPortalState.AUTHENTICATED,
            ),
            WirelessClientState(mac="02:00:00:00:00:02", rssi=-70),
        ),
        client_projection=lambda clients: [
            {"mac": "AA-BB-CC-DD-EE-FF"},
            {"mac": "02-00-00-00-00-02"},
        ],
        wireless_projection=lambda: {},
    )

    body = assembler.build(need_reply=False, uptime=0)

    assert body["portalAuthClients"] == [{"mac": "AA-BB-CC-DD-EE-FF"}]


def test_inform_assembler_preserves_device_uptime_when_adapter_reports_it():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap", "upTime": 99},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
    )

    body = assembler.build(need_reply=False, uptime=12)

    assert body["deviceInfo"]["upTime"] == "0 days 00:01:39"


def test_uptime_uses_the_controller_days_hh_mm_ss_format():
    from open_omada_device_agent.projections.inform import format_uptime

    assert format_uptime(0) == "0 days 00:00:00"
    assert format_uptime(2892) == "0 days 00:48:12"
    assert format_uptime(183845) == "2 days 03:04:05"  # parsed back to 183845 by the controller


def test_clients_without_a_signal_reading_are_left_out():
    projected = []
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (
            WirelessClientState(mac="aa:bb:cc:dd:ee:ff", rssi=-60),
            WirelessClientState(mac="02:00:00:00:00:02"),  # just re-associated
        ),
        client_projection=lambda clients: projected.extend(clients)
        or [{"mac": client.mac} for client in clients],
        wireless_projection=lambda: {},
    )

    body = assembler.build(need_reply=False, uptime=0)

    assert body["clients"] == [{"mac": "aa:bb:cc:dd:ee:ff"}]
    assert [client.mac for client in projected] == ["aa:bb:cc:dd:ee:ff"]


def _assembler(rogue_aps=None):
    return InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        rogue_aps=rogue_aps,
    )


def test_inform_assembler_adds_rogue_ap_list_only_when_present():
    item = {"mac": "00-00-5E-00-53-01", "ssid": "n", "rid": 0, "ch": 1, "sec": 10, "pm": 7}

    assert "rogueApList" not in _assembler().build(need_reply=False, uptime=1)
    assert "rogueApList" not in _assembler(lambda: []).build(need_reply=False, uptime=1)
    assert _assembler(lambda: [item]).build(need_reply=False, uptime=1)["rogueApList"] == [item]


def test_only_logged_in_portal_clients_are_reported_as_portal_authed():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (
            WirelessClientState(
                mac="02:00:00:00:00:01",
                rssi=-60,
                portal_state=ClientPortalState.UNAUTHENTICATED,
            ),
        ),
        client_projection=lambda clients: [{"mac": "02-00-00-00-00-01"}],
        wireless_projection=lambda: {},
    )

    body = assembler.build(need_reply=False, uptime=0)

    # Left out, not [], so a failed openNDS read cannot log guests out.
    assert "portalAuthClients" not in body


def test_inform_adds_connection_records_when_there_are_some() -> None:
    records = [{"ssidTbl": [], "bssidTbl": [], "record": [{"mac": "02-AA-BB-CC-DD-01"}]}, None]

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        connection_records=lambda: records.pop(0),
    )

    assert assembler.build(need_reply=False, uptime=1)["connRec"]["record"] == [
        {"mac": "02-AA-BB-CC-DD-01"}
    ]
    assert "connRec" not in assembler.build(need_reply=False, uptime=1)


def test_inform_adds_radio_access_when_the_watcher_runs() -> None:
    item = {"rid": 1, "devNum": 2, "probeReqNum": 9, "authNum": 1}
    access = [[item], None]

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        radio_access=lambda: access.pop(0),
    )

    assert assembler.build(need_reply=False, uptime=1)["radioAccess"] == [item]
    assert "radioAccess" not in assembler.build(need_reply=False, uptime=1)


def test_inform_adds_lan_traffic_when_the_uplink_is_known() -> None:
    item = {"rxP": 5, "txP": 4, "rx": 900, "tx": 300, "rxDP": 0, "txDP": 0, "rxEP": 0, "txEP": 0, "uti": 0}
    traffic = [item, None]

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        lan_traffic=lambda: traffic.pop(0),
    )

    assert assembler.build(need_reply=False, uptime=1)["lanTraffic"] == item
    assert "lanTraffic" not in assembler.build(need_reply=False, uptime=1)


def test_inform_adds_lan_multicast_counts_when_there_are_some() -> None:
    item = {"ARP": 3, "other_bcast": 9}
    counts = [item, None]

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        lan_multicast=lambda: counts.pop(0),
    )

    assert assembler.build(need_reply=False, uptime=1)["lanMCastStat"] == item
    assert "lanMCastStat" not in assembler.build(need_reply=False, uptime=1)


def test_noise_floor_moves_from_the_wireless_payload_into_device_info():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=1000.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {"nf": [-92, -95, 0, 0], "wSettings_2G": {"ch": "6"}},
    )

    body = assembler.build(need_reply=False, uptime=5)

    assert body["deviceInfo"]["nf"] == [-92, -95, 0, 0]
    assert "nf" not in body
    assert body["wSettings_2G"] == {"ch": "6"}


def test_temperature_and_wifi_rates_move_into_device_info():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap", "cpuDetail": {"cpuNum": 2, "cpuUtiArray": [3, 1]}},
        lan=LanObservation(rate=1000.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {"temp": [55, 69, 58], "txRate": 700, "rxRate": 3300},
    )

    body = assembler.build(need_reply=False, uptime=5)

    assert body["deviceInfo"]["temp"] == [55, 69, 58]
    assert body["deviceInfo"]["txRate"] == 700
    assert body["deviceInfo"]["rxRate"] == 3300
    assert body["deviceInfo"]["cpuDetail"] == {"cpuNum": 2, "cpuUtiArray": [3, 1]}
    assert not {"temp", "txRate", "rxRate"} & body.keys()


def _client_assembler(clients):
    return InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: clients,
        client_projection=lambda found: [{"mac": "02-00-00-00-00-01"} for _ in found],
        wireless_projection=lambda: {},
    )


def test_no_client_sends_empty_lists_like_an_eap():
    body = _client_assembler(()).build(need_reply=True, uptime=1)
    assert body["clients"] == []
    assert body["portalAuthClients"] == []


def test_client_without_rssi_leaves_the_lists_out():
    client = WirelessClientState(mac="02:00:00:00:00:01", rssi=None)
    body = _client_assembler((client,)).build(need_reply=True, uptime=1)
    assert "clients" not in body
    assert "portalAuthClients" not in body


def test_clients_left_out_when_not_due():
    body = _client_assembler(()).build(need_reply=True, uptime=1, take=lambda key: key != "clients")
    assert "clients" not in body


def test_a_failed_client_read_leaves_the_lists_out():
    from open_omada_device_agent.contexts.clients.domain import ClientReadIncomplete

    def fail():
        raise ClientReadIncomplete("ubus failed")

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=fail,
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
    )
    body = assembler.build(need_reply=False, uptime=0)
    assert "clients" not in body and "portalAuthClients" not in body


def test_no_client_at_all_sends_empty_lists():
    body = _assembler().build(need_reply=False, uptime=0)
    assert body["clients"] == [] and body["portalAuthClients"] == []


def test_small_inform_after_a_set_has_only_device_info():
    from open_omada_device_agent.inform_interval import send_nothing_due

    calls = []
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: calls.append("clients") or (),
        client_projection=lambda found: [],
        wireless_projection=lambda: calls.append("wireless") or {"wSettings_2G": {}},
        lan_traffic=lambda: calls.append("lanTraffic") or {"rx": 1},
    )

    body = assembler.build(need_reply=True, uptime=1, take=send_nothing_due)

    assert sorted(body) == ["deviceInfo", "needReply"]
    assert calls == []


def test_inform_adds_roam_records_when_there_are_some() -> None:
    record = {"mac": "02-AA-BB-CC-DD-01", "succCnt": 0, "failCnt": 1, "items": []}
    roams = [[record], None]

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        roam_records=lambda: roams.pop(0),
    )

    assert assembler.build(need_reply=False, uptime=1)["roamRec"] == [record]
    assert "roamRec" not in assembler.build(need_reply=False, uptime=1)


def test_roam_records_wait_for_their_slot() -> None:
    record = {"mac": "02-AA-BB-CC-DD-01", "succCnt": 1, "failCnt": 0, "items": []}
    calls = []

    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=100.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        roam_records=lambda: calls.append(1) or [record],
    )

    body = assembler.build(need_reply=False, uptime=1, take=lambda key: key != "roamRec")
    assert "roamRec" not in body
    assert calls == []  # not read, so the records keep waiting
    assert assembler.build(need_reply=False, uptime=1)["roamRec"] == [record]
