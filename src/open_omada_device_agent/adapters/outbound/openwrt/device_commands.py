"""Local device command adapters for AP SET_REQUEST command-like keys."""
from __future__ import annotations

import json
import math
import ipaddress
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .... import config
from ....application.commands import ApplyDeviceConfigurationCommand
from ....contexts.clients.domain import ClientOperationCode, ClientRateConfig
from ....shared.domain import MacAddress
from .client_block import BLOCK, LOCK, HostapdClientBlocklist, is_unicast_mac
from .nftables import replace_table_script
from .command_runner import CommandRunner, SubprocessRunner
from ....application.contracts import PlatformCapabilities

log = logging.getLogger("open_omada.openwrt.device_commands")

NFT_CLIENT_TABLE = "openomada_clients"
NFT_CLIENT_RATE_TABLE = "openomada_client_rates"


@dataclass(frozen=True)
class DeviceCommandResult:
    applied: bool
    changed: bool = False
    error: str = ""


class SysfsLedAdapter:
    def __init__(
        self,
        *,
        brightness_path: str | None = None,
        trigger_path: str | None = None,
        on_value: str | None = None,
        off_value: str | None = None,
        locate_trigger: str | None = None,
        default_trigger: str | None = None,
    ) -> None:
        self._brightness_path = brightness_path if brightness_path is not None else config.LED_BRIGHTNESS_PATH
        self._trigger_path = trigger_path if trigger_path is not None else config.LED_TRIGGER_PATH
        self._on_value = config.LED_ON_VALUE if on_value is None else on_value
        self._off_value = config.LED_OFF_VALUE if off_value is None else off_value
        self._locate_trigger = (
            config.LED_LOCATE_TRIGGER if locate_trigger is None else locate_trigger
        )
        self._default_trigger = (
            config.LED_DEFAULT_TRIGGER if default_trigger is None else default_trigger
        )
        self._enabled: bool | None = None

    def _brightness_value(self, enabled: bool) -> str:
        return str(self._on_value if enabled else self._off_value)

    def _current_enabled(self) -> bool:
        """Read the On/Off state from sysfs when no SET has set it yet.

        Used after an agent restart. While the locate trigger blinks the LED,
        brightness only shows the blink phase, so On (the Omada default) is
        assumed then.
        """
        try:
            trigger = Path(self._trigger_path).read_text(encoding="ascii")
            if f"[{self._locate_trigger}]" not in trigger:
                brightness = Path(self._brightness_path).read_text(encoding="ascii")
                return brightness.strip() != str(self._off_value)
        except OSError:
            pass
        return True

    def validate_update(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> tuple[str, ...]:
        errors = []
        if update.wifi_control_led is not None:
            errors.append("WiFi control LED reconciliation is not implemented")
        if update.led is None:
            return tuple(errors)
        if not capabilities.supports_led_control:
            # The controller includes led.enable in every full SET even when the
            # agent does not advertise the "led" component, so it is treated as a
            # passive domain. An explicit locate request is still rejected so the
            # controller does not report a locate that never happens.
            if update.led.locate is not None:
                errors.append("LED locate requested but platform capability is disabled")
            return tuple(dict.fromkeys(errors))
        if update.led.enabled is not None and not self._brightness_path:
            errors.append("LED brightness path is not configured")
        if update.led.locate is not None and not self._trigger_path:
            errors.append("LED trigger path is not configured")
        return tuple(dict.fromkeys(errors))

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> DeviceCommandResult:
        errors = self.validate_update(update, capabilities)
        if errors:
            return DeviceCommandResult(applied=False, error="; ".join(errors))
        if update.led is None:
            return DeviceCommandResult(applied=True, changed=False)
        if not capabilities.supports_led_control:
            if update.led.enabled is not None:
                log.warning(
                    "Ignoring led.enable=%s: LED control capability is disabled "
                    "(set OMADA_LED_BRIGHTNESS_PATH to enable it)",
                    update.led.enabled,
                )
            return DeviceCommandResult(applied=True, changed=False)
        enabled = update.led.enabled
        if enabled is not None:
            self._enabled = enabled
        # Linux resets brightness to 0 when a trigger is set to "none", and a
        # brightness of 0 cancels a blinking trigger. So while locating, set
        # brightness before the trigger; when locating stops, restore the
        # trigger first and then the last On/Off setting.
        steps: list[tuple[str, str]] = []
        if update.led.locate is True:
            if enabled is not None:
                steps.append(("brightness", self._brightness_value(enabled)))
            steps.append(("trigger", self._locate_trigger))
        else:
            if update.led.locate is False:
                steps.append(("trigger", self._default_trigger))
                if enabled is None and self._brightness_path:
                    enabled = (
                        self._enabled if self._enabled is not None else self._current_enabled()
                    )
            if enabled is not None:
                steps.append(("brightness", self._brightness_value(enabled)))
        for target, value in steps:
            path = self._brightness_path if target == "brightness" else self._trigger_path
            try:
                Path(path).write_text(str(value) + "\n", encoding="ascii")
            except OSError as exc:
                return DeviceCommandResult(
                    applied=False,
                    error=f"LED {target} write failed: {exc}",
                )
        changed = bool(steps)
        return DeviceCommandResult(applied=True, changed=changed)


class OpenWrtClientControlAdapter:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        hostapd_iface: str | None = None,
        block_interface: str | None = None,
        rate_limit_interface: str | None = None,
        blocklist: HostapdClientBlocklist | None = None,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        # Built on first use, so creating the adapter reads no files.
        self._blocklist = blocklist
        self._hostapd_iface = (
            config.HOSTAPD_UBUS_IFACE if hostapd_iface is None else hostapd_iface
        )
        self._block_interface = (
            config.CLIENT_BLOCK_INTERFACE if block_interface is None else block_interface
        )
        self._rate_limit_interface = (
            config.CLIENT_RATE_LIMIT_INTERFACE
            if rate_limit_interface is None
            else rate_limit_interface
        )

    def validate_update(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> tuple[str, ...]:
        errors: list[str] = []
        if update.client_configs:
            if not capabilities.has_opennds:
                errors.append("clientConfig unauth reconciliation requires openNDS")
            for item in update.client_configs:
                try:
                    MacAddress(item.client_mac)
                except ValueError:
                    errors.append(f"invalid clientConfig MAC: {item.client_mac!r}")
        if update.client_rate_config is not None:
            if not capabilities.supports_client_rate_limits:
                errors.append("client rate-limit requested but platform capability is disabled")
            if not capabilities.has_nft:
                errors.append("client rate-limit requires nft")
            if not self._rate_limit_interface:
                errors.append("OMADA_CLIENT_RATE_LIMIT_INTERFACE is required")
            elif not _valid_interface(self._rate_limit_interface):
                errors.append(f"invalid client rate-limit interface: {self._rate_limit_interface!r}")
            for limit in update.client_rate_config.limits:
                try:
                    MacAddress(limit.mac)
                except ValueError:
                    errors.append(f"invalid client rate-limit MAC: {limit.mac!r}")
                if limit.down is not None and limit.down < 0:
                    errors.append(f"negative client down rate-limit for {limit.mac}")
                if limit.up is not None and limit.up < 0:
                    errors.append(f"negative client up rate-limit for {limit.mac}")
        if not update.client_operations:
            return tuple(errors)
        if not capabilities.supports_client_operations:
            errors.append("client operations requested but platform capability is disabled")

        needs_hostapd = False
        needs_block = False
        needs_nft_block = False
        for operation in update.client_operations:
            code = operation.operation_code
            try:
                MacAddress(operation.client_mac)
            except ValueError:
                errors.append(f"invalid client MAC: {operation.client_mac!r}")
            if operation.wireless is False:
                errors.append("wired client operations are not implemented")
            if code is None:
                errors.append(
                    f"unknown client operation {operation.operation!r} for {operation.client_mac}"
                )
                continue
            if code in {
                ClientOperationCode.RECONNECT,
                ClientOperationCode.PORTAL_UNAUTH,
            }:
                needs_hostapd = True
            elif code in _BAN_CODES:
                needs_block = True
                # Lock to AP never adds the nftables rule.
                needs_nft_block = needs_nft_block or code in {
                    ClientOperationCode.BLOCK,
                    ClientOperationCode.UNBLOCK,
                }
                try:
                    if not is_unicast_mac(MacAddress(operation.client_mac).value):
                        errors.append(
                            f"cannot block a broadcast or multicast MAC: {operation.client_mac!r}"
                        )
                except ValueError:
                    pass  # reported above
            else:
                errors.append(
                    f"client operation {code.name} ({int(code)}) is not implemented"
                )

        if needs_hostapd and not capabilities.has_ubus:
            errors.append("client reconnect requires ubus")
        if needs_hostapd and self._hostapd_iface and not _valid_object_suffix(self._hostapd_iface):
            errors.append(f"invalid hostapd ubus interface: {self._hostapd_iface!r}")
        if needs_block and not capabilities.has_ubus:
            errors.append("client block/unblock requires ubus")
        # The nftables rule is an optional extra on top of the Wi-Fi block.
        if needs_nft_block and self._block_interface:
            if not capabilities.has_nft:
                errors.append("OMADA_CLIENT_BLOCK_INTERFACE requires nft")
            elif not _valid_interface(self._block_interface):
                errors.append(f"invalid client block interface: {self._block_interface!r}")
        return tuple(dict.fromkeys(errors))

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> DeviceCommandResult:
        errors = self.validate_update(update, capabilities)
        if errors:
            return DeviceCommandResult(applied=False, error="; ".join(errors))
        if (
            not update.client_configs
            and not update.client_operations
            and not update.client_operations_complete
            and update.client_rate_config is None
        ):
            return DeviceCommandResult(applied=True, changed=False)

        changed = False
        for item in update.client_configs:
            if item.unauthenticated is None:
                continue
            mac = MacAddress(item.client_mac).value
            result = (
                self._deauthenticate_portal_client(mac)
                if item.unauthenticated
                else self._authenticate_portal_client(mac, item.session_timeout_seconds)
            )
            # A failed step may follow steps that changed the AP; keep that.
            changed = changed or result.changed
            if not result.applied:
                return DeviceCommandResult(applied=False, changed=changed, error=result.error)
        if update.client_rate_config is not None:
            result = self._apply_client_rate_limits(update.client_rate_config)
            changed = changed or result.changed
            if not result.applied:
                return DeviceCommandResult(applied=False, changed=changed, error=result.error)
        for operation in update.client_operations:
            code = operation.operation_code
            mac = MacAddress(operation.client_mac).value
            if (
                code is ClientOperationCode.PORTAL_UNAUTH
                and capabilities.has_opennds
                and self._portal_client_authenticated(mac)
            ):
                # Unauthorize in the controller: log the client out of
                # openNDS first. Dropping it off Wi-Fi alone is not enough, it
                # comes straight back still logged in (Observed: lab,
                # 6.3.0.112). The controller repeats the operation per SSID
                # and band, so later copies find the client already out.
                result = self._deauthenticate_portal_client(mac)
                changed = changed or result.changed
                if not result.applied:
                    # Still drop it off Wi-Fi and carry on with the rest.
                    log.warning("openNDS logout of %s failed: %s", mac, result.error)
            if code in {
                ClientOperationCode.RECONNECT,
                ClientOperationCode.PORTAL_UNAUTH,
            }:
                result = self._disconnect_client(mac)
            elif code is ClientOperationCode.BLOCK:
                result = self._set_client_block(mac, blocked=True)
            elif code is ClientOperationCode.UNBLOCK:
                result = self._set_client_block(mac, blocked=False)
            elif code is ClientOperationCode.LOCK_TO_AP_BLOCK:
                # The client is locked to another AP: keep it off this one.
                result = self._set_client_block(mac, blocked=True, reason=LOCK)
            elif code in {
                ClientOperationCode.LOCK_TO_AP_UNBLOCK,
                ClientOperationCode.LOCK_ALLOW,
            }:
                # LOCK_ALLOW: the client is locked to this AP, so it must not
                # be banned here for Lock to AP.
                result = self._set_client_block(mac, blocked=False, reason=LOCK)
            else:
                continue
            changed = changed or result.changed
            if not result.applied:
                return DeviceCommandResult(applied=False, changed=changed, error=result.error)
        if update.client_operations_complete:
            result = self._drop_stale_locks(update, capabilities)
            changed = changed or result.changed
            if not result.applied:
                return DeviceCommandResult(applied=False, changed=changed, error=result.error)
        return DeviceCommandResult(applied=True, changed=changed)

    def _drop_stale_locks(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> DeviceCommandResult:
        """Lift Lock to AP bans that a full sync no longer lists.

        An AP that is offline when a lock ends gets no LOCK_TO_AP_UNBLOCK
        (7). When it reconnects, the controller sends a full sync instead
        (Observed: lab, 6.3.0.112). A full sync lists every current lock for
        this AP as LOCK_TO_AP_BLOCK (6) and never sends 7, so a locked MAC it
        leaves out is no longer locked. Block entries are left alone.
        """
        if not capabilities.supports_client_operations or not capabilities.has_ubus:
            return DeviceCommandResult(applied=True, changed=False)
        listed = set()
        for operation in update.client_operations:
            if operation.operation_code is ClientOperationCode.LOCK_TO_AP_BLOCK:
                listed.add(MacAddress(operation.client_mac).value)
        stale = sorted(self._client_blocklist().locked - listed)
        changed = False
        for mac in stale:
            result = self._set_client_block(mac, blocked=False, reason=LOCK)
            changed = changed or result.changed
            if not result.applied:
                return DeviceCommandResult(applied=False, changed=changed, error=result.error)
        if stale:
            log.info("full sync: dropped %d Lock to AP ban(s) the controller no longer lists", len(stale))
        return DeviceCommandResult(applied=True, changed=changed)

    def _apply_client_rate_limits(
        self,
        rate_config: ClientRateConfig,
    ) -> DeviceCommandResult:
        rules = build_client_rate_limit_nftables_rules(self._rate_limit_interface, rate_config)
        loaded = self._runner.run(
            ["nft", "-f", "-"],
            input_text=replace_table_script("bridge", NFT_CLIENT_RATE_TABLE, rules),
        )
        if loaded.returncode != 0:
            return DeviceCommandResult(
                applied=False,
                error=(loaded.stderr or loaded.stdout or "nft client rate load failed").strip(),
            )
        return DeviceCommandResult(applied=True, changed=True)

    def _disconnect_client(self, mac: str) -> DeviceCommandResult:
        if self._hostapd_iface:
            interfaces: tuple[str, ...] = (self._hostapd_iface,)
        else:
            found = self._hostapd_interfaces_with_client(mac)
            if isinstance(found, DeviceCommandResult):
                return found
            if not found:
                # The client already left; there is nothing to disconnect.
                log.info("client %s is not on any hostapd interface; nothing to disconnect", mac)
                return DeviceCommandResult(applied=True, changed=False)
            interfaces = found
        payload = json.dumps(
            # No ban_time: hostapd treats ban_time 0 as "lift the ban", which
            # would unblock a blocked client.
            {"addr": mac, "reason": 5, "deauth": True},
            separators=(",", ":"),
        )
        changed = False
        for iface in interfaces:
            result = self._runner.run(["ubus", "call", f"hostapd.{iface}", "del_client", payload])
            if result.returncode != 0:
                # Keep changed when an earlier interface already dropped the client.
                return DeviceCommandResult(
                    applied=False,
                    changed=changed,
                    error=(result.stderr or result.stdout or "ubus hostapd del_client failed").strip(),
                )
            changed = True
        return DeviceCommandResult(applied=True, changed=changed)

    def _hostapd_interfaces_with_client(self, mac: str) -> tuple[str, ...] | DeviceCommandResult:
        """The hostapd interfaces (every SSID and band) that have this client."""
        listed = self._runner.run(["ubus", "list", "hostapd.*"])
        if listed.returncode != 0 and "Not found" in (listed.stderr or listed.stdout or ""):
            return ()  # no hostapd running, so no client to disconnect
        if listed.returncode != 0:
            return DeviceCommandResult(
                applied=False,
                error=(listed.stderr or listed.stdout or "ubus list hostapd.* failed").strip(),
            )
        found = []
        for line in listed.stdout.splitlines():
            name = line.strip()
            if not name.startswith("hostapd."):
                continue
            iface = name.removeprefix("hostapd.")
            if not _valid_object_suffix(iface):
                continue
            clients = self._runner.run(["ubus", "call", name, "get_clients"])
            if clients.returncode != 0:
                continue  # an interface going down while we look
            try:
                stations = json.loads(clients.stdout or "{}").get("clients") or {}
            except (ValueError, AttributeError):
                continue
            if isinstance(stations, dict) and mac in {str(key).lower() for key in stations}:
                found.append(iface)
        return tuple(found)

    def _authenticate_portal_client(
        self,
        mac: str,
        session_timeout_seconds: int | None = None,
    ) -> DeviceCommandResult:
        # ndsctl takes the session timeout in minutes; empty keeps the
        # openNDS default (sessiontimeout, 1440 min unless configured).
        timeout = (
            str(max(1, math.ceil(session_timeout_seconds / 60)))
            if session_timeout_seconds
            else ""
        )
        result = self._runner.run(["ndsctl", "auth", mac, timeout, "", "", "", "", ""])
        if result.returncode != 0:
            # The controller can send the same login twice; openNDS refuses
            # to authenticate a client that already is.
            if self._portal_client_authenticated(mac):
                return DeviceCommandResult(applied=True, changed=False)
            return DeviceCommandResult(
                applied=False,
                error=(result.stderr or result.stdout or "ndsctl auth failed").strip(),
            )
        return DeviceCommandResult(applied=True, changed=True)

    def _deauthenticate_portal_client(self, mac: str) -> DeviceCommandResult:
        client_ip = self._portal_client_ip(mac)
        result = self._runner.run(["ndsctl", "deauth", mac])
        if result.returncode != 0:
            return DeviceCommandResult(
                applied=False,
                error=(result.stderr or result.stdout or "ndsctl deauth failed").strip(),
            )
        if client_ip is not None:
            self._flush_portal_client_conntrack(client_ip)
        return DeviceCommandResult(applied=True, changed=True)

    def _portal_client(self, mac: str) -> dict | None:
        """Return the openNDS record for ``mac``.

        ``ndsctl json <mac>`` prints the client fields at the top level;
        ``ndsctl json`` nests them under ``clients``. Accept both.
        """
        result = self._runner.run(["ndsctl", "json", mac])
        if result.returncode != 0 or not result.stdout.strip():
            return None
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        raw_clients = payload.get("clients")
        if isinstance(raw_clients, dict):
            payload = raw_clients.get(mac)
        if not isinstance(payload, dict) or payload.get("mac", mac) != mac:
            return None
        return payload

    def _portal_client_authenticated(self, mac: str) -> bool:
        client = self._portal_client(mac)
        return client is not None and client.get("state") == "Authenticated"

    def _portal_client_ip(self, mac: str) -> str | None:
        client = self._portal_client(mac)
        raw_ip = None if client is None else client.get("ip")
        if raw_ip is None:
            return None
        try:
            return str(ipaddress.ip_address(str(raw_ip)))
        except ValueError:
            return None

    def _flush_portal_client_conntrack(self, client_ip: str) -> None:
        for direction in ("-s", "-d"):
            self._runner.run(["conntrack", "-D", direction, client_ip])

    def _client_blocklist(self) -> HostapdClientBlocklist:
        if self._blocklist is None:
            self._blocklist = HostapdClientBlocklist(config.CLIENT_BLOCK_STATE_FILE, self._runner)
        return self._blocklist

    def _set_client_block(
        self, mac: str, *, blocked: bool, reason: str = BLOCK
    ) -> DeviceCommandResult:
        blocklist = self._client_blocklist()
        changed, error = (
            blocklist.block(mac, reason) if blocked else blocklist.unblock(mac, reason)
        )
        if error:
            return DeviceCommandResult(applied=False, error=error)
        # Lock to AP only keeps the client off this AP's Wi-Fi. The optional
        # nftables rule drops all its traffic, which is for Block only.
        if reason != BLOCK or not self._block_interface:
            return DeviceCommandResult(applied=True, changed=changed)
        result = self._set_client_block_nft(mac, blocked=blocked)
        return DeviceCommandResult(
            applied=result.applied, changed=changed or result.changed, error=result.error
        )

    def _set_client_block_nft(self, mac: str, *, blocked: bool) -> DeviceCommandResult:
        ensured = self._ensure_client_block_table()
        if not ensured.applied:
            return ensured
        action = "add" if blocked else "delete"
        result = self._runner.run(
            [
                "nft",
                action,
                "element",
                "bridge",
                NFT_CLIENT_TABLE,
                "blocked_macs",
                "{",
                mac,
                "}",
            ]
        )
        if result.returncode != 0:
            if not blocked and _is_missing_nft_element(result):
                return DeviceCommandResult(applied=True, changed=ensured.changed)
            return DeviceCommandResult(
                applied=False,
                changed=ensured.changed,
                error=(result.stderr or result.stdout or f"nft {action} element failed").strip(),
            )
        return DeviceCommandResult(applied=True, changed=True)

    def _ensure_client_block_table(self) -> DeviceCommandResult:
        existing = self._runner.run(["nft", "list", "table", "bridge", NFT_CLIENT_TABLE])
        if existing.returncode == 0:
            return DeviceCommandResult(applied=True, changed=False)
        loaded = self._runner.run(
            ["nft", "-f", "-"],
            input_text=build_client_block_nftables_rules(self._block_interface),
        )
        if loaded.returncode != 0:
            return DeviceCommandResult(
                applied=False,
                error=(loaded.stderr or loaded.stdout or "nft client table load failed").strip(),
            )
        return DeviceCommandResult(applied=True, changed=True)


_BAN_CODES = frozenset(
    {
        ClientOperationCode.BLOCK,
        ClientOperationCode.UNBLOCK,
        ClientOperationCode.LOCK_TO_AP_BLOCK,
        ClientOperationCode.LOCK_TO_AP_UNBLOCK,
        ClientOperationCode.LOCK_ALLOW,
    }
)


def build_client_block_nftables_rules(interface: str) -> str:
    if not _valid_interface(interface):
        raise ValueError(f"invalid client block interface: {interface!r}")
    return "\n".join(
        (
            f"table bridge {NFT_CLIENT_TABLE} {{",
            "  set blocked_macs {",
            "    type ether_addr",
            "  }",
            "  chain forward {",
            "    type filter hook forward priority -300; policy accept;",
            f"    iifname \"{interface}\" ether saddr @blocked_macs drop",
            "  }",
            "}",
        )
    ) + "\n"


def build_client_rate_limit_nftables_rules(
    interface: str,
    rate_config: ClientRateConfig,
) -> str:
    if not _valid_interface(interface):
        raise ValueError(f"invalid client rate-limit interface: {interface!r}")
    lines = [
        f"table bridge {NFT_CLIENT_RATE_TABLE} {{",
        "  chain forward {",
        "    type filter hook forward priority -299; policy accept;",
    ]
    for limit in rate_config.limits:
        mac = MacAddress(limit.mac).value
        if limit.up and limit.up > 0:
            lines.append(
                f"    iifname \"{interface}\" ether saddr {mac} "
                f"limit rate over {_kbps_to_bytes_per_second(limit.up)} bytes/second drop"
            )
        if limit.down and limit.down > 0:
            lines.append(
                f"    oifname \"{interface}\" ether daddr {mac} "
                f"limit rate over {_kbps_to_bytes_per_second(limit.down)} bytes/second drop"
            )
    lines.extend(("  }", "}"))
    return "\n".join(lines) + "\n"


def _kbps_to_bytes_per_second(kbps: int) -> int:
    return max(1, int(kbps) * 1000 // 8)


def _is_missing_nft_element(result: object) -> bool:
    text = " ".join(
        str(value).lower()
        for value in (getattr(result, "stderr", ""), getattr(result, "stdout", ""))
    )
    return "no such file" in text or "does not exist" in text or "not found" in text


def _valid_interface(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", value))


def _valid_object_suffix(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value))
