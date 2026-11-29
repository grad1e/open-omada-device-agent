from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
    clients_from_dhcp_leases,
    merge_associated_wireless_client_states,
    merge_wireless_client_states,
    parse_dnsmasq_leases,
)
from open_omada_device_agent.contexts.clients.domain import WirelessClientState
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def test_parse_dnsmasq_leases_and_merge_latest_by_mac():
    leases = parse_dnsmasq_leases(
        "\n".join(
            [
                "1000 aa:bb:cc:dd:ee:ff 192.0.2.10 phone 01:aabb",
                "1200 aa-bb-cc-dd-ee-ff 192.0.2.11 phone-new *",
                "900 02:00:00:00:00:02 192.0.2.12 * *",
            ]
        )
    )

    clients = clients_from_dhcp_leases(leases)

    assert len(clients) == 2
    assert clients[0].mac == "02:00:00:00:00:02"
    assert clients[0].hostname is None
    assert clients[1].mac == "aa:bb:cc:dd:ee:ff"
    assert clients[1].ipv4 == "192.0.2.11"
    assert clients[1].hostname == "phone-new"


def test_client_stats_payload_uses_controller_field_names():
    clients = (
        WirelessClientState(
            mac="aa:bb:cc:dd:ee:ff",
            ipv4="192.0.2.10",
            hostname="phone",
            ssid="guest",
            radio=RadioBand.TWO_G,
            rssi=-62,
            rx_bytes=123,
            tx_bytes=45,
            rx_packets=4,
            tx_packets=8,
            rx_rate=6500,
            tx_rate=7200,
            association_time=12,
        ),
    )

    payload = client_stats_payload(clients)

    assert payload == [
        {
            "mac": "AA-BB-CC-DD-EE-FF",
            "ip": "192.0.2.10",
            "name": "phone",
            "ssid": "guest",
            "rid": 0,
            "rssi": -62,
            "down": 123,
            "up": 45,
            "rxP": 4,
            "txP": 8,
            "rxR": 6500,
            "txR": 7200,
            "aTime": 12,
        }
    ]


def test_merge_wireless_client_states_preserves_dhcp_identity_and_hostapd_metrics():
    dhcp_clients = clients_from_dhcp_leases(
        parse_dnsmasq_leases("1000 aa:bb:cc:dd:ee:ff 192.0.2.10 phone *")
    )
    hostapd_clients = (
        WirelessClientState(
            mac="aa:bb:cc:dd:ee:ff",
            ssid="guest",
            radio=RadioBand.TWO_G,
            rssi=-60,
            rx_bytes=100,
            tx_bytes=20,
        ),
    )

    merged = merge_wireless_client_states(dhcp_clients, hostapd_clients)

    assert merged == (
        WirelessClientState(
            mac="aa:bb:cc:dd:ee:ff",
            ipv4="192.0.2.10",
            hostname="phone",
            ssid="guest",
            radio=RadioBand.TWO_G,
            rssi=-60,
            rx_bytes=100,
            tx_bytes=20,
        ),
    )


def test_merge_associated_wireless_client_states_filters_stale_metadata_clients():
    associated_clients = (
        WirelessClientState(
            mac="aa:bb:cc:dd:ee:ff",
            ssid="guest",
            radio=RadioBand.TWO_G,
            rssi=-60,
        ),
    )
    metadata_clients = (
        WirelessClientState(mac="aa:bb:cc:dd:ee:ff", ipv4="192.0.2.10", hostname="phone"),
        WirelessClientState(mac="02:00:00:00:00:02", ipv4="192.0.2.20", hostname="stale"),
    )

    merged = merge_associated_wireless_client_states(associated_clients, metadata_clients)

    assert merged == (
        WirelessClientState(
            mac="aa:bb:cc:dd:ee:ff",
            ipv4="192.0.2.10",
            hostname="phone",
            ssid="guest",
            radio=RadioBand.TWO_G,
            rssi=-60,
        ),
    )


def test_lease_lines_that_are_not_ipv4_leases_are_skipped():
    from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
        parse_dnsmasq_leases,
    )

    leases = parse_dnsmasq_leases(
        "duid 00:01:00:01:02:aa:bb:cc:dd:01:02:aa\n"
        "1000 02:aa:bb:cc:dd:01 192.0.2.10 phone *\n"
        "1000 1234567 2001:db8::10 laptop 00:01:00:01:02:aa:bb:cc:dd:02\n"
        "soon 02:aa:bb:cc:dd:03 192.0.2.11 tablet *\n"
        "1000 not-a-mac 192.0.2.12 printer *\n"
        "1000 02:aa:bb:cc:dd:04 192.0.2\n"
    )

    assert [(lease.mac, lease.ipv4) for lease in leases] == [("02:aa:bb:cc:dd:01", "192.0.2.10")]


def test_unreadable_lease_file_gives_no_leases(tmp_path):
    from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
        load_dnsmasq_leases,
    )

    undecodable = tmp_path / "dhcp.leases"
    undecodable.write_bytes(b"1000 02:aa:bb:cc:dd:01 192.0.2.10 caf\xe9 *\n")

    assert load_dnsmasq_leases(tmp_path / "missing") == ()
    assert load_dnsmasq_leases(tmp_path) == ()  # a directory: OSError, not a crash
    assert len(load_dnsmasq_leases(undecodable)) == 1
