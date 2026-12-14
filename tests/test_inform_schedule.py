"""Per-key INFORM timing from the controller's informInterval map."""
from open_omada_device_agent.inform_interval import InformSchedule
from open_omada_device_agent.projections.inform import InformAssembler, LanObservation

# Shape seen from controller 6.3.0.112 (trimmed).
MAP = {
    "base": 3,
    "deviceInfo": 3,
    "clients": 3,
    "radioAccess": 3,
    "lanMCastStat": 3,
    "chanRec": 6,
    "wSettings_2G": 15,
    "wSettings_5G": 15,
    "ssidStats_2G": 15,
    "radioTraffic_2G": 15,
    "lanTraffic": 15,
    "connRec": 15,
    "bSteerRec": 30,
}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _schedule(body=None):
    clock = Clock()
    return InformSchedule({"informInterval": MAP} if body is None else body, clock=clock), clock


def _sent_at(schedule, clock, key, times):
    sent = []
    for t in times:
        clock.now = 1000.0 + t
        if schedule.take(key):
            sent.append(t)
    return sent


EVERY_30_S = [0, 30, 60, 90, 120, 150, 180, 210, 240, 270, 300]


def test_base_keys_go_in_every_inform():
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "clients", EVERY_30_S) == EVERY_30_S


def test_heavy_keys_go_about_every_150_s():
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "lanTraffic", EVERY_30_S) == [0, 150, 300]


def test_a_family_uses_its_band_keys():
    schedule, clock = _schedule()
    assert schedule.period("wSettings") == 150.0
    assert _sent_at(schedule, clock, "wSettings", EVERY_30_S) == [0, 150, 300]


def test_chanrec_goes_about_every_60_s():
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "chanRec", EVERY_30_S) == [0, 60, 120, 180, 240, 300]


def test_a_late_inform_still_counts_as_on_time():
    schedule, clock = _schedule()
    # INFORMs drift a little; 149.5 s is close enough to 150 s.
    assert _sent_at(schedule, clock, "connRec", [0, 30.2, 60.4, 89.9, 119.7, 149.5]) == [0, 149.5]


def test_lldp_goes_once_per_session():
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "lldp", EVERY_30_S) == [0]


def test_lan_info_goes_in_the_first_three_informs():
    # The controller can drop the value it gets while the session is being set up.
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "lanInfo", EVERY_30_S) == [0, 30, 60]


def test_lan_info_goes_again_every_10_minutes():
    # The controller can lose lanInfo after a session rebuild and then logs
    # "Missing lan info for wired ap"; a resend fills it again.
    schedule, clock = _schedule()
    times = list(range(0, 1830, 30))
    assert _sent_at(schedule, clock, "lanInfo", times) == [0, 30, 60, 660, 1260]


def test_a_key_the_map_does_not_name_goes_every_time():
    schedule, clock = _schedule()
    assert _sent_at(schedule, clock, "rogueApList", EVERY_30_S) == EVERY_30_S


def test_without_a_map_everything_goes_every_time():
    for body in (None, {}, {"informInterval": None}, {"informInterval": {"base": "3"}}):
        schedule = InformSchedule(body)
        assert not schedule.active
        assert all(schedule.take(key) for key in ("lanInfo", "lldp", "lanTraffic", "wSettings"))


def test_bad_values_in_the_map_are_ignored():
    schedule, _ = _schedule({"informInterval": {"base": 3, "lanTraffic": 0, "connRec": "15", "chanRec": True}})
    assert schedule.active
    assert schedule.period("lanTraffic") is None
    assert schedule.period("connRec") is None
    assert schedule.period("chanRec") is None


class Counting:
    def __init__(self, value):
        self.calls = 0
        self.value = value

    def __call__(self):
        self.calls += 1
        return self.value


def _assembler(wireless, traffic, records):
    return InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=1000.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=wireless,
        lan_traffic=traffic,
        connection_records=records,
        lldp=lambda: {"neighbors": []},
    )


def test_collectors_whose_keys_are_not_due_are_not_called():
    wireless = Counting({"wSettings_2G": {"badfcs": 4}, "nf": -95, "temp": 50})
    traffic = Counting({"rxBytes": 1})
    records = Counting({"record": []})
    assembler = _assembler(wireless, traffic, records)
    schedule, clock = _schedule()

    first = assembler.build(need_reply=True, uptime=1, take=schedule.take)
    clock.now += 30
    second = assembler.build(need_reply=False, uptime=31, take=schedule.take)

    assert {"lanInfo", "lldp", "lanTraffic", "connRec", "wSettings_2G"} <= first.keys()
    assert not {"lldp", "lanTraffic", "connRec", "wSettings_2G"} & second.keys()
    # Counts kept since the last read are not used up by INFORMs that leave them out.
    assert (wireless.calls, traffic.calls, records.calls) == (1, 1, 1)
    # deviceInfo goes in every INFORM, with the last wireless values.
    assert second["deviceInfo"]["nf"] == -95
    assert second["deviceInfo"]["temp"] == 50

    clock.now += 120
    third = assembler.build(need_reply=False, uptime=151, take=schedule.take)
    assert {"lanTraffic", "connRec", "wSettings_2G"} <= third.keys()
    assert "lldp" not in third
    assert (wireless.calls, traffic.calls, records.calls) == (2, 2, 2)


def test_build_without_a_schedule_sends_everything():
    wireless = Counting({"wSettings_2G": {}})
    assembler = _assembler(wireless, Counting({"rxBytes": 1}), Counting({"record": []}))
    for _ in range(2):
        body = assembler.build(need_reply=False, uptime=1)
        assert {"lanInfo", "lldp", "lanTraffic", "connRec", "wSettings_2G"} <= body.keys()
    assert wireless.calls == 2


def test_lldp_is_sent_again_when_it_changes_or_arrives_late():
    answers = iter([None, {"lldps": []}, {"lldps": []}, {"lldps": [{"port": "LAN"}]}, {"lldps": [{"port": "LAN"}]}])
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=1000.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        lldp=lambda: next(answers),
    )
    schedule, clock = _schedule()
    sent = []
    for _ in range(5):
        sent.append(assembler.build(need_reply=False, uptime=1, take=schedule.take).get("lldp"))
        clock.now += 30
    # lldpd not answering yet, first answer, same again, a new neighbour, same again.
    assert sent == [None, {"lldps": []}, None, {"lldps": [{"port": "LAN"}]}, None]


def test_lldp_goes_in_the_first_inform_of_a_new_session():
    assembler = InformAssembler(
        device_info=lambda: {"name": "ap"},
        lan=LanObservation(rate=1000.0, duplex=1, port="LAN"),
        clients=lambda: (),
        client_projection=lambda clients: [],
        wireless_projection=lambda: {},
        lldp=lambda: {"lldps": []},
    )
    for _ in range(2):  # two sessions, each with a new schedule
        schedule, clock = _schedule()
        assert "lldp" in assembler.build(need_reply=True, uptime=1, take=schedule.take)
        clock.now += 30
        assert "lldp" not in assembler.build(need_reply=False, uptime=31, take=schedule.take)
