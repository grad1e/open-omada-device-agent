"""Per-client rate limits (SET key ``clientRateConfig``) in an nftables table.

The controller sends two kinds of message (Observed: lab, 6.3.0.112):

- ``action`` 1 with every limited client, on a full config sync. A full
  sync with no limited client leaves the key out, so the adapter treats it
  as an empty full list.
- ``action`` 0 with only the client that changed, when a client's Rate
  Limit is set or turned off. ``down`` and ``up`` 0 mean no limit.

So the agent keeps the whole list, merges each change into it, and saves it.
A reconnect does not send the list again, and a reboot empties the kernel
table, so the saved list is loaded again at start.

``down`` and ``up`` are in Kbps (Validated: lab, a phone limited to 2048 down
and 1024 up measured 2 and 1 Mbps).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path

from ....contexts.clients.domain import ClientRateConfig
from ....shared.domain import MacAddress
from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script

log = logging.getLogger("open_omada.openwrt.client_rates")

NFT_CLIENT_RATE_TABLE = "openomada_client_rates"
FULL_LIST = 1

# MAC -> (down, up) in Kbps; 0 is no limit in that direction.
Limits = dict[str, tuple[int, int]]


def build_client_rate_limit_nftables_rules(limits: Mapping[str, tuple[int, int]]) -> str:
    """Per-client limits on every bridge, matched by MAC only.

    Upload is counted where a frame enters a bridge (prerouting), download
    where it leaves one (postrouting). Both hooks also see traffic to and
    from the AP itself, so clients on a routed guest bridge are limited too.
    A forward hook would miss those. Interface matches are left out: in a
    bridge table ``iifname`` is the port (``phy1-ap0``), not the bridge, and
    ``meta ibrname`` needs kmod-nft-bridge, which OpenWrt does not install
    (Observed: OpenWrt 25.12).
    """
    up: list[str] = []
    down: list[str] = []
    for mac, (down_kbps, up_kbps) in sorted(limits.items()):
        if up_kbps > 0:
            up.append(
                f"    ether saddr {mac} limit rate over {_kbps_to_bytes_per_second(up_kbps)} bytes/second drop"
            )
        if down_kbps > 0:
            down.append(
                f"    ether daddr {mac} limit rate over {_kbps_to_bytes_per_second(down_kbps)} bytes/second drop"
            )
    lines = [
        f"table bridge {NFT_CLIENT_RATE_TABLE} {{",
        "  chain upload {",
        "    type filter hook prerouting priority -299; policy accept;",
        *up,
        "  }",
        "  chain download {",
        "    type filter hook postrouting priority -299; policy accept;",
        *down,
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def merge_limits(current: Mapping[str, tuple[int, int]], config: ClientRateConfig) -> Limits:
    """The list after ``config``: replaced on a full list, merged otherwise."""
    merged: Limits = {} if config.action == FULL_LIST else dict(current)
    for item in config.limits:
        mac = MacAddress(item.mac).value
        down, up = max(0, item.down or 0), max(0, item.up or 0)
        if down or up:
            merged[mac] = (down, up)
        else:
            merged.pop(mac, None)
    return merged


def _kbps_to_bytes_per_second(kbps: int) -> int:
    return max(1, int(kbps) * 1000 // 8)


class ClientRateLimits:
    """The saved per-client limits and the nftables table that enforces them."""

    def __init__(self, state_file: Path | str, runner: CommandRunner | None = None) -> None:
        self._state_file = Path(state_file)
        self._runner = runner or SubprocessRunner()
        self._limits: Limits = self._read()

    @property
    def limits(self) -> Limits:
        return dict(self._limits)

    def apply(self, config: ClientRateConfig) -> tuple[bool, bool, str]:
        """Merge ``config`` and load the table: (applied, changed, error)."""
        merged = merge_limits(self._limits, config)
        if not merged and not self._limits:
            # Nothing before or after: leave nft alone (every full sync).
            return True, False, ""
        error = self._load(merged)
        if error:
            return False, False, error
        changed = merged != self._limits
        self._limits = merged
        try:
            self._write(merged)
        except OSError as exc:
            # Applied now; only a restart would forget it.
            log.warning("Could not save client rate limits to %s: %s", self._state_file, exc)
        return True, changed, ""

    def restore(self) -> None:
        """Load the saved limits again after a restart or reboot."""
        if not self._limits:
            return
        error = self._load(self._limits)
        if error:
            log.warning("Could not restore %d client rate limit(s): %s", len(self._limits), error)
        else:
            log.info("Restored %d client rate limit(s)", len(self._limits))

    def _load(self, limits: Mapping[str, tuple[int, int]]) -> str:
        result = self._runner.run(
            ["nft", "-f", "-"],
            input_text=replace_table_script(
                "bridge", NFT_CLIENT_RATE_TABLE, build_client_rate_limit_nftables_rules(limits)
            ),
        )
        if result.returncode != 0:
            return (result.stderr or result.stdout or "nft client rate load failed").strip()
        return ""

    def _read(self) -> Limits:
        try:
            data = json.loads(self._state_file.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable client rate limits %s: %s", self._state_file, exc)
            return {}
        limits: Limits = {}
        if not isinstance(data, dict):
            return limits
        for mac, value in data.items():
            try:
                mac = MacAddress(mac).value
                down, up = (int(v) for v in value)
            except (TypeError, ValueError):
                continue
            if down > 0 or up > 0:
                limits[mac] = (max(0, down), max(0, up))
        return limits

    def _write(self, limits: Mapping[str, tuple[int, int]]) -> None:
        tmp = self._state_file.with_name(self._state_file.name + ".tmp")
        tmp.write_text(json.dumps({mac: list(value) for mac, value in sorted(limits.items())}))
        tmp.replace(self._state_file)
