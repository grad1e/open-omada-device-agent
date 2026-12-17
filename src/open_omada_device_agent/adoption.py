"""ECSP V2 adoption, managed reconnect, configuration ACKs and informs."""
from __future__ import annotations

import hashlib
import json
import logging
import socket
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .inform_watchdog import InformWatchdog
from .adapters.inbound.ecsp.crypto import calculate_md5_hash_auth, upper_md5

from .adapters.inbound.ecsp.tls import open_ecsp_tls
from .adapters.inbound.ecsp.mappers.configuration import parse_config_body
from .adapters.inbound.ecsp.protocol import (
    CipherType,
    MessageType,
    build_message,
    message_type_name,
    recv_tcp_message,
    send_tcp_message,
)
from .contexts.lifecycle.domain import ManagedState
from .contexts.lifecycle.infrastructure.session_state import inform_interval_map
from .device_account import FACTORY_PASSWORD, FACTORY_USERNAME, account_for, remember_user_account
from .contexts.lifecycle.application import ManagedSessionServices
from .inform_interval import (
    INFORM_AFTER_SET_SECONDS,
    InformSchedule,
    inform_interval_seconds,
    send_nothing_due,
)
from .rebuild import apply_rebuild, rebuild_allowed, request_rebuild
from .controller_link import CONTROLLER_LINK
from .set_results import SET_RESULTS
from .adoption_messages import (
    CONFIG_OK,
    _device_negotiation_body,
    _preconnect_body,
)
from .adoption_handlers import (
    SCHEDULE_TICK_SECONDS,
    _apply_site_time_zone,
    _handle_managed_get_request,
    _handle_portal_auth_request,
    _log_message,
    _recv_until,
    _send_device_notify,
    _send_portal_query,
    _send_forget_response,
    _send_inform,
    _send_notify_reply,
    _send_set_response,
    _tick,
)


log = logging.getLogger("open_omada.adoption")

# A controller message with a missing or non-numeric field: answer or skip
# that message, but keep the session (one bad message must not end the agent).
BAD_MESSAGE_ERRORS = (RuntimeError, TypeError, ValueError, KeyError, AttributeError, OverflowError)


class AuthenticationRejected(RuntimeError):
    """Controller rejected the Device Account credentials for this attempt."""


@dataclass
class AdoptionResult:
    reached_system_verify: bool = False
    controller_id: str = ""
    username: str = ""
    # The controller answered an INFORM in this session. A controller that
    # does not know the AP under this controller ID closes the session after
    # the initial sync, before it answers (Observed: 6.4.0.41).
    inform_answered: bool = False


def component_fingerprint(components: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(sorted(f"{name}={version}" for name, version in components.items()))


def session_fingerprint(profile: object) -> tuple[str, ...]:
    """Components plus the settings the agent applies outside components.

    IP Settings (``lanSetting``) has no component. When the agent starts
    applying it (``OMADA_CAP_IP_SETTINGS`` turned on), the controller must
    send it again, so it counts as a change like a new component.
    """
    components = component_fingerprint(profile.components_v2())  # type: ignore[attr-defined]
    # The switch, not the current report: the report is None for a LAN
    # protocol Omada has no name for, or when ``uci`` fails.
    if getattr(profile, "manages_lan_setting", False) is True:
        components = (*components, "local:lanSetting")
    return components


# deviceInfo fields that describe the device. The rest (upTime, cpuUti,
# memUti, ...) change all the time and would force a negotiation on every
# reconnect.
_REPORTED_DEVICE_FIELDS = ("model", "modelVersion", "firmwareVersion", "hardwareVersion")


def device_report(profile: object) -> str:
    """Short hash of the device facts only a negotiation sends.

    ``components_v2`` is part of it: the controller decides what it sends
    (for example the site country) from the component versions.

    The controller builds each radio's channel and width choices from
    ``channelInfo`` and ``radioCap``, and shows the model's region from
    ``deviceMisc.customizeRegion`` (Observed: home controller 6.3.0.112,
    2026-12-12). A session rebuild sends none of them, so when this hash
    changes (a new Wi-Fi country, region or model) the agent negotiates.
    """
    info = profile.device_info()  # type: ignore[attr-defined]
    report = {
        "channelInfo": list(profile.channel_info()),  # type: ignore[attr-defined]
        "radioCap": list(profile.radio_cap()),  # type: ignore[attr-defined]
        "devCap": dict(profile.dev_cap()),  # type: ignore[attr-defined]
        "components_v2": dict(profile.components_v2()),  # type: ignore[attr-defined]
        "deviceMisc": dict(profile.device_misc()),  # type: ignore[attr-defined]
        "deviceInfo": {key: info.get(key) for key in _REPORTED_DEVICE_FIELDS},
    }
    raw = json.dumps(report, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def negotiation_version(
    *,
    managed_reconnect: bool,
    known_config_version: int | None,
    known_components: tuple[str, ...],
    components: tuple[str, ...],
    wanted: bool = False,
) -> int:
    """configVersion to report in DEVICE_NEGOTIATION; 0 asks for a full sync.

    ``wanted``: the AP needs every setting again (a PPSK write was cut off).
    """
    if not managed_reconnect or not known_config_version:
        return 0
    if wanted:
        log.warning("Asking the controller for a full config sync: a PPSK change was not saved")
        return 0
    if components != tuple(known_components):
        # A reconnect with the saved configVersion gets no config back. After
        # the component list changes (usteer installed, for example), the
        # controller must resend keys it held back before, so report 0: that
        # brings a full sync (Observed: lab, 6.3.0.112).
        log.info("ECSP components changed since the last session; asking for a full config sync")
        return 0
    return int(known_config_version)


def version_to_save_at_start(*, managed_reconnect: bool, config_version: int | None) -> int | None:
    """The config version to save right after the initial sync.

    On a first adoption nothing is applied yet, so save no version: a drop
    before the full sync applies then makes the controller send it again on
    reconnect. The first applied SET saves the real version.
    """
    return config_version if managed_reconnect else None


def components_to_save_at_start(
    *,
    managed_reconnect: bool,
    negotiation_config_version: int,
    known_components: tuple[str, ...],
    components: tuple[str, ...],
) -> tuple[str, ...]:
    """Component list for the state file before any SET is applied.

    When a reconnect asked for a full sync, keep the old list: if the sync
    fails or the session drops, the next reconnect asks for it again.
    """
    if managed_reconnect and negotiation_config_version == 0:
        return tuple(known_components)
    return components


def components_after_set(
    saved: tuple[str, ...],
    components: tuple[str, ...],
    *,
    applied: bool,
    body: object,
) -> tuple[str, ...]:
    """Component list for the state file after a SET.

    Only an applied SET whose body carries ``configVersion`` (a full sync)
    makes the new list the saved one.
    """
    if applied and isinstance(body, dict) and body.get("configVersion") is not None:
        return components
    return saved


# At most one reconnect per this many seconds to retry a failed full sync, so
# a full sync that keeps failing cannot turn every small SET into a reconnect.
FULL_SYNC_RETRY_SECONDS = 600.0


@dataclass(frozen=True)
class SetOutcome:
    """What the session does after answering a SET_REQUEST."""

    save: bool  # write the state file
    saved_version: int  # configVersion for the state file; 0 asks for a full sync
    full_sync_pending: bool
    reconnect: bool  # end the session so the reconnect asks for a full sync


def outcome_after_set(
    *,
    body: object,
    errcode: int,
    applied_version: int,
    full_sync_pending: bool,
    now: float,
    last_retry_at: float | None,
    wanted: bool = False,
) -> SetOutcome:
    """Decide how a SET changes the saved version and whether to resync.

    A failed full sync (``configVersion``) leaves the AP out of date. A later
    incremental SET only carries its own change, and adding its
    ``configVersionInc`` to the old version would tell the controller the AP
    is in sync. The controller does not resend a failed full sync by itself
    (Observed: lab, 6.3.0.112). So the agent saves version 0, which makes the
    next reconnect ask for a full sync, and after an incremental SET that
    applies (the cause may be fixed now) it reconnects to ask for one.

    ``wanted``: the AP itself needs a full sync (a PPSK write was cut off).
    It reconnects at once to ask for one.
    """
    full = isinstance(body, dict) and body.get("configVersion") is not None
    if wanted:
        retry = last_retry_at is None or now - last_retry_at >= FULL_SYNC_RETRY_SECONDS
        return SetOutcome(True, 0, True, retry)
    if errcode != CONFIG_OK:
        if full:
            return SetOutcome(True, 0, True, False)
        return SetOutcome(False, applied_version, full_sync_pending, False)
    if full or not full_sync_pending:
        return SetOutcome(True, applied_version, False, False)
    # One-off commands (rogueApScan) carry no version and are no config change.
    change = isinstance(body, dict) and body.get("configVersionInc") is not None
    retry = change and (last_retry_at is None or now - last_retry_at >= FULL_SYNC_RETRY_SECONDS)
    return SetOutcome(True, 0, True, retry)


_last_full_sync_retry_at: float | None = None


def _full_sync_wanted(services: object) -> bool:
    wanted = getattr(services, "full_sync_wanted", None)
    return bool(wanted and wanted())


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def session_version_after_set(
    *, current: int | None, applied_version: int, errcode: int, body: object
) -> int | None:
    """Version the session uses to answer the next incremental SET.

    A first adoption whose full sync fails has no version yet, and with none
    every incremental SET would be answered as failed, so the retry after a
    change that applies would never start. Use 0 then: that answer is a
    mismatch, and the retry reconnects with version 0 anyway.
    """
    if errcode == CONFIG_OK:
        return applied_version
    if current is None and isinstance(body, dict) and body.get("configVersion") is not None:
        return 0
    return current


def _device_credentials(services: ManagedSessionServices, preconnect_body: Mapping[str, Any]) -> tuple[str, str]:
    """Pick the Device Account user name and password MD5 for verification.

    A factory-new AP (no managed state) is checked against the factory account
    ``admin``/``admin`` (Observed: Controller 6.2.14.11 and 6.3.0.111). An
    adopted AP uses the site account the controller sent at adoption, and the
    ``OMADA_DEVICE_*`` settings only when none was saved for this controller.
    """
    state = services.state_repository.load()
    if state is None:
        log.info("No managed state: verifying with the factory Device Account")
        return FACTORY_USERNAME, upper_md5(FACTORY_PASSWORD)
    account = account_for(services.settings.device_account_file, state.controller_id)
    if account is not None:
        return account.username, account.password_md5
    username = services.settings.device_username or str(preconnect_body.get("username") or "")
    if not username:
        raise RuntimeError(
            "controller did not return a username; set OMADA_DEVICE_USERNAME to the site's Device Account username"
        )
    if not services.settings.device_password:
        raise RuntimeError(
            "No saved site Device Account and OMADA_DEVICE_PASSWORD is empty. "
            "Set it to the site's Device Account password, or forget the AP in the controller and adopt it again."
        )
    return username, upper_md5(services.settings.device_password)


def controller_portal_ports(system_body: Any) -> tuple[int | None, int | None]:
    """The controller's portal page ports (HTTP, HTTPS) from SYSTEM_NEGOTIATION.

    ``controllerSetting`` carries ``portalHttpPort`` and ``portalHttpsPort``
    (Observed: 18088 and 18843 from a Docker controller, 6.3.0.112).
    """
    setting = system_body.get("controllerSetting") if isinstance(system_body, dict) else None
    if not isinstance(setting, dict):
        return None, None

    def port(key: str) -> int | None:
        try:
            value = int(setting.get(key))
        except (TypeError, ValueError):
            return None
        return value if 1 <= value <= 65535 else None

    return port("portalHttpPort"), port("portalHttpsPort")


def _handle_system_negotiation(system_body: Any, *, services: ManagedSessionServices, controller_id: str) -> None:
    """Use what SYSTEM_NEGOTIATION carries: the site time zone and Device Account."""
    if not isinstance(system_body, dict):
        log.warning("SYSTEM_NEGOTIATION has no object body: %r", system_body)
        return
    log.info(
        "SYSTEM_NEGOTIATION accepted: configVersion=%r sequenceId=%r keys=%s",
        system_body.get("configVersion"),
        system_body.get("sequenceId"),
        ",".join(sorted(system_body.keys())),
    )
    _apply_site_time_zone(system_body, services=services)
    remember_user_account(system_body, services.settings.device_account_file, controller_id)


class _SeqCounter:
    """The ECSP header ``seq`` across sessions of one agent process.

    An EAP650 keeps counting when it reconnects: its last INFORM was seq
    468, its reconnect messages carried 468 and its next INFORM 469
    (Observed: home, Controller 6.3.0.112, 2026-12-12). The agent starts
    each session one past the last seq it used. An agent restart starts at
    1 again, as an EAP reboot is likely to (Inferred).
    """

    MAX = 2**31 - 1

    def __init__(self) -> None:
        self.last = 0

    def first(self) -> int:
        return self.last + 1 if 0 < self.last < self.MAX - 1000 else 1

    def end(self, seq: int) -> None:
        self.last = seq


SESSION_SEQ = _SeqCounter()


def _reset_after_forget(msg_type: int, services: Any) -> bool:
    """Start the factory reset after a resetting Forget; True when started.

    ``FORGET_REQUEST_NO_RESET`` leaves the AP as it is, as its name says.
    """
    factory_reset = getattr(services, "factory_reset", None)
    if msg_type != int(MessageType.FORGET_REQUEST) or factory_reset is None:
        return False
    return factory_reset.request(
        lambda body: services.configuration.execute(parse_config_body(body)).applied
    )


def run_v2_adoption(
    *,
    controller_host: str,
    adopt_port: int,
    controller_id: str,
    dump_json: bool = False,
    managed_reconnect: bool = False,
    known_config_version: int | None = None,
    known_components: tuple[str, ...] = (),
    services: ManagedSessionServices,
) -> AdoptionResult:
    global _last_full_sync_retry_at
    if not controller_id:
        raise RuntimeError(
            "No controller ID: PRE_ADOPT_REQUEST had no header.dest, OMADA_CONTROLLER_ID is empty "
            "and the controller's /api/info gave none. Set OMADA_CONTROLLER_ID to result.omadacId "
            "from https://<controller>/api/info."
        )

    log.info(
        "Opening V2 %s TCP session to %s:%d",
        "managed-reconnect" if managed_reconnect else "manage/adopt",
        controller_host,
        adopt_port,
    )
    sock = open_ecsp_tls(
        controller_host,
        adopt_port,
        timeout=services.settings.tcp_timeout,
        verify=services.settings.tls_verify,
        ca_file=services.settings.tls_ca_file,
    )

    seq = SESSION_SEQ.first()
    started_at = time.monotonic()
    managed_ready = False
    SET_RESULTS.start_session()
    inform_answered = False
    try:
        preconnect = build_message(
            mac=services.settings.mac,
            msg_type=MessageType.PRE_CONNECT_INFO,
            body=_preconnect_body(controller_id, profile=services.device_profile, managed_reconnect=managed_reconnect),
            version=services.settings.ecsp_version,
            ver_cap=services.settings.ecsp_ver_cap,
            seq=seq,
            dest=controller_id,
            timestamp=int(time.time() * 1000),
        )
        send_tcp_message(sock, preconnect)
        _log_message("TX/TCP", preconnect, dump_json=dump_json)

        response = _recv_until(sock, MessageType.PRE_CONNECT_INFO_RESPONSE, dump_json=dump_json)
        response_header = response.get("header") or {}
        if int(response_header.get("error", 0)) != 0:
            raise RuntimeError(
                f"controller rejected PRE_CONNECT_INFO: error={response_header.get('error')}"
            )
        body = response.get("body") or {}
        random_device_key = body.get("randomKeyForDeviceVerify")
        if not isinstance(random_device_key, str) or len(random_device_key) < 36:
            raise RuntimeError(
                "PRE_CONNECT_INFO_RESPONSE has no usable randomKeyForDeviceVerify"
            )

        username, password_md5 = _device_credentials(services, body)
        if services.settings.device_cipher_type != int(CipherType.MD5):
            raise RuntimeError(
                "this implementation currently supports only the verified legacy MD5 branch (OMADA_DEVICE_CIPHER_TYPE=5)"
            )

        random_system_key = str(uuid.uuid4())
        device_auth = calculate_md5_hash_auth(username, password_md5, random_device_key)
        seq += 1
        verify = build_message(
            mac=services.settings.mac,
            msg_type=MessageType.DEVICE_VERIFY_INFO,
            body={
                "auth": device_auth,
                "randomKeyForSystemVerify": random_system_key,
                "cipherType": int(CipherType.MD5),
            },
            version=services.settings.ecsp_version,
            ver_cap=services.settings.ecsp_ver_cap,
            seq=seq,
            dest=controller_id,
            timestamp=int(time.time() * 1000),
        )
        send_tcp_message(sock, verify)
        _log_message("TX/TCP", verify, dump_json=dump_json)

        verify_response = _recv_until(sock, MessageType.DEVICE_VERIFY_RESPONSE, dump_json=dump_json)
        verify_header = verify_response.get("header") or {}
        verify_error = int(verify_header.get("error", 0))
        if verify_error != 0:
            raise AuthenticationRejected(
                f"controller rejected DEVICE_VERIFY_INFO: error={verify_error}. "
                "The Device Account username/password most likely do not match."
            )

        verify_body = verify_response.get("body") or {}
        controller_auth = verify_body.get("auth")
        expected_controller_auth = calculate_md5_hash_auth(username, password_md5, random_system_key)
        if not isinstance(controller_auth, str):
            raise RuntimeError("DEVICE_VERIFY_RESPONSE succeeded but contains no legacy auth")
        if controller_auth.upper() != expected_controller_auth.upper():
            raise RuntimeError(
                "controller system-auth did not verify; refusing to mark SYSTEM_VERIFY_RESULT success"
            )
        log.info("Mutual legacy ECSP authentication verified for username=%r", username)

        seq += 1
        system_result = build_message(
            mac=services.settings.mac,
            msg_type=MessageType.SYSTEM_VERIFY_RESULT,
            body={},
            version=services.settings.ecsp_version,
            ver_cap=services.settings.ecsp_ver_cap,
            seq=seq,
            dest=controller_id,
            timestamp=int(time.time() * 1000),
            error=0,
        )
        send_tcp_message(sock, system_result)
        _log_message("TX/TCP", system_result, dump_json=dump_json)

        verify_ack = _recv_until(sock, MessageType.VERIFY_RESULT_ACK, dump_json=dump_json)
        verify_ack_error = int((verify_ack.get("header") or {}).get("error", 0))
        if verify_ack_error != 0:
            raise RuntimeError(
                f"controller rejected SYSTEM_VERIFY_RESULT: error={verify_ack_error}"
            )
        log.info("VERIFY_RESULT_ACK accepted")

        seq += 1
        components = session_fingerprint(services.device_profile)
        negotiation_config_version = negotiation_version(
            managed_reconnect=managed_reconnect,
            known_config_version=known_config_version,
            wanted=_full_sync_wanted(services),
            known_components=known_components,
            components=components,
        )
        saved_components = components_to_save_at_start(
            managed_reconnect=managed_reconnect,
            negotiation_config_version=negotiation_config_version,
            known_components=tuple(known_components),
            components=components,
        )
        previous = services.state_repository.load() if managed_reconnect else None
        current_device_report = device_report(services.device_profile)
        device_report_changed = previous is not None and previous.device_report != current_device_report
        if device_report_changed:
            log.info("Device facts (channels, radio caps, region, model) changed since the last negotiation; negotiating instead of a rebuild")
        if rebuild_allowed(
            enabled=getattr(services.settings, "ecsp_rebuild", True),
            managed_reconnect=managed_reconnect,
            negotiation_config_version=negotiation_config_version,
        ) and previous is not None and previous.inform_interval and not device_report_changed:
            # Without a saved INFORM schedule (a state file from an older
            # agent), negotiate once: that saves one for the next rebuild.
            # The same when the device facts changed: only a negotiation
            # sends them.
            # A managed EAP reconnects with a session rebuild, not a new
            # negotiation (Observed: EAP650, see rebuild.py).
            rebuild_body = request_rebuild(
                sock,
                seq=seq,
                config_version=negotiation_config_version,
                controller_id=controller_id,
                dump_json=dump_json,
                services=services,
            )
            # No SYSTEM_NEGOTIATION here: use the INFORM schedule saved from
            # the last one, kept across agent restarts.
            inform_map = previous.inform_interval
            system_body = {"informInterval": dict(inform_map)}
            portal_http_port = previous.portal_http_port
            portal_https_port = previous.portal_https_port
            inform_interval = inform_interval_seconds(system_body, services.settings.inform_interval)
            inform_schedule = InformSchedule(system_body)
            managed_ready = True
            rebuild_errcode = apply_rebuild(rebuild_body, services=services, controller_id=controller_id)
            config_version = _int_or(rebuild_body.get("configVersion"), negotiation_config_version)
            sequence_id = previous.sequence_id
            if rebuild_errcode != CONFIG_OK:
                # Ask for a full sync on the next reconnect.
                log.error("The config in REBUILD_RESPONSE failed locally; the next reconnect asks for a full sync")
                saved_components = ()
            log.warning("Session rebuilt; starting managed AP informs.")
        else:
            log.info("Starting AP capability negotiation")
            negotiation_body = _device_negotiation_body(
                controller_id, profile=services.device_profile, config_version=negotiation_config_version
            )
            log.info(
                "Advertising %d ECSP V2 AP components at configVersion=%d: %s",
                len(negotiation_body["components_v2"]),
                negotiation_config_version,
                ",".join(sorted(negotiation_body["components_v2"])),
            )
            negotiation = build_message(
                mac=services.settings.mac,
                msg_type=MessageType.DEVICE_NEGOTIATION,
                body=negotiation_body,
                version=services.settings.ecsp_version,
                ver_cap=services.settings.ecsp_ver_cap,
                seq=seq,
                dest=controller_id,
                timestamp=int(time.time() * 1000),
            )
            send_tcp_message(sock, negotiation)
            _log_message("TX/TCP", negotiation, dump_json=dump_json)

            system_negotiation = _recv_until(
                sock, MessageType.SYSTEM_NEGOTIATION, dump_json=dump_json
            )
            system_header = system_negotiation.get("header") or {}
            system_error = int(system_header.get("error", 0))
            if system_error != 0:
                raise RuntimeError(
                    f"controller rejected DEVICE_NEGOTIATION: error={system_error}"
                )

            system_body = system_negotiation.get("body")
            inform_map = inform_interval_map(
                system_body.get("informInterval") if isinstance(system_body, dict) else None
            )
            _handle_system_negotiation(system_body, services=services, controller_id=controller_id)
            portal_http_port, portal_https_port = controller_portal_ports(system_body)
            inform_interval = inform_interval_seconds(system_body, services.settings.inform_interval)
            inform_schedule = InformSchedule(system_body)

            seq += 1
            init_sync_result = build_message(
                mac=services.settings.mac,
                msg_type=MessageType.INIT_SYNC_RESULT,
                version=services.settings.ecsp_version,
                ver_cap=services.settings.ecsp_ver_cap,
                seq=seq,
                dest=controller_id,
                timestamp=int(time.time() * 1000),
                error=0,
                include_body=False,
            )
            send_tcp_message(sock, init_sync_result)
            _log_message("TX/TCP", init_sync_result, dump_json=dump_json)

            init_ack = _recv_until(sock, MessageType.INIT_SYNC_RESULT_ACK, dump_json=dump_json)
            init_ack_error = int((init_ack.get("header") or {}).get("error", 0))
            if init_ack_error != 0:
                raise RuntimeError(
                    f"controller rejected INIT_SYNC_RESULT: error={init_ack_error}"
                )

            managed_ready = True
            log.warning(
                "INIT_SYNC_RESULT_ACK received. ECSP V2 adoption/initial-sync handshake is complete; "
                "starting managed AP informs and logging post-adoption traffic."
            )

            config_version = known_config_version if managed_reconnect else None
            sequence_id = None
            if isinstance(system_body, dict):
                if system_body.get("configVersion") is not None:
                    config_version = int(system_body["configVersion"])
                if system_body.get("sequenceId") is not None:
                    sequence_id = int(system_body["sequenceId"])
        saved = services.state_repository.save(ManagedState(
            version=1,
            mac=services.settings.mac,
            controller_host=controller_host,
            controller_id=controller_id,
            manage_port=adopt_port,
            site_id=services.settings.site_id,
            username=username,
            config_version=version_to_save_at_start(
                managed_reconnect=managed_reconnect, config_version=config_version
            ),
            sequence_id=sequence_id,
            updated_at=int(time.time()),
            components=saved_components,
            portal_http_port=portal_http_port,
            portal_https_port=portal_https_port,
            inform_interval=inform_map,
            device_report=current_device_report,
        ))
        log.info(
            "Managed reconnect state saved to %s (controller=%s:%d, mac=%s); no password is persisted",
            services.settings.state_file,
            saved.controller_host,
            saved.manage_port,
            saved.mac,
        )

        # A real EAP begins sending informs after initial sync. Every one
        # asks for an INFORM_RESPONSE, as the EAP225 does, so a controller
        # that stops answering is noticed (see inform_watchdog.py).
        watchdog = InformWatchdog()
        if session_started := getattr(getattr(services, "portal_queries", None), "session_started", None):
            session_started()
        seq += 1
        if _send_inform(
            sock,
            seq=seq,
            controller_id=controller_id,
            started_at=started_at,
            need_reply=True,
            dump_json=dump_json,
            services=services,
            take=inform_schedule.take,
        ):
            watchdog.sent()
        next_inform_at = time.monotonic() + inform_interval
        # A small INFORM (deviceInfo and cfgResults) due after a SET reply.
        after_set_inform_at: float | None = None
        next_tick_at = time.monotonic()

        # The next phase is the managed-device protocol (SET/GET/INFORM/NOTIFY).
        # SET_RESPONSE is grounded in the controller's BaseConfigResponse
        # schema. GET/NOTIFY handlers preserve request correlation and return
        # explicit unsupported responses until payload-specific bodies are known.
        notify_id = 0
        # A reconnect that asked for a full sync stays pending until one applies.
        full_sync_pending = managed_reconnect and negotiation_config_version == 0
        stale = getattr(services, "notifications", None)
        if stale is not None:
            stale.clear()  # Output for a previous session's checks is stale.
        sock.settimeout(0.5)
        session_reset = getattr(services, "session_reset", None)
        if session_reset is not None:
            session_reset.clear()  # this session already uses the current address
        while True:
            if session_reset is not None and session_reset.is_set():
                session_reset.clear()
                raise ConnectionResetError("LAN address changed; reconnecting from the new address")
            now = time.monotonic()
            if now >= next_inform_at:
                if watchdog.expired():
                    raise ConnectionError(
                        f"controller did not answer the last {watchdog.unanswered} INFORMs; reconnecting"
                    )
                seq += 1
                if _send_inform(
                    sock,
                    seq=seq,
                    controller_id=controller_id,
                    started_at=started_at,
                    need_reply=True,
                    dump_json=dump_json,
                    services=services,
                    take=inform_schedule.take,
                ):
                    watchdog.sent()
                next_inform_at = now + inform_interval
                after_set_inform_at = None  # this INFORM carried the cfgResults
            elif after_set_inform_at is not None and now >= after_set_inform_at:
                after_set_inform_at = None
                seq += 1
                if _send_inform(
                    sock,
                    seq=seq,
                    controller_id=controller_id,
                    started_at=started_at,
                    need_reply=True,
                    dump_json=dump_json,
                    services=services,
                    take=send_nothing_due,
                ):
                    watchdog.sent()
            if now >= next_tick_at:
                next_tick_at = now + SCHEDULE_TICK_SECONDS
                _tick(services)

            notifications = getattr(services, "notifications", None)
            for notification in notifications.drain() if notifications is not None else ():
                seq += 1
                notify_id += 1
                _send_device_notify(
                    sock,
                    seq=seq,
                    notify_id=notify_id,
                    subject=notification.subject,
                    content=notification.content,
                    controller_id=controller_id,
                    dump_json=dump_json,
                    services=services,
                )

            portal_queries = getattr(services, "portal_queries", None)
            query_infos = portal_queries() if portal_queries is not None else []
            if query_infos:
                seq += 1
                _send_portal_query(
                    sock,
                    seq=seq,
                    query_infos=query_infos,
                    controller_id=controller_id,
                    dump_json=dump_json,
                    services=services,
                )

            try:
                message, _ = recv_tcp_message(sock)
            except socket.timeout:
                continue
            except ValueError as exc:
                # A bad length or body: the stream cannot be trusted any more.
                raise ConnectionError(f"malformed ECSP frame: {exc}") from exc

            header = message.get("header") or {}
            try:
                if not isinstance(header, dict):
                    raise ValueError("header is not an object")
                msg_type = int(header.get("type", -1))
            except (TypeError, ValueError) as exc:
                log.warning("Ignoring ECSP message with a bad header: %s", exc)
                continue
            _log_message("RX/TCP", message, dump_json=dump_json)

            if msg_type == int(MessageType.INFORM_RESPONSE):
                inform_answered = True
                watchdog.answered()
                CONTROLLER_LINK.answered()
                try:
                    SET_RESULTS.confirm(int(header.get("seq")))
                except (TypeError, ValueError):
                    pass
            elif msg_type == int(MessageType.SET_REQUEST):
                applied_config_version, applied_sequence_id, set_errcode = _send_set_response(
                    sock,
                    message,
                    controller_id=controller_id,
                    current_config_version=config_version,
                    dump_json=dump_json,
                    services=services,
                )
                # An EAP sends a small INFORM right after each SET reply, with
                # only deviceInfo and the SET's cfgResults (Observed: EAP225).
                # The regular INFORMs keep their own times.
                if after_set_inform_at is None:
                    after_set_inform_at = time.monotonic() + INFORM_AFTER_SET_SECONDS
                outcome = outcome_after_set(
                    body=message.get("body"),
                    errcode=set_errcode,
                    applied_version=applied_config_version,
                    full_sync_pending=full_sync_pending,
                    now=time.monotonic(),
                    last_retry_at=_last_full_sync_retry_at,
                    wanted=_full_sync_wanted(services),
                )
                if outcome.full_sync_pending and not full_sync_pending and not outcome.reconnect:
                    log.warning(
                        "A full config sync failed; the AP may be out of date. It asks for a new "
                        "full sync after the next change that applies, or use Force Provision."
                    )
                full_sync_pending = outcome.full_sync_pending
                config_version = session_version_after_set(
                    current=config_version,
                    applied_version=applied_config_version,
                    errcode=set_errcode,
                    body=message.get("body"),
                )
                if set_errcode != CONFIG_OK:
                    log.error(
                        "Controller SET_REQUEST failed locally: errcode=%d sequenceId=%d",
                        set_errcode,
                        applied_sequence_id,
                    )
                else:
                    sequence_id = applied_sequence_id
                    saved_components = components_after_set(
                        saved_components, components, applied=True, body=message.get("body")
                    )
                if outcome.save:
                    services.state_repository.save(ManagedState(
                        version=1,
                        mac=services.settings.mac,
                        controller_host=controller_host,
                        controller_id=controller_id,
                        manage_port=adopt_port,
                        site_id=services.settings.site_id,
                        username=username,
                        config_version=outcome.saved_version,
                        sequence_id=sequence_id,
                        updated_at=int(time.time()),
                        components=saved_components,
                        portal_http_port=portal_http_port,
                        portal_https_port=portal_https_port,
                        inform_interval=inform_map,
                        device_report=current_device_report,
                    ))
                if set_errcode == CONFIG_OK:
                    log.info(
                        "Applied controller config envelope: configVersion=%d sequenceId=%d; "
                        "managed state updated with configVersion=%d%s",
                        applied_config_version,
                        applied_sequence_id,
                        outcome.saved_version,
                        " (full sync pending)" if outcome.full_sync_pending else "",
                    )
                if outcome.reconnect:
                    _last_full_sync_retry_at = time.monotonic()
                    log.warning(
                        "Reconnecting to ask the controller for a full config sync"
                    )
                    return AdoptionResult(managed_ready, controller_id, username, inform_answered)
            elif msg_type == int(MessageType.GET_REQUEST):
                try:
                    get_sequence_id, get_errcode = _handle_managed_get_request(
                        sock,
                        message,
                        controller_id=controller_id,
                        dump_json=dump_json,
                        services=services,
                    )
                except BAD_MESSAGE_ERRORS as exc:
                    log.warning("Ignoring a GET_REQUEST that cannot be answered: %s", exc)
                    continue
                if get_errcode != CONFIG_OK:
                    log.error(
                        "Controller GET_REQUEST key is unsupported locally: errcode=%d sequenceId=%d",
                        get_errcode,
                        get_sequence_id,
                    )
            elif msg_type in {
                int(MessageType.NOTIFY_REQUEST),
                int(MessageType.NOTIFY_REQUEST_V2),
            }:
                try:
                    replied = _send_notify_reply(
                        sock,
                        message,
                        controller_id=controller_id,
                        dump_json=dump_json,
                        services=services,
                    )
                except BAD_MESSAGE_ERRORS as exc:
                    log.warning("Ignoring a NOTIFY_REQUEST that cannot be answered: %s", exc)
                    continue
                if replied:
                    log.error("Controller NOTIFY_REQUEST subject is unsupported locally")
            elif msg_type == int(MessageType.EVENT_PORTAL_AUTH):
                try:
                    portal_sequence_id, portal_errcode = _handle_portal_auth_request(
                        sock,
                        message,
                        controller_id=controller_id,
                        dump_json=dump_json,
                        services=services,
                    )
                except BAD_MESSAGE_ERRORS as exc:
                    log.warning("Ignoring an EVENT_PORTAL_AUTH that cannot be answered: %s", exc)
                    continue
                if portal_errcode != CONFIG_OK:
                    log.error(
                        "Controller EVENT_PORTAL_AUTH failed locally: errcode=%d seq=%s",
                        portal_errcode,
                        portal_sequence_id,
                    )
            elif msg_type in {
                int(MessageType.FORGET_REQUEST),
                int(MessageType.FORGET_REQUEST_NO_RESET),
            }:
                response_type = _send_forget_response(
                    sock,
                    message,
                    controller_id=controller_id,
                    dump_json=dump_json,
                    services=services,
                )
                cleared = services.state_repository.clear()
                _reset_after_forget(msg_type, services)
                log.warning(
                    "Controller sent %s; replied with %s, cleared managed state=%s and ending session",
                    message_type_name(msg_type),
                    response_type.name,
                    cleared,
                )
                return AdoptionResult(managed_ready, controller_id, username, inform_answered)

    except (EOFError, ConnectionError, OSError) as exc:
        log.warning("ECSP TCP session ended: %s", exc)
        return AdoptionResult(managed_ready, controller_id, locals().get("username", ""), inform_answered)
    finally:
        CONTROLLER_LINK.ended()
        SESSION_SEQ.end(seq)
        try:
            sock.close()
        except OSError:
            pass
