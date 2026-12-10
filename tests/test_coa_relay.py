from open_omada_device_agent.adapters.outbound.openwrt.coa_relay import CoaRelay, coa_targets

SERVER = "192.0.2.10"


def _packet(code=40, identifier=7):
    return bytes([code, identifier, 0, 20]) + bytes(16)


def _answer(code, identifier=7):
    return bytes([code, identifier, 0, 20]) + bytes(16)


def _relay(answers, targets=None):
    asked = []

    def ask(packet, port, timeout):
        asked.append(port)
        return answers.get(port)

    relay = CoaRelay(lambda: targets if targets is not None else {SERVER: (3800, 3801)}, ask=ask)
    return relay, asked


def test_first_ack_is_returned():
    relay, asked = _relay({3800: _answer(42), 3801: _answer(41)})

    assert relay.handle(_packet(), SERVER) == _answer(41)
    assert asked == [3800, 3801]


def test_ack_stops_the_search():
    relay, asked = _relay({3800: _answer(41), 3801: _answer(41)})

    assert relay.handle(_packet(), SERVER) == _answer(41)
    assert asked == [3800]


def test_nak_is_returned_when_no_section_has_the_client():
    relay, _ = _relay({3800: _answer(42), 3801: None})

    assert relay.handle(_packet(), SERVER) == _answer(42)


def test_coa_request_ack_is_returned():
    relay, _ = _relay({3800: _answer(44, 9)})

    assert relay.handle(_packet(43, 9), SERVER) == _answer(44, 9)


def test_requests_from_other_hosts_are_dropped():
    relay, asked = _relay({3800: _answer(41)})

    assert relay.handle(_packet(), "198.51.100.9") is None
    assert asked == []


def test_other_packets_are_dropped():
    relay, asked = _relay({3800: _answer(41)})

    assert relay.handle(_packet(code=1), SERVER) is None
    assert relay.handle(b"\x28\x07", SERVER) is None
    assert asked == []


def test_an_answer_for_another_request_is_ignored():
    relay, _ = _relay({3800: _answer(41, identifier=8)})

    assert relay.handle(_packet(), SERVER) is None


def test_targets_come_from_the_agent_sections():
    sections = {
        "openomada_2g_2": {
            "openomada_managed": "1",
            "dae_client": "127.0.0.1",
            "dae_port": "3800",
            "openomada_coa_client": SERVER,
        },
        "openomada_5g_2": {
            "openomada_managed": "1",
            "dae_client": "127.0.0.1",
            "dae_port": "3801",
            "openomada_coa_client": SERVER,
        },
        "openomada_5g_3": {
            "openomada_managed": "1",
            "disabled": "1",
            "dae_client": "127.0.0.1",
            "dae_port": "3802",
            "openomada_coa_client": SERVER,
        },
        "user_iface": {"dae_client": SERVER, "dae_port": "3799"},
    }

    assert coa_targets(sections) == {SERVER: (3800, 3801)}
