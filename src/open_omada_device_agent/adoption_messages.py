"""ECSP message bodies the agent builds during adoption and the managed session."""
from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, Callable

from .adapters.inbound.ecsp.mappers.configuration import KNOWN_COMMON_KEYS
from .application.commands import ApplyDeviceConfigurationCommand
from .contexts.device.domain import DeviceProfile
from .contexts.lifecycle.application import ManagedSessionServices
from .identity import controller_setting
from .inform_interval import send_everything


CONFIG_OK = 0
CONFIG_ERROR = 1


def _preconnect_body(controller_id: str, *, profile: DeviceProfile, managed_reconnect: bool = False) -> dict[str, Any]:
    # Controller 6.2's V2 PRE_CONNECT parser explicitly classifies rebuild=1
    # as an already-managed reconnect. rebuild=0 + controllerSetting is the
    # pre-link/adoption path; using that shape after a restart makes
    # manager-core look for transient adopt state and the server closes the
    # manage socket when none exists.
    info = dict(profile.device_info())
    if managed_reconnect:
        info["isFactory"] = False

    return {
        "needUsername": True,
        "rebuild": 1 if managed_reconnect else 0,
        "secureCap": 0,
        "deviceInfo": info,
        "deviceMisc": profile.device_misc(),
        # rebuild=1 wins the mode classification. Keeping controllerSetting on
        # reconnect also lets manager-core reconstruct controller routing if a
        # MAC -> Omadac mapping is temporarily absent.
        "controllerSetting": controller_setting(controller_id),
    }


def _device_negotiation_body(
    controller_id: str, *, profile: DeviceProfile, config_version: int = 0
) -> dict[str, Any]:
    """Build the minimal AP V2 adoption response accepted by manager-core.

    ``devCap`` and ``components_v2`` must be objects, not null.  More
    importantly, ``components_v2`` must contain at least one controller-known
    component: an empty map is accepted on the wire but manager-core later
    marks the rebuilt component image invalid/incompatible.

    ``configVersion`` must also be present or the adoption handler stops before
    SYSTEM_NEGOTIATION. Initial adoption reports 0 to request a full sync, while
    managed reconnects report the last persisted version so Controller does not
    unnecessarily provision the same full configuration again.
    """
    adopt_info = dict(profile.device_info())
    # These are discovery-only fields.  ApAdoptDeviceInfoV2 stores unknown
    # members, but omitting them makes the negotiation payload match its DTO.
    adopt_info.pop("ip", None)
    adopt_info.pop("isFactory", None)

    body = {
        "configVersion": int(config_version),
        "devCap": dict(profile.dev_cap()),
        "deviceInfo": adopt_info,
        "controllerSetting": {"controllerId": controller_id},
        "components": {},
        "components_v2": dict(profile.components_v2()),
        "channelInfo": list(profile.channel_info()),
        "radioCap": list(profile.radio_cap()),
        "deviceMisc": profile.device_misc(),
    }
    # ReportedLanSetting: lets the controller start from the AP's real address
    # instead of its own default (DHCP).
    lan_setting = getattr(profile, "lan_setting", None)
    report = lan_setting() if callable(lan_setting) else None
    if report:
        body["lanSetting"] = report
    return body


def _project_inform_body(
    *,
    services: ManagedSessionServices,
    need_reply: bool,
    started_at: float,
    take: Callable[[str], bool] = send_everything,
) -> dict[str, Any]:
    """Production inform path: lifecycle supplies time, projection owns shape."""
    return services.inform.build(
        need_reply=need_reply,
        uptime=max(0, int(time.monotonic() - started_at)),
        take=take,
    )


def _set_response_body(
    request: dict[str, Any],
    *,
    current_config_version: int | None = None,
    errcode: int = CONFIG_OK,
    failed_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build the ECSP V2 BaseConfigResponse for a SET_REQUEST.

    Controller uses two valid versioning forms in ``BaseConfigBody``:

    * ``configVersion`` for a full/absolute configuration;
    * ``configVersionInc`` for an incremental setting change.

    One-off commands (``rogueApScan``) carry neither and keep the current
    version.

    The latter is what Controller 6.2 sends for small live changes such as the
    AP locate LED.  The request does not contain the resulting absolute version,
    so the device derives it from the version it has already applied.
    """
    body = request.get("body") or {}
    if not isinstance(body, dict):
        raise RuntimeError("SET_REQUEST body is not an object")

    sequence_id = body.get("sequenceId")
    if sequence_id is None:
        raise RuntimeError(
            "SET_REQUEST is missing sequenceId; refusing to ACK an uncorrelated config"
        )

    absolute_version = body.get("configVersion")
    version_inc = body.get("configVersionInc")

    if absolute_version is not None:
        try:
            applied_version = int(absolute_version)
        except (TypeError, ValueError):
            if errcode == CONFIG_OK or current_config_version is None:
                raise RuntimeError(f"SET_REQUEST has a bad configVersion={absolute_version!r}") from None
            # A failed SET keeps the current version, so the bad value does
            # not matter for the reply.
            applied_version = int(current_config_version)
    elif version_inc is not None:
        if current_config_version is None and errcode != CONFIG_OK:
            # A failed SET never moves the version. With none known, report 0
            # so the controller sees a mismatch and sends a full sync.
            applied_version = 0
        elif current_config_version is None:
            raise RuntimeError(
                "SET_REQUEST uses configVersionInc but the local config version is unknown"
            )
        else:
            increment = int(version_inc)
            if increment < 0:
                raise RuntimeError(
                    f"SET_REQUEST has invalid negative configVersionInc={increment}"
                )
            applied_version = int(current_config_version) + increment
    elif current_config_version is not None:
        # One-off commands such as ``rogueApScan`` carry no version: they
        # leave the configuration version unchanged.
        applied_version = int(current_config_version)
    else:
        raise RuntimeError(
            "SET_REQUEST has neither configVersion nor configVersionInc"
        )

    response_version = (
        int(current_config_version)
        if errcode != CONFIG_OK and current_config_version is not None
        else applied_version
    )

    response: dict[str, Any] = {
        "sequenceId": int(sequence_id),
        "errcode": int(errcode),
        "configVersion": response_version,
    }
    response.update(_section_results(body, errcode=int(errcode), failed_keys=failed_keys))
    return response


# Sections whose reply lists each item id, as the request does.
_ITEM_LISTS = {
    "acl": "acls",
    "ipGroup": "ipGroups",
    "ipPortGroup": "ipPortGroups",
    "ipv6Group": "ipv6Groups",
    "ipv6PortGroup": "ipv6PortGroups",
    "ppskV3": "ppsks",
    "urlFiltering": "rules",
}

_SET_META_KEYS = frozenset({"sequenceId", "configVersion", "configVersionInc"})


def _section_results(
    body: dict[str, Any], *, errcode: int, failed_keys: tuple[str, ...] = ()
) -> dict[str, Any]:
    """One ``{"errCode": n}`` per config section of the SET, as an EAP replies.

    An EAP225 lists each section it was sent, and for an SSID section each
    SSID id too: ``{"ssid_2G": {"ssid": [{"id": 5, "errCode": 0}],
    "errCode": 0}}`` (Observed: lab controller log, 2026-12-09). With the
    ``uiConfigSync`` component the controller marks each listed section as
    applied or failed. A section gets the SET's own result, except when the
    SET failed only because of ``failed_keys`` (keys the agent does not
    support): then the other sections were applied and get 0.
    """
    failed = set(failed_keys)
    results: dict[str, Any] = {}
    for key, value in body.items():
        if key.startswith("limits_") and isinstance(value, list):
            # SSID rate limits come as a list. An EAP650 answers with each
            # entry's id and limitType (Observed: home, rebuild result).
            limit_err = errcode if not failed or key in failed else CONFIG_OK
            results[key] = {
                "settings": [
                    {"id": item["id"], "limitType": item.get("limitType", 0), "errCode": limit_err}
                    for item in value
                    if isinstance(item, dict) and "id" in item
                ],
                "errCode": limit_err,
            }
            continue
        if key in _SET_META_KEYS or not isinstance(value, dict):
            continue
        section_err = errcode if not failed or key in failed else CONFIG_OK
        section: dict[str, Any] = {"errCode": section_err}
        ssids = value.get("ssid")
        if key.startswith("ssid_") and isinstance(ssids, list):
            section["ssid"] = [
                {"id": item["id"], "errCode": section_err}
                for item in ssids
                if isinstance(item, dict) and "id" in item
            ]
        list_key = _ITEM_LISTS.get(key)
        items = value.get(list_key) if list_key else None
        if isinstance(items, list):
            # EAP225 5.3.2 answers ``acl`` with each rule id (Observed: lab).
            section[list_key] = [
                {"id": item["id"], "errCode": section_err}
                for item in items
                if isinstance(item, dict) and "id" in item
            ]
        results[key] = section
    return results


# Keys of a REBUILD_RESPONSE that get no result of their own.
_REBUILD_META_KEYS = frozenset({"configVersion", "errorCode", "errCode", "reset", "resetConfig"})


def rebuild_result_body(
    body: Mapping[str, Any], *, errcode: int, failed_keys: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The ``cfgResults.setResults`` entry for a REBUILD_RESPONSE config.

    After a rebuild with config, an EAP650 sent in its next INFORM an entry
    with ``errcode`` and one ``{"errCode": n}`` per key of the reply, but no
    ``sequenceId`` or ``configVersion`` (Observed: home EAP650, 6.3.0.112,
    2026-12-12). Without it the controller marks every feature as failed
    with "Device response timed out" 10 minutes later (Observed: home Jio).
    """
    config = {key: value for key, value in body.items() if key not in _REBUILD_META_KEYS}
    return {"errcode": int(errcode), **_section_results(config, errcode=int(errcode), failed_keys=failed_keys)}


def _get_response_body(
    request: dict[str, Any],
    *,
    errcode: int = CONFIG_ERROR,
    handlers: Mapping[str, Callable[[Any], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Answer a GET; keys with a handler get its result, any other key fails it.

    Observed (lab EAP225): ``{"pktCapStatus": {"getStatus": 1}}`` is answered
    ``{"sequenceId", "errcode": 0, "pktCapStatus": {"status": 1}}``.
    """
    body = request.get("body") or {}
    if not isinstance(body, dict):
        raise RuntimeError("GET_REQUEST body is not an object")
    sequence_id = body.get("sequenceId")
    if sequence_id is None:
        raise RuntimeError("GET_REQUEST is missing sequenceId")
    request_keys = tuple(sorted(key for key in body if key != "sequenceId"))
    handlers = handlers or {}
    if request_keys and all(key in handlers for key in request_keys):
        answered: dict[str, Any] = {"sequenceId": int(sequence_id), "errcode": CONFIG_OK}
        for key in request_keys:
            answered[key] = handlers[key](body[key])
        return answered
    response: dict[str, Any] = {
        "sequenceId": int(sequence_id),
        "errcode": int(errcode),
    }
    if request_keys:
        response["unsupportedKeys"] = list(request_keys)
    return response


def _notify_reply_body(
    request: dict[str, Any],
    *,
    errcode: int = CONFIG_ERROR,
    result: object | None = None,
) -> dict[str, Any]:
    body = request.get("body") or {}
    if not isinstance(body, dict):
        raise RuntimeError("NOTIFY_REQUEST body is not an object")
    reply: dict[str, Any] = {"err": int(errcode)}
    if body.get("nid") is not None:
        reply["nid"] = int(body["nid"])
    if body.get("sub") is not None:
        reply["sub"] = int(body["sub"])
    if result is not None:
        reply["rst"] = result
    elif errcode != CONFIG_OK:
        reply["rst"] = {"error": "unsupported notify request"}
    return reply


def _describe_config_update(update: ApplyDeviceConfigurationCommand) -> str:
    parts = [
        f"sequenceId={update.sequence_id}",
        f"configVersion={update.config_version}",
        f"configVersionInc={update.config_version_inc}",
    ]
    if update.radios:
        bands = ",".join(sorted(radio.band.value for radio in update.radios))
        parts.append(f"radios={len(update.radios)}[{bands}]")
    if update.wlans:
        bands = ",".join(sorted(wlan.band.value for wlan in update.wlans))
        parts.append(f"wlans={len(update.wlans)}[{bands}]")
    if update.management_vlan is not None:
        parts.append(
            "managementVlan="
            f"{'on' if update.management_vlan.enabled else 'off'}:"
            f"{update.management_vlan.vlan_id}"
        )
    if update.led is not None:
        parts.append(
            "led="
            f"enable:{update.led.enabled if update.led.enabled is not None else 'unset'},"
            f"locate:{update.led.locate if update.led.locate is not None else 'unset'}"
        )
    if update.wifi_control_led is not None:
        parts.append("wifiControlLed=present")
    if update.portal_free_policy is not None:
        parts.append(
            "portalFreePolicy="
            f"l2:{len(update.portal_free_policy.layer2_rules)},"
            f"url:{len(update.portal_free_policy.url_rules)}"
        )
    if update.portal_configs:
        parts.append(f"portalConfigList={len(update.portal_configs)}")
    if update.client_configs:
        parts.append(f"clientConfig={len(update.client_configs)}")
    if update.client_operations:
        ops = ",".join(
            "unknown" if operation.operation is None else str(operation.operation)
            for operation in update.client_operations
        )
        parts.append(f"clientOperation={len(update.client_operations)}[{ops}]")
    if update.client_rate_config is not None:
        parts.append(
            "clientRateConfig="
            f"action:{update.client_rate_config.action},"
            f"limits:{len(update.client_rate_config.limits)}"
        )
    if update.time_zone is not None:
        parts.append(
            f"timeZone=UTC{update.time_zone.utc_offset_minutes:+d}min dst={update.raw_body.get('dst')}"
        )
    config_keys = sorted(key for key in update.raw_body if key not in KNOWN_COMMON_KEYS)
    if config_keys:
        parts.append(f"keys={','.join(config_keys)}")
    if update.passive_keys:
        parts.append(f"passive={','.join(update.passive_keys)}")
    if update.ack_only_keys:
        parts.append(f"ackOnly={','.join(update.ack_only_keys)}")
    if update.unhandled_keys:
        parts.append(f"unhandled={','.join(update.unhandled_keys)}")
    return " ".join(parts)


def _portal_auth_response_body(*, errcode: int = CONFIG_OK) -> dict[str, Any]:
    return {"err": int(errcode)}
