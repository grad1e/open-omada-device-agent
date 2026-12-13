"""Reset to factory state after a controller Forget, as an EAP does.

A Forget sends ``FORGET_REQUEST`` (the resetting kind). An EAP225 then reset
itself and rebooted. It came back on DHCP, broadcast discovery with
``isFactory`` true, and started open SSIDs named ``Omada_2.4GHz_<...>`` and
``Omada_5GHz_<...>`` (Observed: lab, Controller 6.3.0.112, EAP225 5.3.2,
2026-12-12 and 2026-12-13).

The agent does the same in four steps:

1. It applies a factory SET body through the normal SET path. The body is a
   full sync with one open SSID per band, so every SSID the controller made
   is removed, with its PPSK, portal, VLAN, schedule and MAC filter settings.
2. It puts the LAN back to DHCP with the EAP's fallback address
   192.168.0.254/24, turns the management VLAN off, and turns off OpenWrt's
   DHCP server on the LAN (an EAP never hands out addresses). This is written to
   UCI without the IP Settings rollback: there is no controller left to
   confirm against, and the reboot applies it.
3. It deletes the files that keep controller settings across restarts (ACL,
   URL filter, client blocks, PPSK, rate limits, Wi-Fi country, the Device
   Account). The wireless state file stays, because it now lists the factory
   SSIDs.
4. It reboots, which drops the rules the agent loaded at run time.

It also puts each radio back to defaults: on, Auto channel from every
channel, the band's default width and full power (Inferred: an EAP resets its
radios too; the widths are OpenWrt's defaults for the band).

It keeps what Rule 5 keeps: the OpenWrt root password, SSH, the agent and its
``.env``, and the radios' country.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ....contexts.networking.domain import LanIpSetting, ManagementVlan
from ....contexts.wireless.domain import RadioBand
from .command_runner import CommandRunner, SubprocessRunner
from .ip_settings import build_ip_batch, parse_interface_show
from .management_vlan import build_management_vlan_batch
from .uci_batch import run_uci_batch
from .uci_syntax import parse_uci_show

log = logging.getLogger(__name__)

# What the EAP225 showed in its IP Settings after a reset (Observed).
FACTORY_LAN = LanIpSetting(
    mode="dhcp",
    fallback_enabled=True,
    fallback_ip="192.168.0.254",
    fallback_netmask="255.255.255.0",
)
# Band -> (SET key, radioId, SSID name prefix). The 2.4 and 5 GHz names are
# Observed. The 5 GHz-2 and 6 GHz names are Inferred.
FACTORY_BANDS: dict[RadioBand, tuple[str, int, str]] = {
    RadioBand.TWO_G: ("ssid_2G", 0, "Omada_2.4GHz_"),
    RadioBand.FIVE_G: ("ssid_5G", 1, "Omada_5GHz_"),
    RadioBand.FIVE_G2: ("ssid_5G2", 2, "Omada_5GHz-2_"),
    RadioBand.SIX_G: ("ssid_6G", 3, "Omada_6GHz_"),
}
# Default channel width per band, in MHz (OpenWrt's defaults, Inferred).
FACTORY_WIDTH = {"2g": 20, "5g": 80, "6g": 160}
# Time for the Forget answer to leave before the reset starts.
START_DELAY_SECONDS = 3.0


def factory_ssid_name(prefix: str, mac: str) -> str:
    """``Omada_5GHz_CCDD01``: the prefix and the last six hex digits of the MAC.

    The EAP225 used its radio's MAC. The agent uses the AP MAC it reports
    (Inferred: close enough to tell APs apart).
    """
    digits = "".join(ch for ch in mac if ch.isalnum()).upper()
    return f"{prefix}{digits[-6:]}"


def factory_config_body(mac: str, bands: Iterable[RadioBand]) -> dict[str, Any]:
    """A full-sync SET body in the controller's format: one open SSID per band."""
    body: dict[str, Any] = {"configVersion": 0, "sequenceId": 0}
    for band in bands:
        if band not in FACTORY_BANDS:
            continue
        key, radio_id, prefix = FACTORY_BANDS[band]
        body[key] = {
            "radioId": radio_id,
            "ssid": [
                {
                    "id": 1,
                    "index": 1,
                    "ssidName": factory_ssid_name(prefix, mac),
                    "vlanId": 0,
                    "ssidBcast": True,
                    "securityMode": 0,
                    "portal": False,
                }
            ],
        }
    body["macFilterGlobal"] = {"enable": False}
    body["schedulerGlobal"] = {"enable": False, "mode": 0}
    return body


def factory_radio_lines(wireless_show: str) -> list[str]:
    """``uci batch`` lines that put every radio back to defaults.

    Radio on, Auto channel with no channel list, the band's default width in
    the radio's own mode (``HE80`` stays ``HE``, ``VHT`` stays ``VHT``), and
    no ``txpower``, which means full power.
    """
    lines: list[str] = []
    for name, options in parse_uci_show(wireless_show).items():
        if options.get(".type") != "wifi-device":
            continue
        lines.append(f"set wireless.{name}.disabled='0'")
        lines.append(f"set wireless.{name}.channel='auto'")
        lines.append(f"delete wireless.{name}.channels")
        lines.append(f"delete wireless.{name}.txpower")
        width = FACTORY_WIDTH.get(options.get("band", ""))
        mode = "".join(ch for ch in options.get("htmode", "") if ch.isalpha())
        if width and mode in {"HT", "VHT", "HE", "EHT"}:
            if mode == "HT":
                width = min(width, 40)
            elif mode == "VHT":
                width = min(width, 160)
            lines.append(f"set wireless.{name}.htmode='{mode}{width}'")
    return lines


def factory_dhcp_lines(dhcp_show: str, interface: str) -> list[str]:
    """``uci batch`` lines that stop OpenWrt handing out addresses on the LAN."""
    lines: list[str] = []
    for name, options in parse_uci_show(dhcp_show, "dhcp").items():
        if options.get(".type") != "dhcp" or options.get("interface") != interface:
            continue
        wanted = {"ignore": "1", "dhcpv6": "disabled", "ra": "disabled"}
        for option, value in wanted.items():
            if options.get(option) != value:
                lines.append(f"set dhcp.{name}.{option}='{value}'")
    if lines:
        lines.append("commit dhcp")
    return lines


def factory_network_batch(
    network_show: str,
    wireless_show: str,
    *,
    interface: str,
    lan_bridge: str,
) -> tuple[list[str], str]:
    """``uci batch`` lines for DHCP and no management VLAN, and an error."""
    options = parse_interface_show(network_show, interface)
    if not options:
        return [], f"network.{interface} not found"
    lines = build_ip_batch(FACTORY_LAN, options, interface)
    vlan_lines, error = build_management_vlan_batch(
        ManagementVlan(enabled=False),
        parse_uci_show(network_show, "network"),
        parse_uci_show(wireless_show),
        interface=interface,
        lan_bridge=lan_bridge,
    )
    if error:
        return [], error
    lines += vlan_lines
    radio_lines = factory_radio_lines(wireless_show)
    if lines:
        lines.append("commit network")
    lines += radio_lines
    if radio_lines or any(line.startswith(("set wireless.", "delete wireless.")) for line in vlan_lines):
        lines.append("commit wireless")
    return lines, ""


class FactoryReset:
    """Runs the reset once, on its own thread, after a resetting Forget."""

    def __init__(
        self,
        *,
        mac: str,
        bands: Iterable[RadioBand],
        state_files: Iterable[Path],
        interface: str = "lan",
        lan_bridge: str = "br-lan",
        runner: CommandRunner | None = None,
        start: Callable[[Callable[[], None]], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._apply_body: Callable[[Mapping[str, Any]], bool] = lambda body: False
        self._mac = mac
        self._bands = tuple(bands)
        self._state_files = tuple(state_files)
        self._interface = interface
        self._lan_bridge = lan_bridge
        self._runner = runner or SubprocessRunner()
        self._start = start or _start_thread
        self._sleep = sleep
        self._lock = threading.Lock()
        self._started = False

    def request(self, apply_body: Callable[[Mapping[str, Any]], bool]) -> bool:
        """Start the reset. ``apply_body`` applies a SET body; True when it worked.

        Returns False if a reset is already running.
        """
        with self._lock:
            if self._started:
                return False
            self._started = True
        self._apply_body = apply_body
        self._start(self.run)
        return True

    def reset_now(self, apply_body: Callable[[Mapping[str, Any]], bool]) -> None:
        """Reset at once on this thread, then reboot (fresh install)."""
        with self._lock:
            self._started = True
        self._apply_body = apply_body
        self._reset()

    def run(self) -> None:
        self._sleep(START_DELAY_SECONDS)
        self._reset()

    def _reset(self) -> None:
        log.warning("Factory reset: resetting to factory state, then rebooting")
        try:
            if not self._apply_body(factory_config_body(self._mac, self._bands)):
                log.error("Factory reset: the factory Wi-Fi settings were not applied in full")
            self._reset_network()
            self._delete_state_files()
        except Exception:  # noqa: BLE001 - still reboot: a reset AP must not keep running half-reset
            log.exception("Factory reset: factory reset failed part way")
        log.warning("Factory reset: rebooting")
        self._runner.run(["reboot"])

    def _reset_network(self) -> None:
        network = self._runner.run(["uci", "-q", "show", "network"])
        wireless = self._runner.run(["uci", "-q", "show", "wireless"])
        if network.returncode != 0 or wireless.returncode != 0:
            log.error("Factory reset: cannot read the network config; IP settings kept")
            return
        lines, error = factory_network_batch(
            network.stdout, wireless.stdout, interface=self._interface, lan_bridge=self._lan_bridge
        )
        dhcp = self._runner.run(["uci", "-q", "show", "dhcp"])
        if not error and dhcp.returncode == 0:
            lines += factory_dhcp_lines(dhcp.stdout, self._interface)
        if error:
            log.error("Factory reset: IP settings kept: %s", error)
            return
        if not lines:
            return
        result = run_uci_batch(self._runner, lines)
        if result.returncode != 0:
            log.error("Factory reset: IP settings kept: %s", (result.stderr or result.stdout).strip())
        else:
            log.info("Factory reset: LAN on DHCP, management VLAN off, radios on defaults; applied by the reboot")

    def _delete_state_files(self) -> None:
        for path in self._state_files:
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.error("Factory reset: cannot delete %s: %s", path, exc)


def _start_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="factory-reset", daemon=True).start()
