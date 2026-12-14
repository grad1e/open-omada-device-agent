"""Session rebuild: how a managed EAP reconnects (Observed: EAP650, 6.3.0.112).

After the controller closes its session (Force Provision, a restart), an
EAP650 reconnects with PRE_CONNECT ``rebuild``, the usual verify steps, and
then sends REBUILD_REQUEST (``0x9000``) with ``{"configVersion": N}`` instead
of DEVICE_NEGOTIATION. The controller logs "handle v2 rebuild request", marks
the AP CONNECTED and answers REBUILD_RESPONSE (``0xA000``) with the full
config (the SET keys plus ``configVersion``, ``errorCode``, ``reset``,
``timeSetting``, ``dst``, ``userAccount``, ``controllerInfo``,
``dhcpSrvChanged``). The EAP sends no reply and goes on with INFORMs.

A negotiation instead takes the controller's adoption path. That path sends
the open device panel a radio update with only channel, max rate and
transmit power, so the panel showed Mode "802.11undefined" until reopened
(Observed: home Jio, 2026-12-12). The EAP650 panel kept its mode.
"""
from __future__ import annotations

import logging
import socket
import time
from collections.abc import Mapping
from typing import Any

from .adapters.inbound.ecsp.mappers.configuration import parse_config_body
from .adapters.inbound.ecsp.protocol import MessageType, build_message, send_tcp_message
from .adoption_handlers import (
    _apply_config_update,
    _apply_site_time_zone,
    _log_message,
    _recv_until,
)
from .adoption_messages import CONFIG_ERROR, CONFIG_OK, _describe_config_update, rebuild_result_body
from .set_results import SET_RESULTS
from .contexts.lifecycle.application import ManagedSessionServices
from .device_account import remember_user_account

log = logging.getLogger("open_omada.adoption")

# Keys only a REBUILD_RESPONSE has. The SET parser does not know them and
# fails the whole config on them (Observed: home Jio, 2026-12-12,
# "unsupported keys: errorCode,reset"). The lab controller answered with
# only `errCode` and `resetConfig` just after it restarted (Observed: lab
# Jio, 6.3.0.112, 2026-12-14); their values are Unknown.
REPLY_ONLY_KEYS = frozenset(
    {"errorCode", "errCode", "reset", "resetConfig", "controllerInfo", "dhcpSrvChanged"}
)
SESSION_KEYS = REPLY_ONLY_KEYS | {"configVersion", "timeSetting", "dst", "userAccount"}
# After a failed rebuild, negotiate for this long.
BLOCK_SECONDS = 3600.0

_blocked_until: float | None = None


class RebuildFailed(RuntimeError):
    """The controller did not accept the rebuild; the next reconnect negotiates."""


def rebuild_allowed(*, enabled: bool, managed_reconnect: bool, negotiation_config_version: int) -> bool:
    """Rebuild only a known session: a reconnect with a version and unchanged components.

    ``negotiation_config_version`` is 0 when the agent would ask for a full
    sync (no saved version, or its components changed); a rebuild could not
    tell the controller about new components, so it negotiates then.
    """
    if not enabled or not managed_reconnect or negotiation_config_version <= 0:
        return False
    return _blocked_until is None or time.monotonic() >= _blocked_until


def block_rebuild() -> None:
    global _blocked_until
    _blocked_until = time.monotonic() + BLOCK_SECONDS


def reset_rebuild_block() -> None:
    global _blocked_until
    _blocked_until = None


def request_rebuild(
    sock: socket.socket,
    *,
    seq: int,
    config_version: int,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> dict[str, Any]:
    """Send REBUILD_REQUEST and return the REBUILD_RESPONSE body.

    Raises RebuildFailed (and blocks rebuilds for an hour) when the
    controller answers with an error or a body without config.
    """
    request = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.REBUILD_REQUEST,
        body={"configVersion": config_version},
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
    )
    send_tcp_message(sock, request)
    _log_message("TX/TCP", request, dump_json=dump_json)
    log.info("Asked the controller to rebuild the session at configVersion=%d", config_version)
    try:
        reply = _recv_until(sock, MessageType.REBUILD_RESPONSE, dump_json=dump_json)
    except (EOFError, OSError):
        block_rebuild()
        raise
    header = reply.get("header") or {}
    body = reply.get("body")
    error = _int(header.get("error"))
    if isinstance(body, Mapping):
        error = error or _int(body.get("errorCode")) or _int(body.get("errCode"))
    if error or not isinstance(body, Mapping):
        block_rebuild()
        raise RebuildFailed(f"controller rejected REBUILD_REQUEST: error={error}; negotiating for the next hour")
    return dict(body)


def apply_rebuild(body: Mapping[str, Any], *, services: ManagedSessionServices, controller_id: str) -> int:
    """Apply a REBUILD_RESPONSE: time zone, Device Account, then the config.

    Returns the config errcode. Nothing is sent back; an EAP sends no reply.
    A reply with config gets its result in the next INFORM's ``cfgResults``,
    as an EAP650 sends it.
    """
    log.info(
        "REBUILD_RESPONSE: configVersion=%r reset=%r resetConfig=%r keys=%s",
        body.get("configVersion"),
        body.get("reset"),
        body.get("resetConfig"),
        ",".join(sorted(body)),
    )
    _apply_site_time_zone(dict(body), services=services)
    if not any(key not in SESSION_KEYS for key in body):
        remember_user_account(dict(body), services.settings.device_account_file, controller_id)
        return CONFIG_OK
    failed_keys: tuple[str, ...] = ()
    try:
        # The whole body, as for a SET: its configVersion marks a full sync,
        # so SSIDs the controller no longer has are removed.
        update = parse_config_body({key: value for key, value in body.items() if key not in REPLY_ONLY_KEYS})
        log.info("Parsed REBUILD_RESPONSE config domains: %s", _describe_config_update(update))
        errcode, failed_keys = _apply_config_update(update, services=services)
    except ValueError as exc:
        log.warning("Could not parse the config in REBUILD_RESPONSE: %s", exc)
        errcode = CONFIG_ERROR
    except Exception:  # noqa: BLE001 - a bad config must not end the agent
        log.exception("Unexpected error while applying REBUILD_RESPONSE")
        errcode = CONFIG_ERROR
    SET_RESULTS.record(rebuild_result_body(body, errcode=errcode, failed_keys=failed_keys), report=True)
    if errcode == CONFIG_OK:
        remember_user_account(dict(body), services.settings.device_account_file, controller_id)
    return errcode


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
