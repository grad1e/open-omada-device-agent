"""Persist only non-secret state needed to reconnect an adopted ECSP device."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..domain import ManagedState

from ....shared.domain import MacAddress
from ....util.atomic_file import write_text_atomic

log = logging.getLogger("open_omada.state")
STATE_VERSION = 1


def _path(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser()


def load_state(
    path: str | os.PathLike[str],
    *,
    expected_mac: str,
) -> ManagedState | None:
    state_path = _path(path)
    try:
        raw: Any = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as exc:
        log.warning("Ignoring unreadable managed-state file %s: %s", state_path, exc)
        return None

    if not isinstance(raw, dict):
        log.warning("Ignoring invalid managed-state file %s: root is not an object", state_path)
        return None

    try:
        state = ManagedState(
            version=int(raw.get("version", 0)),
            mac=MacAddress(str(raw["mac"])).value,
            controller_host=str(raw["controller_host"]),
            controller_id=str(raw["controller_id"]),
            manage_port=int(raw["manage_port"]),
            site_id=str(raw.get("site_id") or ""),
            username=str(raw.get("username") or ""),
            config_version=(
                int(raw["config_version"])
                if raw.get("config_version") is not None
                else None
            ),
            sequence_id=(
                int(raw["sequence_id"])
                if raw.get("sequence_id") is not None
                else None
            ),
            updated_at=int(raw.get("updated_at") or 0),
            components=tuple(str(item) for item in raw.get("components") or ()),
            portal_http_port=_port(raw.get("portal_http_port")),
            portal_https_port=_port(raw.get("portal_https_port")),
            inform_interval=inform_interval_map(raw.get("inform_interval")),
            device_report=str(raw["device_report"]) if isinstance(raw.get("device_report"), str) else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        log.warning("Ignoring invalid managed-state file %s: %s", state_path, exc)
        return None

    if state.version != STATE_VERSION:
        log.warning(
            "Ignoring managed-state file %s with unsupported version %s",
            state_path,
            state.version,
        )
        return None
    expected_mac = MacAddress(expected_mac).value
    if state.mac != expected_mac:
        log.info(
            "Ignoring managed-state file %s because it belongs to MAC %s, not %s",
            state_path,
            state.mac,
            expected_mac,
        )
        return None
    if not state.controller_id or not (1 <= state.manage_port <= 65535):
        log.warning("Ignoring incomplete managed-state file %s", state_path)
        return None
    return state


def _port(raw: Any) -> int | None:
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def inform_interval_map(raw: Any) -> dict[str, int] | None:
    """The usable entries of an ``informInterval`` map, or None."""
    if not isinstance(raw, dict):
        return None
    steps = {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and value > 0
    }
    return steps or None


def clear_state(path: str | os.PathLike[str]) -> bool:
    state_path = _path(path)
    try:
        state_path.unlink()
        return True
    except FileNotFoundError:
        return False


class JsonSessionStateRepository:
    """JSON-file implementation of the lifecycle persistence port."""

    def __init__(self, path: str | os.PathLike[str], *, device_mac: str) -> None:
        self._path = path
        self._device_mac = MacAddress(device_mac).value

    def load(self) -> ManagedState | None:
        state = load_state(
            self._path,
            expected_mac=self._device_mac,
        )
        if state is None:
            return None
        if state.mac != self._device_mac:
            return None
        return state

    def save(self, state: ManagedState) -> ManagedState:
        if state.mac != self._device_mac:
            raise ValueError("managed state identity does not match repository identity")
        state_path = Path(self._path).expanduser()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            state_path,
            json.dumps(asdict(state), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )
        return state

    def clear(self) -> bool:
        return clear_state(self._path)
