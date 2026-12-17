"""Managed-session steps: receive and log messages, apply configuration and send replies."""
from __future__ import annotations

import json
import logging
import socket
import time
from typing import Any, Callable

from .adapters.inbound.ecsp.mappers.configuration import parse_set_request, parse_time_zone
from .adapters.inbound.ecsp.mappers.portal_auth import parse_portal_auth_request
from .adapters.inbound.ecsp.protocol import (
    MessageType,
    build_message,
    message_type_name,
    recv_tcp_message,
    send_tcp_message,
)
from .adoption_messages import (
    CONFIG_ERROR,
    CONFIG_OK,
    _describe_config_update,
    _get_response_body,
    _notify_reply_body,
    _portal_auth_response_body,
    _project_inform_body,
    _set_response_body,
)
from .application.commands import ApplyDeviceConfigurationCommand
from .contexts.lifecycle.application import ManagedSessionServices
from .device_account import remember_user_account
from .inform_interval import send_everything
from .set_results import SET_RESULTS

log = logging.getLogger("open_omada.adoption")


def _log_message(direction: str, message: dict[str, Any], *, dump_json: bool) -> None:
    header = message.get("header") or {}
    msg_type = int(header.get("type", -1))
    log.info(
        "%s %s type=%s seq=%s error=%s",
        direction,
        message_type_name(msg_type),
        msg_type,
        header.get("seq"),
        header.get("error", 0),
    )
    if dump_json:
        log.info(
            "%s JSON %s",
            direction,
            json.dumps(message, ensure_ascii=False, separators=(",", ":")),
        )


# How long other messages may hold up the one the session waits for.
EXPECTED_MESSAGE_SECONDS = 120.0


def _recv_until(sock: socket.socket, expected: MessageType, *, dump_json: bool) -> dict[str, Any]:
    deadline = time.monotonic() + EXPECTED_MESSAGE_SECONDS
    while True:
        message, _ = recv_tcp_message(sock)
        _log_message("RX/TCP", message, dump_json=dump_json)
        header = message.get("header") or {}
        msg_type = int(header.get("type", -1))
        late = time.monotonic() >= deadline
        if msg_type == int(expected) and not late:
            return message
        if late:
            raise TimeoutError(f"the controller did not send {expected.name} in {EXPECTED_MESSAGE_SECONDS:g} s")
        log.warning(
            "Expected %s but controller sent %s first; keeping the session open.",
            expected.name,
            message_type_name(msg_type),
        )


# Time-based work while connected (the usteer baseline). WLAN schedules run
# on their own thread (WlanScheduleWatch).
SCHEDULE_TICK_SECONDS = 60.0


def _tick(services: ManagedSessionServices) -> None:
    tick = getattr(services.configuration, "tick", None)
    if tick is None:
        return
    try:
        tick()
    except Exception:  # noqa: BLE001 - a tick error must not drop the session
        log.exception("Periodic check failed")


def _apply_site_time_zone(body: dict[str, Any], *, services: ManagedSessionServices) -> None:
    """Apply ``timeSetting``/``dst`` from SYSTEM_NEGOTIATION; never fail the session."""
    time_zone = parse_time_zone(body)
    if time_zone is None:
        return
    log.info(
        "Site time zone: UTC offset %+d min, daylight saving %s",
        time_zone.utc_offset_minutes,
        body.get("dst"),
    )
    try:
        result = services.configuration.execute(
            ApplyDeviceConfigurationCommand(
                sequence_id=None, config_version=None, config_version_inc=None, time_zone=time_zone
            )
        )
    except Exception:  # noqa: BLE001 - the time zone must not block adoption
        log.exception("Could not apply the site time zone")
        return
    if not result.applied:
        log.warning("Could not apply the site time zone: %s", result.error)


def _apply_config_update(
    update: ApplyDeviceConfigurationCommand, *, services: ManagedSessionServices
) -> tuple[int, tuple[str, ...]]:
    """The SET's errcode, and the keys that alone made it fail (if known)."""
    result = services.configuration.execute(update)
    if not result.applied:
        log.error("AP configuration reconciliation failed: %s", result.error)
        return CONFIG_ERROR, tuple(result.failed_keys)
    log.info("AP configuration reconciliation completed: changed=%s", result.changed)
    return CONFIG_OK, ()


def _send_set_response(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    current_config_version: int | None,
    dump_json: bool,
    services: ManagedSessionServices,
) -> tuple[int, int, int]:
    """Acknowledge a controller SET_REQUEST and return version/sequence."""
    request_header = request.get("header") or {}
    errcode = CONFIG_OK
    failed_keys: tuple[str, ...] = ()
    try:
        reply_seq = None if request_header.get("seq") is None else int(request_header["seq"])
    except (TypeError, ValueError, OverflowError):
        # The controller could not match any answer to this SET.
        log.error("Ignoring a SET_REQUEST with an unusable header seq")
        return int(current_config_version or 0), 0, CONFIG_ERROR
    try:
        update = parse_set_request(request)
        # Check the reply can be built before anything changes on the AP: a SET
        # with a bad version or no sequenceId is refused, not half accepted.
        _set_response_body(request, current_config_version=current_config_version)
        log.info("Parsed AP SET_REQUEST domains: %s", _describe_config_update(update))
        errcode, failed_keys = _apply_config_update(update, services=services)
    except ValueError as exc:
        errcode = CONFIG_ERROR
        log.warning("Could not parse AP config domains in SET_REQUEST: %s", exc)
    except Exception:  # noqa: BLE001 - one bad SET must not end the agent
        # A value of the wrong JSON type (TypeError and the like) or a fault
        # while applying. Report the SET as failed and keep the session.
        errcode = CONFIG_ERROR
        log.exception("Unexpected error while handling SET_REQUEST")
    if errcode == CONFIG_OK:
        # Only a SET the agent accepted changes the saved account.
        remember_user_account(request.get("body"), services.settings.device_account_file, controller_id)
    try:
        response_body = _set_response_body(
            request, current_config_version=current_config_version, errcode=errcode, failed_keys=failed_keys
        )
    except (RuntimeError, TypeError, ValueError, OverflowError) as exc:
        # For example an incremental SET before any config version is known
        # (an adoption whose first full sync failed), or a version that is
        # not a number. Answer it as failed instead of ending the agent.
        log.error("Cannot build the SET_RESPONSE: %s", exc)
        errcode = CONFIG_ERROR
        try:
            response_body = _set_response_body(
                request, current_config_version=current_config_version, errcode=errcode
            )
        except (RuntimeError, TypeError, ValueError, OverflowError):
            # No usable sequenceId to answer with, so nothing can be sent.
            return int(current_config_version or 0), 0, CONFIG_ERROR
    SET_RESULTS.record(response_body)
    response = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.SET_RESPONSE,
        body=response_body,
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        # Request/response correlation uses the ECSP header seq, exactly as
        # INFORM_RESPONSE mirrors INFORM_REQUEST.seq.
        seq=reply_seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
        error=0,
    )
    send_tcp_message(sock, response)
    _log_message("TX/TCP", response, dump_json=dump_json)
    return (
        int(response_body["configVersion"]),
        int(response_body["sequenceId"]),
        int(response_body["errcode"]),
    )


def _send_inform(
    sock: socket.socket,
    *,
    seq: int,
    controller_id: str,
    started_at: float,
    need_reply: bool,
    dump_json: bool,
    services: ManagedSessionServices,
    take: Callable[[str], bool] = send_everything,
) -> bool:
    """Send one INFORM; False when it could not be built and was skipped."""
    # The first INFORM after a SET reply asks for an answer: the answer
    # proves the reply arrived (see set_results.py).
    need_reply = need_reply or SET_RESULTS.needs_reply()
    try:
        body = _project_inform_body(services=services, need_reply=need_reply, started_at=started_at, take=take)
    except Exception:  # noqa: BLE001 - a telemetry fault must not end the agent
        # Skip this inform; the next one is tried at the usual interval.
        log.exception("Could not build INFORM_REQUEST; skipping this one")
        return False
    results = SET_RESULTS.take_for_inform(seq)
    if results:
        body["cfgResults"] = {"setResults": results}
    inform = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.INFORM_REQUEST,
        body=body,
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
    )
    send_tcp_message(sock, inform)
    _log_message("TX/TCP", inform, dump_json=dump_json)
    return True


def _send_device_notify(
    sock: socket.socket,
    *,
    seq: int,
    notify_id: int,
    subject: int,
    content: dict[str, Any],
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> None:
    """Send an AP-initiated NOTIFY_REQUEST; nre=1 asks for no reply.

    The controller routes subject-based notifies (troubleshooting included)
    from the plain NOTIFY_REQUEST type even on V2 sessions; NOTIFY_REQUEST_V2
    is only handled for OLT devices.
    """
    notify = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.NOTIFY_REQUEST,
        body={"nid": notify_id, "sub": subject, "nre": 1, "ctnt": content},
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
    )
    send_tcp_message(sock, notify)
    _log_message("TX/TCP", notify, dump_json=dump_json)


def _send_portal_query(
    sock: socket.socket,
    *,
    seq: int,
    query_infos: list[dict[str, Any]],
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> None:
    """Ask whether guests at the portal already logged in (type 64).

    The controller answers with EVENT_PORTAL_AUTH (type 128), which the
    session applies like any other portal login (Observed: home EAP650s).
    """
    query = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.EVENT_PORTAL_QUERY,
        body={"queryInfos": query_infos},
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
    )
    send_tcp_message(sock, query)
    _log_message("TX/TCP", query, dump_json=dump_json)


def _send_get_response(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> tuple[int, int]:
    request_header = request.get("header") or {}
    response_body = _get_response_body(
        request, errcode=CONFIG_ERROR, handlers=getattr(services, "get_handlers", None)
    )
    response = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.GET_RESPONSE,
        body=response_body,
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=request_header.get("seq"),
        dest=controller_id,
        timestamp=int(time.time() * 1000),
        error=0,
    )
    send_tcp_message(sock, response)
    _log_message("TX/TCP", response, dump_json=dump_json)
    return int(response_body["sequenceId"]), int(response_body["errcode"])


def _handle_managed_get_request(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> tuple[int, int]:
    """Handle one managed GET through the injected session dependencies."""
    return _send_get_response(
        sock,
        request,
        controller_id=controller_id,
        dump_json=dump_json,
        services=services,
    )


def _send_notify_reply(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> bool:
    request_header = request.get("header") or {}
    body = request.get("body") or {}
    if isinstance(body, dict) and int(body.get("nre") or 0) == 1:
        log.info(
            "Controller NOTIFY_REQUEST has nre=1; no reply will be sent for subject=%r notifyId=%r",
            body.get("sub"),
            body.get("nid"),
        )
        return False
    request_type = int(request_header.get("type", -1))
    response_type = (
        MessageType.NOTIFY_REPLY_V2
        if request_type == int(MessageType.NOTIFY_REQUEST_V2)
        else MessageType.NOTIFY_REPLY
    )
    response = build_message(
        mac=services.settings.mac,
        msg_type=response_type,
        body=_notify_reply_body(request, errcode=CONFIG_ERROR),
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=request_header.get("seq"),
        dest=controller_id,
        timestamp=int(time.time() * 1000),
        error=0,
    )
    send_tcp_message(sock, response)
    _log_message("TX/TCP", response, dump_json=dump_json)
    return True


def _handle_portal_auth_request(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> tuple[int | None, int]:
    request_header = request.get("header") or {}
    request_seq = request_header.get("seq")
    errcode = CONFIG_OK
    try:
        update = parse_portal_auth_request(request)
        log.info("Parsed AP EVENT_PORTAL_AUTH domains: %s", _describe_config_update(update))
        errcode, _failed = _apply_config_update(update, services=services)
    except ValueError as exc:
        errcode = CONFIG_ERROR
        log.warning("Could not parse AP EVENT_PORTAL_AUTH body: %s", exc)
    except Exception:  # noqa: BLE001 - one bad event must not end the agent
        errcode = CONFIG_ERROR
        log.exception("Unexpected error while handling EVENT_PORTAL_AUTH")

    if request_seq is None:
        log.info(
            "Controller EVENT_PORTAL_AUTH has no ECSP seq; applied locally without response errcode=%d",
            errcode,
        )
        return None, errcode

    response = build_message(
        mac=services.settings.mac,
        msg_type=MessageType.EVENT_PORTAL_AUTH_RESPONSE,
        body=_portal_auth_response_body(errcode=errcode),
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=request_seq,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
        error=0,
    )
    send_tcp_message(sock, response)
    _log_message("TX/TCP", response, dump_json=dump_json)
    return int(request_seq), errcode


def _send_forget_response(
    sock: socket.socket,
    request: dict[str, Any],
    *,
    controller_id: str,
    dump_json: bool,
    services: ManagedSessionServices,
) -> MessageType:
    request_type = int((request.get("header") or {}).get("type", -1))
    if request_type == int(MessageType.FORGET_REQUEST_NO_RESET):
        response_type = MessageType.FORGET_RESPONSE_NO_RESET
    elif request_type == int(MessageType.FORGET_REQUEST):
        response_type = MessageType.FORGET_RESPONSE
    else:
        raise RuntimeError(f"cannot build forget response for message type {request_type}")

    response = build_message(
        mac=services.settings.mac,
        msg_type=response_type,
        body={},
        version=services.settings.ecsp_version,
        ver_cap=services.settings.ecsp_ver_cap,
        seq=None,
        dest=controller_id,
        timestamp=int(time.time() * 1000),
        error=0,
    )
    send_tcp_message(sock, response)
    _log_message("TX/TCP", response, dump_json=dump_json)
    return response_type
