"""The site Device Account the controller hands to the AP.

The controller sends ``userAccount`` in SYSTEM_NEGOTIATION (and in a SET when
the site's Device Account changes). ``newUsername`` is the user name and
``newPassword`` the upper-case MD5 of the password (Observed: lab, Controller
6.3.0.112, 32 upper-case hex digits, no ``newCipher`` or ``newSalt``). The
legacy verification hashes the password with MD5 first, so the hash is all the
agent needs: it never sees or stores the plain password.

The account is saved with the controller ID it came from and is used only
with that controller.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

log = logging.getLogger("open_omada.device_account")

FACTORY_USERNAME = "admin"
FACTORY_PASSWORD = "admin"

_MD5_HEX = re.compile(r"^[0-9A-Fa-f]{32}$")
# ``cipherType`` 5: the password is a plain MD5, the only form the agent uses.
_MD5_CIPHER = 5


@dataclass(frozen=True)
class DeviceAccount:
    username: str
    password_md5: str = field(repr=False)
    controller_id: str = ""


def account_problem(raw: Any) -> str | None:
    """Say why a ``userAccount`` object can't be used, or None if it can.

    Never puts a value in the text, only field names.
    """
    if not isinstance(raw, dict):
        return "userAccount is not an object"
    username = raw.get("newUsername")
    if not isinstance(username, str) or not username:
        return "no newUsername"
    password_md5 = raw.get("newPassword")
    if not isinstance(password_md5, str) or not _MD5_HEX.fullmatch(password_md5):
        return "newPassword is not a 32-digit hex MD5"
    cipher = raw.get("newCipher")
    if cipher is not None and cipher != _MD5_CIPHER:
        return "newCipher is not 5 (plain MD5)"
    if raw.get("newSalt"):
        return "newSalt is set (a salted hash)"
    return None


def parse_user_account(raw: Any, controller_id: str = "") -> DeviceAccount | None:
    """Return the new account from a ``userAccount`` object, or None."""
    if account_problem(raw) is not None:
        return None
    return DeviceAccount(
        username=raw["newUsername"], password_md5=raw["newPassword"].upper(), controller_id=controller_id
    )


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
    account = None
    if isinstance(data, dict):
        account = parse_user_account(
            {"newUsername": data.get("username"), "newPassword": data.get("passwordMd5")},
            controller_id=str(data.get("controllerId") or ""),
        )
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
            json.dump(
                {
                    "username": account.username,
                    "passwordMd5": account.password_md5,
                    "controllerId": account.controller_id,
                },
                handle,
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        _sync_dir(path.parent)
    except OSError as exc:
        log.warning("Could not save the Device Account to %s: %s", path, exc)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    log.info("Saved the site Device Account from the controller (username=%r)", account.username)
    return True


def remember_user_account(body: Any, path: Path | None, controller_id: str) -> bool:
    """Save ``userAccount`` from a controller message body, if it has one."""
    if not isinstance(body, dict) or "userAccount" not in body:
        return False
    raw = body.get("userAccount")
    problem = account_problem(raw)
    if problem is not None:
        log.warning("userAccount from the controller not saved: %s", problem)
        return False
    return save_account(path, parse_user_account(raw, controller_id=controller_id))


def account_for(path: Path | None, controller_id: str) -> DeviceAccount | None:
    """The saved account, if it came from this controller."""
    account = load_account(path)
    if account is None:
        return None
    if account.controller_id != controller_id:
        log.warning(
            "Saved Device Account is from another controller (%r, now %r); not using it",
            account.controller_id,
            controller_id,
        )
        return None
    return account


def move_account(path: Path | None, old_controller_id: str, new_controller_id: str) -> bool:
    """Keep the saved account when the controller's ID changed under the AP.

    Only an account saved for ``old_controller_id`` moves. Return True when
    the file now holds the account for ``new_controller_id``.
    """
    account = load_account(path)
    if account is None or account.controller_id != old_controller_id:
        return False
    return save_account(path, replace(account, controller_id=new_controller_id))


def _sync_dir(directory: Path) -> None:
    """Make a rename in ``directory`` survive a power cut."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
