"""Radio-wide txRP/rxDP running totals from ``iw station dump``."""
from open_omada_device_agent.adapters.outbound.openwrt.station_counters import (
    RadioCounterTotals,
    merge_station_dumps,
    parse_station_counters,
)

A, B = "02:aa:bb:cc:dd:01", "02:aa:bb:cc:dd:02"


def _dump(mac, retries, drops):
    return (
        f"Station {mac} (on phy1-ap0)\n\tinactive time:\t10 ms\n\trx packets:\t50\n"
        f"\ttx retries:\t{retries}\n\ttx failed:\t{retries}\n\trx drop misc:\t{drops}\n"
    )


def test_parse():
    assert parse_station_counters(_dump(A, 7, 2) + _dump(B, 1, 0)) == {
        A: {"txRP": 7, "rxDP": 2},
        B: {"txRP": 1, "rxDP": 0},
    }


def test_two_interfaces_are_merged():
    assert set(merge_station_dumps([_dump(A, 1, 0), _dump(B, 2, 0)])) == {A, B}


def test_totals_keep_what_a_client_counted_after_it_leaves():
    totals = RadioCounterTotals()
    assert totals.update("radio1", {A: {"txRP": 5, "rxDP": 1}, B: {"txRP": 2, "rxDP": 0}}) == {"txRP": 7, "rxDP": 1}
    # B left; A sent more.
    assert totals.update("radio1", {A: {"txRP": 8, "rxDP": 1}}) == {"txRP": 10, "rxDP": 1}
    # A joined again: its counters start over.
    assert totals.update("radio1", {A: {"txRP": 1, "rxDP": 0}}) == {"txRP": 11, "rxDP": 1}
    assert totals.update("radio0", {}) == {"txRP": 0, "rxDP": 0}


def test_last_totals_for_a_failed_read():
    totals = RadioCounterTotals()
    assert totals.last("radio1") == {}
    totals.update("radio1", {A: {"txRP": 5, "rxDP": 1}})
    assert totals.last("radio1") == {"txRP": 5, "rxDP": 1}
