"""Proactive ECSP discovery plus resilient adoption/reconnect supervision."""
from __future__ import annotations

import errno
import json
import logging
import socket
import time
from dataclasses import replace
from collections.abc import Callable
from typing import Any

from .adoption import BAD_MESSAGE_ERRORS, AuthenticationRejected, run_v2_adoption
from .device_account import move_account
from .contexts.lifecycle.application import ManagedSessionServices
from .adapters.inbound.ecsp.protocol import (
    MAX_DISCOVERY_PAYLOAD,
    MessageType,
    build_message,
    decode_frame,
    encode_frame,
    message_type_name,
    normalize_mac,
)
from .controller_info import fetch_controller_id, tls_context
from .identity import controller_setting
from .dhcp_controller import option_138_controllers
from .network_tools import BROADCAST_ADDRESS, lan_device, subnet_broadcasts
from .application.settings import AgentSettings
from .contexts.device.domain import DeviceProfile

log = logging.getLogger("open_omada.discovery")

# One Adopt click makes the controller send several PRE_ADOPT_REQUESTs within
# ~100 ms. They queue while the first attempt runs; without a hold-off each one
# starts another adoption with the same credentials.
PRE_ADOPT_HOLDOFF_SECONDS = 5.0


class PreAdoptDeduplicator:
    """Drop PRE_ADOPT_REQUEST retransmissions that follow a finished attempt."""

    def __init__(self, holdoff: float = PRE_ADOPT_HOLDOFF_SECONDS) -> None:
        self._holdoff = holdoff
        self._last_finished: float | None = None

    def is_duplicate(self, now: float) -> bool:
        return self._last_finished is not None and now - self._last_finished < self._holdoff

    def attempt_finished(self, now: float) -> None:
        self._last_finished = now


def build_discovery(
    seq: int,
    controller_id: str = "",
    destination_id: str = "",
    *,
    settings: AgentSettings,
    profile: DeviceProfile,
    managed_restart: bool = False,
) -> dict[str, Any]:
    info = dict(profile.device_info())
    if managed_restart:
        # On restart an already-adopted AP must not present itself as factory-new.
        # Controller uses this together with its persistent device record to
        # rebuild/refresh the device image before the manage TCP link returns.
        info["isFactory"] = False
    body = {
        "deviceInfo": info,
        "deviceMisc": profile.device_misc(),
        "controllerSetting": controller_setting(controller_id, destination_id),
    }
    return build_message(
        mac=settings.mac,
        msg_type=MessageType.DISCOVERY,
        body=body,
        version=settings.ecsp_version,
        ver_cap=settings.ecsp_ver_cap,
        seq=seq,
        dest=destination_id or controller_id or None,
        timestamp=int(time.time() * 1000),
    )


def _udp_fields(message: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Header, body and message type of a UDP frame; raises on wrong types."""
    header = message.get("header") or {}
    body = message.get("body") or {}
    if not isinstance(header, dict) or not isinstance(body, dict):
        raise ValueError("ECSP header or body is not an object")
    return header, body, int(header.get("type", -1))


def _adopt_port(body: dict[str, Any], default: int) -> int:
    port = int(body.get("adoptPort") or default)
    if not 1 <= port <= 65535:
        raise ValueError(f"adoptPort {port} is not a TCP port")
    return port


def _controller_id_from_api_info(services: Any, controller_host: str) -> str:
    """The controller ID from ``/api/info``, for a PRE_ADOPT without ``header.dest``."""
    log.warning(
        "PRE_ADOPT_REQUEST has no header.dest; asking %s for its controller ID at /api/info",
        controller_host,
    )
    return _api_info_id(services, controller_host)


# A reconnect that syncs but gets no INFORM_RESPONSE checks /api/info at most
# this often.
UNANSWERED_ID_CHECK_SECONDS = 60.0


def _api_info_id(services: Any, controller_host: str) -> str:
    settings = services.settings
    return fetch_controller_id(
        controller_host,
        context=tls_context(settings.tls_verify, settings.tls_ca_file),
        timeout=min(float(settings.tcp_timeout), 5.0),
    )


def log_inbound(
    message: dict[str, Any], addr: tuple[str, int], *, dump_json: bool = False
) -> None:
    header, _body, msg_type = _udp_fields(message)
    log.info(
        "RX %s type=%s seq=%s from %s:%s",
        message_type_name(msg_type),
        msg_type,
        header.get("seq"),
        addr[0],
        addr[1],
    )
    if dump_json:
        log.info("RX JSON %s", json.dumps(message, ensure_ascii=False, separators=(",", ":")))


def _retry_delay(services: ManagedSessionServices) -> float:
    return max(0.5, services.settings.reconnect_delay)


# A rejected Device Account does not fix itself in seconds: wait longer after
# each rejection in a row, up to this, so the controller log is not flooded.
AUTH_RETRY_MAX_SECONDS = 60.0


def _auth_retry_delay(services: ManagedSessionServices, rejections: int) -> float:
    base = _retry_delay(services)
    return min(max(base, AUTH_RETRY_MAX_SECONDS), base * 2 ** max(0, rejections - 1))


def _run_saved_managed_session(*, dump_tx: bool, services: ManagedSessionServices) -> bool:
    """Reconnect an already-adopted device.

    Returns False when several consecutive attempts die before initial sync.
    That pattern means the controller-side ECSP context/adopt-info is stale or
    missing, so hammering TCP/29814 cannot repair it.  The caller then falls
    back to a managed rediscovery cycle, which rehydrates the controller's
    device image/context without discarding our local non-secret state.
    """
    pre_sync_failures = 0
    auth_rejections = 0
    max_failures = max(1, int(services.settings.managed_reconnect_attempts))
    next_id_check_at = 0.0

    while True:
        state = services.state_repository.load()
        if state is None:
            return False

        log.warning(
            "Managed state found: reconnecting %s directly to %s:%d without a new Adopt click",
            state.mac,
            state.controller_host,
            state.manage_port,
        )
        delay = _retry_delay(services)
        try:
            result = run_v2_adoption(
                services=services,
                controller_host=state.controller_host,
                adopt_port=state.manage_port,
                controller_id=state.controller_id,
                dump_json=dump_tx,
                managed_reconnect=True,
                known_config_version=state.config_version,
                known_components=state.components,
            )
            auth_rejections = 0
            if result.reached_system_verify:
                pre_sync_failures = 0
                log.warning(
                    "Managed ECSP session ended after successful sync; reconnecting in %.1fs",
                    delay,
                )
                if not result.inform_answered and time.monotonic() >= next_id_check_at:
                    next_id_check_at = time.monotonic() + UNANSWERED_ID_CHECK_SECONDS
                    _follow_new_controller_id(state, services=services)
            else:
                pre_sync_failures += 1
                log.warning(
                    "Managed ECSP reconnect ended before initial sync (%d/%d)",
                    pre_sync_failures,
                    max_failures,
                )
        except AuthenticationRejected as exc:
            # Bad credentials are recoverable and should not throw away a good
            # controller/device mapping. Keep retrying the same managed path.
            pre_sync_failures = 0
            auth_rejections += 1
            delay = _auth_retry_delay(services, auth_rejections)
            log.error(
                "Device Account authentication rejected: %s Agent stays alive and will retry in %.1fs.",
                exc,
                delay,
            )
        except RuntimeError as exc:
            pre_sync_failures += 1
            log.error(
                "Managed reconnect was rejected by the controller (%d/%d): %s",
                pre_sync_failures,
                max_failures,
                exc,
            )
        except (EOFError, ConnectionError, OSError) as exc:
            pre_sync_failures += 1
            log.warning(
                "Managed reconnect transport failed before sync (%d/%d): %s",
                pre_sync_failures,
                max_failures,
                exc,
            )
        except BAD_MESSAGE_ERRORS as exc:
            # A garbled reply before the sync must not end the agent.
            pre_sync_failures += 1
            log.error(
                "Managed reconnect got a malformed message (%d/%d): %r",
                pre_sync_failures,
                max_failures,
                exc,
            )

        if pre_sync_failures >= max_failures:
            log.warning(
                "Direct managed reconnect failed %d times before initial sync; "
                "switching to managed rediscovery to rebuild controller-side ECSP state",
                pre_sync_failures,
            )
            return False

        time.sleep(delay)


def _follow_new_controller_id(state: Any, *, services: ManagedSessionServices) -> bool:
    """Move the saved state to the controller's current ID, if it changed.

    A controller installed on the same address has a new ID. If the AP was
    adopted with the old one, that controller closes every session right
    after the initial sync, before it answers an INFORM (Observed: 6.4.0.41,
    "deviceImage is missing"). The saved Device Account moves with the state,
    since that controller accepted it.
    """
    current_id = _api_info_id(services, state.controller_host)
    if not current_id or current_id == state.controller_id:
        return False
    log.warning(
        "Controller at %s now has ID %r, not the saved %r, and closed the session without "
        "answering; reconnecting with the new ID",
        state.controller_host,
        current_id,
        state.controller_id,
    )
    # Load the state again: the session may have saved a newer config
    # version, or cleared the state on a Forget, since ``state`` was read.
    fresh = services.state_repository.load()
    if fresh is None or fresh.controller_id != state.controller_id:
        return False
    move_account(services.settings.device_account_file, state.controller_id, current_id)
    services.state_repository.save(replace(fresh, controller_id=current_id))
    return True


def _discovery_hosts(saved_state: Any, dhcp_controllers: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Where to send DISCOVERY: always the broadcast address, as a real EAP does.

    Controllers named by DHCP option 138 also get each DISCOVERY by unicast,
    so a controller behind a router can find the AP. During managed
    rediscovery so does the controller that adopted the AP. The broadcast
    still goes out, so a controller whose address changed can find the AP
    again.
    """
    hosts = list(dhcp_controllers)
    if saved_state is not None and saved_state.controller_host:
        hosts.append(saved_state.controller_host)
    hosts.append(BROADCAST_ADDRESS)
    return tuple(dict.fromkeys(hosts))


class DiscoveryUnreachable(RuntimeError):
    """``--once`` could not send its discovery (no route to the controller)."""


def _send(
    sock: socket.socket,
    frame: bytes,
    target: tuple[str, int],
    broadcasts: Callable[[], tuple[str, ...]],
) -> list[str]:
    """Send one discovery frame; the addresses it went to.

    When 255.255.255.255 has no route (no default route, as on the fallback
    address), send to each local subnet broadcast instead, as an EAP on its
    fallback address is still found by a controller on that subnet.
    """
    host, port = target
    try:
        sock.sendto(frame, target)
        return [host]
    except OSError as exc:
        if host != BROADCAST_ADDRESS or exc.errno != errno.ENETUNREACH:
            raise
        sent: list[str] = []
        for subnet in broadcasts():
            try:
                sock.sendto(frame, (subnet, port))
                sent.append(subnet)
            except OSError:
                continue
        if not sent:
            raise
        return sent


def run(
    *,
    services: ManagedSessionServices,
    once: bool = False,
    dump_tx: bool = False,
    no_adopt: bool = False,
    force_discovery: bool = False,
) -> None:
    """Run discovery/adoption and managed sessions until stopped.

    A controller Forget clears local state mid-session; the agent then starts
    over as a factory device instead of exiting or advertising itself as
    still managed.
    """
    forgotten = False
    first = True
    while _run_cycle(
        services=services,
        once=once,
        dump_tx=dump_tx,
        no_adopt=no_adopt,
        force_discovery=(force_discovery and first) or forgotten,
    ):
        if once:
            return
        first = False
        forgotten = services.state_repository.load() is None
        if forgotten:
            log.warning(
                "Managed state was cleared (controller Forget); restarting discovery "
                "as a factory device"
            )
        else:
            time.sleep(_retry_delay(services))


def _run_cycle(
    *,
    services: ManagedSessionServices,
    once: bool = False,
    dump_tx: bool = False,
    no_adopt: bool = False,
    force_discovery: bool = False,
) -> bool:
    # Once initial sync has completed, only non-secret routing state is stored.
    # Normal restarts therefore skip discovery/adoption and reconnect directly
    # to the V2 manage port like an already-managed EAP.
    saved_state = services.state_repository.load()
    managed_recovery = False
    if not force_discovery and not no_adopt and not once and saved_state is not None:
        if _run_saved_managed_session(dump_tx=dump_tx, services=services):
            return True
        # The controller closed PRE_CONNECT before it could reply repeatedly.
        # Keep the state file and re-advertise the same adopted MAC/site over
        # UDP so manager-core can reconstruct its device image/context.
        saved_state = services.state_repository.load()
        if saved_state is None:
            # Forget cleared the state during the session: not a failed
            # reconnect, so let run() restart as a factory device.
            return True
        managed_recovery = True

    port = services.settings.discovery_port
    dhcp_controllers = option_138_controllers()
    targets = [
        (host, port)
        for host in _discovery_hosts(saved_state if managed_recovery else None, dhcp_controllers)
    ]
    settings = services.settings

    def lan_broadcasts() -> tuple[str, ...]:
        interface = getattr(settings, "openwrt_lan_interface", "") or "lan"
        bridge = getattr(settings, "openwrt_lan_bridge", "") or "br-lan"
        return subnet_broadcasts(lan_device(interface, bridge))

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("0.0.0.0", services.settings.local_discovery_port))
    sock.settimeout(0.5)
    local = sock.getsockname()
    log.info(
        "UDP socket bound at %s:%s; discovery to %s",
        local[0],
        local[1],
        ", ".join(f"{host}:{p}" for host, p in targets),
    )

    seq = 1
    next_send = 0.0
    deadline: float | None = None
    pre_adopt_dedup = PreAdoptDeduplicator()
    next_managed_probe_at = (
        time.monotonic() + 1.5 if managed_recovery else float("inf")
    )
    controller_id = (saved_state.controller_id if managed_recovery and saved_state else services.settings.controller_id)
    destination_id = (
        saved_state.site_id
        if managed_recovery and saved_state and saved_state.site_id
        else services.settings.site_id or services.settings.destination_controller_id or controller_id
    )
    if managed_recovery:
        log.warning(
            "Managed rediscovery active for %s: advertising isFactory=false to %s "
            "and waiting for controller re-link/PRE_ADOPT",
            saved_state.mac if saved_state else services.settings.mac,
            ", ".join(host for host, _ in targets),
        )
    if services.settings.site_id or (managed_recovery and saved_state and saved_state.site_id):
        log.info(
            "Site-scoped discovery enabled: siteId=%s controllerId=%s",
            destination_id,
            controller_id or "<empty>",
        )

    try:
        while True:
            now = time.monotonic()
            if now >= next_send:
                # A DHCP lease can arrive or change while the agent waits.
                current = option_138_controllers()
                if current != dhcp_controllers:
                    dhcp_controllers = current
                    targets = [
                        (host, port)
                        for host in _discovery_hosts(saved_state if managed_recovery else None, dhcp_controllers)
                    ]
                    log.info(
                        "DHCP option 138 names controller(s) %s; discovery to %s",
                        ", ".join(dhcp_controllers) or "<none>",
                        ", ".join(f"{host}:{p}" for host, p in targets),
                    )
                message = build_discovery(
                    seq,
                    controller_id,
                    destination_id,
                    settings=services.settings,
                    profile=services.device_profile,
                    managed_restart=managed_recovery,
                )
                frame = encode_frame(message)
                payload_len = len(frame) - 4
                if payload_len > MAX_DISCOVERY_PAYLOAD:
                    raise RuntimeError(
                        f"discovery JSON is {payload_len} bytes; controller maximum is {MAX_DISCOVERY_PAYLOAD}"
                    )
                sent = 0
                for target in targets:
                    try:
                        sent_to = _send(sock, frame, target, lan_broadcasts)
                    except OSError as exc:
                        if once:
                            raise DiscoveryUnreachable(
                                f"discovery to {target[0]}:{target[1]} failed: {exc}"
                            ) from exc
                        # No route yet (DHCP, link or address change): retry later.
                        log.warning(
                            "Discovery to %s:%d failed: %s; retrying in %.0fs",
                            target[0],
                            target[1],
                            exc,
                            services.settings.discovery_interval,
                        )
                        continue
                    sent += 1
                    for host in sent_to:
                        log.info(
                            "TX DISCOVERY type=1 seq=%d mac=%s bytes=%d -> %s:%d",
                            seq,
                            normalize_mac(services.settings.mac),
                            len(frame),
                            host,
                            target[1],
                        )
                if not sent:
                    next_send = now + services.settings.discovery_interval
                    continue
                if dump_tx:
                    log.info("TX JSON %s", frame[4:].decode("utf-8"))
                seq = 1 if seq >= 0x7FFFFFFF else seq + 1
                next_send = now + services.settings.discovery_interval
                deadline = time.monotonic() + 2.0 if once else None

            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                if once and deadline is not None and time.monotonic() >= deadline:
                    return False
                # A managed discovery may be enough for Controller to rebuild
                # its device image/context without sending PRE_ADOPT. Periodically
                # probe the managed TCP path again, but far less aggressively
                # than the old three-second infinite reconnect loop.
                if managed_recovery and saved_state and time.monotonic() >= next_managed_probe_at:
                    # Only probe occasionally. The UDP rediscovery itself is the
                    # repair mechanism; repeated rapid TCP attempts just recreate
                    # the "adopt info is null" loop seen in server.log.
                    next_managed_probe_at = time.monotonic() + max(10.0, services.settings.discovery_interval * 2)
                    try:
                        log.info(
                            "Managed rediscovery probe: retrying TCP/%d after refreshing UDP discovery state",
                            saved_state.manage_port,
                        )
                        result = run_v2_adoption(
                services=services,
                            controller_host=saved_state.controller_host,
                            adopt_port=saved_state.manage_port,
                            controller_id=saved_state.controller_id,
                            dump_json=dump_tx,
                            managed_reconnect=True,
                            known_config_version=saved_state.config_version,
                            known_components=saved_state.components,
                        )
                        if result.reached_system_verify:
                            _run_saved_managed_session(dump_tx=dump_tx, services=services)
                            return True
                    except AuthenticationRejected as exc:
                        log.error(
                            "Managed rediscovery authentication rejected: %s; continuing discovery",
                            exc,
                        )
                    except (EOFError, OSError, *BAD_MESSAGE_ERRORS) as exc:
                        log.info(
                            "Controller has not rebuilt managed context yet (%s); continuing UDP rediscovery",
                            exc,
                        )
                continue

            # Any host can send a datagram to this socket, so a frame with the
            # wrong JSON types is dropped here, like one that does not decode.
            try:
                msg = decode_frame(data)
                header, body, msg_type = _udp_fields(msg)
            except Exception as exc:
                log.warning("RX undecodable UDP datagram from %s: %s; hex=%s", addr, exc, data.hex())
                continue
            log_inbound(msg, addr, dump_json=dump_tx)

            is_pre_adopt = msg_type == int(MessageType.PRE_ADOPT_REQUEST)
            learned_id = header.get("dest")
            pre_adopt_has_id = False
            if isinstance(learned_id, str) and learned_id:
                # A 24-character destination is a Site ID in Controller 6.2.
                # Do not overwrite the logical controller ID with a Site ID.
                if len(learned_id) == 24:
                    destination_id = learned_id
                elif is_pre_adopt:
                    # The controller that sends PRE_ADOPT is the one adopting
                    # the AP, so its ID wins over a saved or configured one.
                    pre_adopt_has_id = True
                    if controller_id and learned_id != controller_id:
                        log.warning(
                            "PRE_ADOPT_REQUEST is from controller %r, not %r; adopting with the new ID",
                            learned_id,
                            controller_id,
                        )
                    if destination_id == controller_id:
                        destination_id = learned_id
                    controller_id = learned_id
                elif not controller_id:
                    controller_id = learned_id

            if not is_pre_adopt:
                continue

            try:
                adopt_port = _adopt_port(body, services.settings.manage_port)
            except (TypeError, ValueError, OverflowError) as exc:
                log.warning("Ignoring PRE_ADOPT_REQUEST from %s: %s", addr, exc)
                continue

            if pre_adopt_dedup.is_duplicate(time.monotonic()):
                log.info("Ignoring duplicate PRE_ADOPT_REQUEST retransmission")
                continue

            log.warning(
                "PRE_ADOPT_REQUEST received: adoptPort=%d controllerId=%r. Discovery stage is proven.",
                adopt_port,
                controller_id,
            )
            if managed_recovery:
                log.warning(
                    "Controller requested PRE_ADOPT during managed rediscovery; "
                    "recovering automatically with the existing Device Account credentials"
                )
            if no_adopt:
                log.warning("--no-adopt set; not opening the TCP adoption channel. Exiting.")
                return False
            # The controller is whoever answered the broadcast.
            controller_host = addr[0]
            if not controller_id:
                controller_id = _controller_id_from_api_info(services, controller_host)
            elif managed_recovery and not pre_adopt_has_id:
                # The saved ID belongs to the controller that adopted the AP
                # before. Another controller may now be adopting it (a new
                # install on the same address), so ask this one for its ID.
                api_id = _controller_id_from_api_info(services, controller_host)
                if api_id and api_id != controller_id:
                    log.warning(
                        "PRE_ADOPT_REQUEST is from controller %r, not %r; adopting with the new ID",
                        api_id,
                        controller_id,
                    )
                    if destination_id == controller_id:
                        destination_id = api_id
                    controller_id = api_id

            # Keep UDP discovery alive across a rejected Device Account attempt.
            # A new discovery frame can make the controller retry PRE_ADOPT on
            # the same process/NAT mapping after the credentials are corrected.
            try:
                run_v2_adoption(
                    services=services,
                    controller_host=controller_host,
                    adopt_port=adopt_port,
                    controller_id=controller_id,
                    dump_json=dump_tx,
                )
            except AuthenticationRejected as exc:
                pre_adopt_dedup.attempt_finished(time.monotonic())
                log.error(
                    "Device Account authentication rejected: %s Keeping discovery alive for another controller retry.",
                    exc,
                )
                next_send = 0.0
                continue
            except RuntimeError as exc:
                pre_adopt_dedup.attempt_finished(time.monotonic())
                log.error(
                    "Adoption attempt was rejected: %s Keeping discovery alive instead of exiting.",
                    exc,
                )
                next_send = 0.0
                continue
            except (EOFError, ConnectionError, OSError) as exc:
                # The controller answered on UDP but the TCP connect or the
                # TLS handshake failed (port closed, controller restarting).
                pre_adopt_dedup.attempt_finished(time.monotonic())
                log.error(
                    "Could not open the adoption connection to %s:%d: %s Keeping discovery alive.",
                    controller_host,
                    adopt_port,
                    exc,
                )
                next_send = 0.0
                continue
            except BAD_MESSAGE_ERRORS as exc:
                # Any host can send PRE_ADOPT and then a garbled reply.
                pre_adopt_dedup.attempt_finished(time.monotonic())
                log.error(
                    "Malformed message from %s:%d during adoption: %r Keeping discovery alive.",
                    controller_host,
                    adopt_port,
                    exc,
                )
                next_send = 0.0
                continue
            pre_adopt_dedup.attempt_finished(time.monotonic())

            # run_v2_adoption normally remains here for the lifetime of the
            # manage connection. If it returns after successful sync, state now
            # exists and subsequent connections can bypass manual adoption.
            if services.state_repository.load() is not None:
                break
            next_send = 0.0
    finally:
        sock.close()

    _run_saved_managed_session(dump_tx=dump_tx, services=services)
    return True
