import json

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import TIMED_OUT, CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.opennds import OpenNdsPortalResult
from open_omada_device_agent.adapters.outbound.openwrt.portal_query import (
    NDSCTL_BUSY,
    RESTART_AFTER_SECONDS,
    RESTART_INTERVAL_SECONDS,
    STUCK_SECONDS,
    PortalJoinWatch,
    omada_mac,
    waiting_clients,
)

IW_DEV = """phy#1
\tInterface phy1-ap1
\t\tifindex 17
\t\ttype AP
\t\tssid guest-portal
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
\tInterface phy1-ap0
\t\ttype AP
\t\tssid home
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
phy#0
\tInterface phy0-ap0
\t\ttype AP
\t\tssid guest-portal
\t\tchannel 1 (2412 MHz), width: 20 MHz, center1: 2412 MHz
"""


def _nds(*clients):
    return json.dumps(
        {"clients": {mac: {"mac": mac, "state": state} for mac, state in clients}}
    )


class FakeRunner:
    def __init__(self):
        self.nds = _nds()
        self.stations = {
            "phy1-ap1": "Station 02:aa:bb:cc:dd:01 (on phy1-ap1)\n",
            "phy1-ap0": "Station 02:aa:bb:cc:dd:09 (on phy1-ap0)\n",
            "phy0-ap0": "Station 02:aa:bb:cc:dd:02 (on phy0-ap0)\n",
        }
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if tuple(args) == ("ndsctl", "json"):
            return CommandResult(returncode=0, stdout=self.nds)
        if tuple(args) == ("iw", "dev"):
            return CommandResult(returncode=0, stdout=IW_DEV)
        if args[:2] == ["iw", "dev"] and args[3:] == ["station", "dump"]:
            return CommandResult(returncode=0, stdout=self.stations.get(args[2], ""))
        return CommandResult(returncode=1)


def test_mac_and_waiting_clients():
    assert omada_mac("02:aa:bb:cc:dd:01") == "02-AA-BB-CC-DD-01"
    assert waiting_clients(
        _nds(("02:AA:BB:CC:DD:01", "Preauthenticated"), ("02:aa:bb:cc:dd:02", "Authenticated"))
    ) == {"02:aa:bb:cc:dd:01"}
    assert waiting_clients("not json") == set()


def test_asks_once_per_guest_at_the_portal_with_its_ssid_and_radio():
    now = [0.0]
    runner = FakeRunner()
    watch = PortalJoinWatch(runner, clock=lambda: now[0], interval=2.0)

    assert watch() == []

    runner.nds = _nds(
        ("02:aa:bb:cc:dd:01", "Preauthenticated"),
        ("02:aa:bb:cc:dd:02", "Preauthenticated"),
        ("02:aa:bb:cc:dd:03", "Authenticated"),
    )
    now[0] = 1.0
    assert watch() == []  # not yet time to look again

    now[0] = 2.0
    # In ``iw dev`` order; the client on the home SSID is not asked about.
    assert watch() == [
        {"mac": "02-AA-BB-CC-DD-01", "ssid": "guest-portal", "rid": 1},
        {"mac": "02-AA-BB-CC-DD-02", "ssid": "guest-portal", "rid": 0},
    ]

    now[0] = 4.0
    assert watch() == []  # already asked while it waits

    # Logged in, then back at the portal later: ask again.
    runner.nds = _nds(("02:aa:bb:cc:dd:01", "Authenticated"))
    now[0] = 6.0
    assert watch() == []
    runner.nds = _nds(("02:aa:bb:cc:dd:01", "Preauthenticated"))
    now[0] = 8.0
    assert watch() == [{"mac": "02-AA-BB-CC-DD-01", "ssid": "guest-portal", "rid": 1}]


def test_asks_again_when_a_new_session_starts():
    now = [0.0]
    runner = FakeRunner()
    runner.nds = _nds(("02:aa:bb:cc:dd:01", "Preauthenticated"))
    watch = PortalJoinWatch(runner, clock=lambda: now[0], interval=2.0)
    assert len(watch()) == 1
    now[0] = 2.0
    assert watch() == []
    watch.session_started()  # the answer may have been lost with the old one
    now[0] = 4.0
    assert len(watch()) == 1


def test_no_query_when_opennds_is_not_running():
    runner = FakeRunner()
    runner.run = lambda args, input_text=None: CommandResult(returncode=1)
    assert PortalJoinWatch(runner, clock=lambda: 0.0)() == []


def test_waits_longer_after_opennds_did_not_answer():
    now = [0.0]
    runner = FakeRunner()
    runner.nds = _nds(("02:aa:bb:cc:dd:01", "Preauthenticated"))
    answer = runner.run
    runner.run = lambda args, input_text=None: CommandResult(returncode=TIMED_OUT)
    watch = PortalJoinWatch(runner, clock=lambda: now[0], interval=2.0)

    assert watch() == []
    runner.run = answer
    now[0] = STUCK_SECONDS - 1
    assert watch() == []
    assert runner.calls == []

    now[0] = STUCK_SECONDS
    assert [query["mac"] for query in watch()] == ["02-AA-BB-CC-DD-01"]


class Portal:
    """A watch whose ndsctl gives ``code``, on a clock the test moves."""

    def __init__(self, code):
        self.code = code
        self.now = 1000.0
        self.restarts = []
        runner = FakeRunner()
        runner.run = lambda args, input_text=None: CommandResult(returncode=self.code)
        self.watch = PortalJoinWatch(runner, clock=lambda: self.now, restart=self.restart)

    def restart(self):
        self.restarts.append(self.now)
        return OpenNdsPortalResult(applied=True, changed=True)

    def run_for(self, seconds):
        end = self.now + seconds
        while self.now < end:
            self.watch()
            self.now += 1


def test_restarts_opennds_once_it_is_stuck_for_long_enough():
    for code in (TIMED_OUT, NDSCTL_BUSY):
        portal = Portal(code)
        portal.run_for(RESTART_AFTER_SECONDS)
        assert portal.restarts == []
        portal.run_for(5)
        assert portal.restarts == [1000.0 + RESTART_AFTER_SECONDS]

        # Still stuck: not again before the interval is over.
        portal.run_for(RESTART_INTERVAL_SECONDS - 10)
        assert len(portal.restarts) == 1
        portal.run_for(STUCK_SECONDS + 10)
        assert len(portal.restarts) == 2


def test_an_answer_in_between_starts_the_count_again():
    portal = Portal(NDSCTL_BUSY)
    for _ in range(5):
        portal.code = NDSCTL_BUSY
        portal.run_for(RESTART_AFTER_SECONDS - 10)
        portal.code = 0
        portal.run_for(4)
    assert portal.restarts == []


def test_does_not_restart_opennds_that_is_not_running():
    portal = Portal(3)
    portal.run_for(RESTART_AFTER_SECONDS * 3)
    assert portal.restarts == []
