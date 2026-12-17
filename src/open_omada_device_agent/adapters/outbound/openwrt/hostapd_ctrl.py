"""Read 802.1X user names from hostapd's control socket.

OpenWrt's hostapd ubus object does not give the identity a client logged in
with. The control socket does: ``STA <mac>`` answers with
``dot1xAuthSessionUserName=<name>`` for a client of a WPA-Enterprise SSID
(Observed: lab Jio, wpad-mbedtls 2025.08.26, PEAP). hostapd runs as the
``network`` user, so the reply socket must be writable by it.
"""
from __future__ import annotations

import logging
import os
import socket
import tempfile
from collections.abc import Iterable
from pathlib import Path

LOGGER = logging.getLogger("open_omada.openwrt.hostapd_ctrl")

CTRL_DIR = Path("/var/run/hostapd")
USER_NAME_KEY = "dot1xAuthSessionUserName="
TIMEOUT_SECONDS = 1.0


def parse_user_name(reply: str) -> str | None:
    for line in reply.splitlines():
        if line.startswith(USER_NAME_KEY):
            return line[len(USER_NAME_KEY):].strip() or None
    return None


def radius_user_names(
    ifname: str, macs: Iterable[str], ctrl_dir: Path = CTRL_DIR
) -> dict[str, str]:
    """User name per client MAC; clients with none are left out."""
    path = ctrl_dir / ifname
    macs = list(macs)
    if not macs or not path.exists():
        return {}
    names: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="open-omada-ctrl-") as tmp:
        local = os.path.join(tmp, "s")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.bind(local)
            os.chmod(tmp, 0o755)
            os.chmod(local, 0o777)
            sock.settimeout(TIMEOUT_SECONDS)
            sock.connect(str(path))
            for mac in macs:
                sock.send(f"STA {mac}".encode())
                name = parse_user_name(sock.recv(8192).decode(errors="replace"))
                if name:
                    names[mac] = name
        except OSError as error:
            LOGGER.debug("hostapd control socket %s: %s", path, error)
        finally:
            sock.close()
    return names
