"""Controller addresses from DHCP option 138."""
from open_omada_device_agent import discovery
from open_omada_device_agent.dhcp_controller import option_138_controllers, parse_option_138

from test_broadcast_discovery import _run, _services


def test_option_138_is_a_list_of_ipv4_addresses():
    assert parse_option_138("c0000201") == ("192.0.2.1",)
    assert parse_option_138("C0000201 C6336401\n") == ("192.0.2.1", "198.51.100.1")
    assert parse_option_138("c0000201c0000201") == ("192.0.2.1",)


def test_bad_option_138_values_give_nothing():
    for value in ("", "c00002", "zz000201", "00000000", "ffffffff", "e0000001", "7f000001"):
        assert parse_option_138(value) == (), value


def test_missing_or_bad_file_gives_nothing(tmp_path):
    assert option_138_controllers(tmp_path / "missing") == ()
    bad = tmp_path / "bad"
    bad.write_text("not hex")
    assert option_138_controllers(bad) == ()
    good = tmp_path / "good"
    good.write_text("c6336401\n")
    assert option_138_controllers(good) == ("198.51.100.1",)


def test_discovery_goes_to_option_138_controllers_and_the_broadcast(monkeypatch):
    monkeypatch.setattr(discovery, "option_138_controllers", lambda: ("198.51.100.1",))

    sock = _run(monkeypatch, _services(), [])

    assert sock.sent_to == [("198.51.100.1", 29810), ("255.255.255.255", 29810)]


def test_a_lease_that_arrives_later_is_used(monkeypatch):
    answers = iter([(), ("198.51.100.1",)])
    monkeypatch.setattr(discovery, "option_138_controllers", lambda: next(answers, ("198.51.100.1",)))

    sock = _run(monkeypatch, _services(), [])

    # The first read (at start) found nothing; the read before the first send found the lease.
    assert sock.sent_to == [("198.51.100.1", 29810), ("255.255.255.255", 29810)]


def _hook(tmp_path, action, opt138=None):
    import os
    import shutil
    import subprocess
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "openwrt" / "udhcpc-option-138.sh"
    env = {"PATH": os.environ.get("PATH", ""), "OMADA_OPTION_138_DIR": str(tmp_path)}
    if opt138 is not None:
        env["opt138"] = opt138
    subprocess.run([shutil.which("sh") or "/bin/sh", str(script), action], env=env, check=True, timeout=10)
    path = tmp_path / "dhcp-option-138"
    return path.read_text() if path.exists() else None


def test_udhcpc_hook_writes_and_clears_the_value(tmp_path):
    assert _hook(tmp_path, "bound", "c0000201") == "c0000201\n"
    assert option_138_controllers(tmp_path / "dhcp-option-138") == ("192.0.2.1",)
    assert _hook(tmp_path, "renew") is None  # the new lease has no option 138
    assert _hook(tmp_path, "renew", "c6336401") == "c6336401\n"
    assert _hook(tmp_path, "deconfig") is None


def test_a_bad_value_is_logged_once(tmp_path, caplog):
    bad = tmp_path / "bad"
    bad.write_text("not hex")
    for _ in range(3):
        option_138_controllers(bad)
    assert sum("option 138" in r.message for r in caplog.records) == 1
