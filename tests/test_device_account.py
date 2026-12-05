"""The site Device Account saved from the controller's ``userAccount``."""
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.crypto import (
    calculate_md5_hash_auth,
    calculate_md5_mode_auth,
    upper_md5,
)
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adoption import _device_credentials
from open_omada_device_agent.device_account import (
    DeviceAccount,
    load_account,
    parse_user_account,
    remember_user_account,
    save_account,
)

# Made-up test values, not a real account.
SITE_PASSWORD_MD5 = upper_md5("site-test-pass")
USER_ACCOUNT = {
    "curUsername": "admin",
    "curPassword": upper_md5("admin"),
    "newUsername": "siteop",
    "newPassword": SITE_PASSWORD_MD5,
}


def test_parse_takes_the_new_account():
    account = parse_user_account(USER_ACCOUNT)

    assert account == DeviceAccount("siteop", SITE_PASSWORD_MD5)


def test_parse_upper_cases_the_hash():
    account = parse_user_account({"newUsername": "siteop", "newPassword": SITE_PASSWORD_MD5.lower()})

    assert account.password_md5 == SITE_PASSWORD_MD5


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "text",
        {"newUsername": "siteop"},
        {"newPassword": SITE_PASSWORD_MD5},
        {"newUsername": "", "newPassword": SITE_PASSWORD_MD5},
        {"newUsername": "siteop", "newPassword": "plain-text-password"},
        {"newUsername": "siteop", "newPassword": SITE_PASSWORD_MD5[:31]},
    ],
)
def test_parse_refuses_anything_but_a_name_and_an_md5(raw):
    assert parse_user_account(raw) is None


def test_account_repr_hides_the_hash():
    assert SITE_PASSWORD_MD5 not in repr(DeviceAccount("siteop", SITE_PASSWORD_MD5))


def test_save_and_load_round_trip_owner_only(tmp_path):
    path = tmp_path / "account.json"

    assert save_account(path, DeviceAccount("siteop", SITE_PASSWORD_MD5))

    assert load_account(path) == DeviceAccount("siteop", SITE_PASSWORD_MD5)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "account.json.tmp").exists()


def test_missing_or_broken_file_loads_nothing(tmp_path):
    assert load_account(tmp_path / "none.json") is None
    assert load_account(None) is None
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert load_account(broken) is None
    wrong = tmp_path / "wrong.json"
    wrong.write_text('{"username": "siteop", "passwordMd5": "short"}')
    assert load_account(wrong) is None


def test_remember_saves_only_a_usable_account(tmp_path):
    path = tmp_path / "account.json"

    assert not remember_user_account({"timeSetting": {}}, path)
    assert not remember_user_account({"userAccount": {"newUsername": "siteop"}}, path)
    assert not path.exists()

    assert remember_user_account({"userAccount": USER_ACCOUNT}, path)
    assert load_account(path).username == "siteop"


def test_hash_auth_matches_the_plain_password_auth():
    key = "0" * 36

    assert calculate_md5_hash_auth("siteop", upper_md5("site-test-pass"), key) == calculate_md5_mode_auth(
        "siteop", "site-test-pass", key
    )


def test_user_account_in_a_set_is_accepted():
    update = parse_config_body({"configVersionInc": 1, "userAccount": USER_ACCOUNT})

    assert update is not None


# --- which account the agent verifies with --------------------------------

def _services(tmp_path: Path, *, managed: bool, username="", password="", saved: DeviceAccount | None = None):
    account_file = tmp_path / "account.json"
    if saved is not None:
        save_account(account_file, saved)
    return SimpleNamespace(
        state_repository=SimpleNamespace(load=lambda: object() if managed else None),
        settings=SimpleNamespace(
            device_username=username,
            device_password=password,
            device_account_file=account_file,
        ),
    )


def test_factory_ap_uses_admin_admin_even_with_a_site_password_set(tmp_path):
    services = _services(
        tmp_path, managed=False, username="siteop", password="site-test-pass",
        saved=DeviceAccount("siteop", SITE_PASSWORD_MD5),
    )

    assert _device_credentials(services, {}) == ("admin", upper_md5("admin"))


def test_adopted_ap_uses_the_saved_account_over_the_settings(tmp_path):
    services = _services(
        tmp_path, managed=True, username="admin", password="admin",
        saved=DeviceAccount("siteop", SITE_PASSWORD_MD5),
    )

    assert _device_credentials(services, {}) == ("siteop", SITE_PASSWORD_MD5)


def test_adopted_ap_without_a_saved_account_uses_the_settings(tmp_path):
    services = _services(tmp_path, managed=True, password="site-test-pass")

    assert _device_credentials(services, {"username": "siteop"}) == ("siteop", upper_md5("site-test-pass"))


def test_adopted_ap_with_nothing_to_verify_with_says_what_to_do(tmp_path):
    services = _services(tmp_path, managed=True)

    with pytest.raises(RuntimeError, match="adopt it again"):
        _device_credentials(services, {"username": "siteop"})
