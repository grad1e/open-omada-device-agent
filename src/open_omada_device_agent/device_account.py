"""The site Device Account the controller hands to the AP.

The controller sends ``userAccount`` in SYSTEM_NEGOTIATION (and in a SET when
the site's Device Account changes). ``newUsername`` is the user name and
``newPassword`` the upper-case MD5 of the password (Observed: lab, Controller
6.3.0.112, 32 upper-case hex digits). The legacy verification hashes the
password with MD5 first, so the hash is all the agent needs: it never sees or
stores the plain password.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("open_omada.device_account")

FACTORY_USERNAME = "admin"
FACTORY_PASSWORD = "admin"

_MD5_HEX = re.compile(r"^[0-9A-Fa-f]{32}$")


@dataclass(frozen=True)
class DeviceAccount:
    username: str
    password_md5: str = field(repr=False)


def parse_user_account(raw: Any) -> DeviceAccount | None:
    """Return the new account from a ``userAccount`` object, or None."""
    if not isinstance(raw, dict):
        return None
    username = raw.get("newUsername")
    password_md5 = raw.get("newPassword")
    if not isinstance(username, str) or not username:
        return None
    if not isinstance(password_md5, str) or not _MD5_HEX.fullmatch(password_md5):
        return None
    return DeviceAccount(username=username, password_md5=password_md5.upper())


def load_account(path: Path | None) -> DeviceAccount | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("Ignoring unreadable Device Account file %s: %s", path, exc)
        return None
    account = parse_user_account({"newUsername": data.get("username"), "newPassword": data.get("passwordMd5")}) if isinstance(data, dict) else None
    if account is None:
        log.warning("Ignoring Device Account file %s: no valid account in it", path)
    return account


def save_account(path: Path | None, account: DeviceAccount) -> bool:
    """Write the account, readable by its owner only. Return True on success."""
    if path is None:
        return False
    if load_account(path) == account:
        return True
    tmp = path.with_name(path.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"username": account.username, "passwordMd5": account.password_md5}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("Could not save the Device Account to %s: %s", path, exc)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    log.info("Saved the site Device Account from the controller (username=%r)", account.username)
    return True


def remember_user_account(body: Any, path: Path | None) -> bool:
    """Save ``userAccount`` from a controller message body, if it has one."""
    if not isinstance(body, dict) or "userAccount" not in body:
        return False
    account = parse_user_account(body.get("userAccount"))
    if account is None:
        log.warning("userAccount from the controller has no usable newUsername/newPassword; not saved")
        return False
    return save_account(path, account)
