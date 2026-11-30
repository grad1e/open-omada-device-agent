"""Per-client rate limits: merge the controller's changes, save and restore them."""
import json

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.client_rates import (
    ClientRateLimits,
    build_client_rate_limit_nftables_rules,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult

A = "02:aa:bb:cc:dd:01"
B = "02:aa:bb:cc:dd:02"


def _config(action, *limits):
    return parse_config_body(
        {"clientRateConfig": {"action": action, "clientRateLimit": [
            {"mac": mac, "down": down, "up": up} for mac, down, up in limits]}}
    ).client_rate_config


class _Nft:
    def __init__(self, rc=0):
        self.rc = rc
        self.scripts = []

    def run(self, args, *, input_text=None):
        self.scripts.append(input_text or "")
        return CommandResult(self.rc, "", "nft: no such file" if self.rc else "")


def test_upload_uses_prerouting_and_download_postrouting_with_kbps():
    rules = build_client_rate_limit_nftables_rules({A: (2048, 1024)})
    upload, download = rules.split("chain download")

    assert "hook prerouting" in upload
    assert f"ether saddr {A} limit rate over 128000 bytes/second drop" in upload
    assert "hook postrouting" in download
    assert f"ether daddr {A} limit rate over 256000 bytes/second drop" in download
    # In a bridge table iifname is the port, and ibrname needs a kmod.
    assert "ifname" not in rules and "brname" not in rules and "hook forward" not in rules


def test_a_change_for_one_client_keeps_the_others(tmp_path):
    rates = ClientRateLimits(tmp_path / "rates.json", _Nft())

    rates.apply(_config(0, (A, 2048, 1024)))
    rates.apply(_config(0, (B, 4096, 2048)))

    assert rates.limits == {A: (2048, 1024), B: (4096, 2048)}


def test_zero_removes_a_client_and_one_direction_can_be_open(tmp_path):
    nft = _Nft()
    rates = ClientRateLimits(tmp_path / "rates.json", nft)
    rates.apply(_config(0, (A, 2048, 1024), (B, 4096, 0)))

    applied, changed, _ = rates.apply(_config(0, (A, 0, 0)))

    assert applied and changed
    assert rates.limits == {B: (4096, 0)}
    assert f"ether saddr {B}" not in nft.scripts[-1]
    assert f"ether daddr {B}" in nft.scripts[-1]


def test_full_list_replaces_everything(tmp_path):
    rates = ClientRateLimits(tmp_path / "rates.json", _Nft())
    rates.apply(_config(0, (A, 2048, 1024)))

    rates.apply(_config(1, (B, 4096, 2048)))

    assert rates.limits == {B: (4096, 2048)}


def test_limits_are_saved_and_restored(tmp_path):
    ClientRateLimits(tmp_path / "rates.json", _Nft()).apply(_config(0, (A.upper(), 2048, 1024)))
    assert json.loads((tmp_path / "rates.json").read_text()) == {A: [2048, 1024]}

    nft = _Nft()
    ClientRateLimits(tmp_path / "rates.json", nft).restore()

    assert len(nft.scripts) == 1 and f"ether saddr {A}" in nft.scripts[0]


def test_nothing_saved_means_nothing_loaded_at_start(tmp_path):
    nft = _Nft()

    ClientRateLimits(tmp_path / "rates.json", nft).restore()

    assert nft.scripts == []


def test_a_failed_load_keeps_the_old_list(tmp_path):
    rates = ClientRateLimits(tmp_path / "rates.json", _Nft())
    rates.apply(_config(0, (A, 2048, 1024)))
    rates._runner = _Nft(rc=1)

    applied, changed, error = rates.apply(_config(0, (B, 4096, 2048)))

    assert not applied and not changed and "no such file" in error
    assert rates.limits == {A: (2048, 1024)}
    assert json.loads((tmp_path / "rates.json").read_text()) == {A: [2048, 1024]}


def test_unreadable_state_file_is_ignored(tmp_path):
    (tmp_path / "rates.json").write_text("{not json")

    assert ClientRateLimits(tmp_path / "rates.json", _Nft()).limits == {}
