import json
from dataclasses import dataclass, field

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.application.commands import ApplyDeviceConfigurationCommand
from open_omada_device_agent.contexts.clients.domain import ClientAuthConfig
from open_omada_device_agent.adapters.outbound.openwrt.client_block import HostapdClientBlocklist
from open_omada_device_agent.adapters.outbound.openwrt.client_rates import ClientRateLimits
from open_omada_device_agent.adapters.outbound.openwrt.device_commands import (
    OpenWrtClientControlAdapter,
    SysfsLedAdapter,
    build_client_block_nftables_rules,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities


def _caps(**overrides):
    values = {
        "platform": "generic",
        "has_nft": True,
        "has_ubus": True,
        "supports_client_operations": True,
        "supports_led_control": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


@dataclass
class RecordingRunner:
    calls: list[tuple[tuple[str, ...], str | None]] = field(default_factory=list)
    client_table_exists: bool = True

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        if command == ("nft", "list", "table", "bridge", "openomada_clients"):
            return CommandResult(returncode=0 if self.client_table_exists else 1)
        return CommandResult(returncode=0)


def test_sysfs_led_adapter_writes_configured_brightness_path(tmp_path):
    brightness = tmp_path / "brightness"
    update = parse_config_body({"led": {"enable": "off"}})

    result = SysfsLedAdapter(
        brightness_path=str(brightness),
        on_value="255",
        off_value="0",
    ).reconcile(update, _caps())

    assert result.applied is True
    assert result.changed is True
    assert brightness.read_text(encoding="ascii") == "0\n"


def test_sysfs_led_adapter_ignores_led_enable_when_capability_is_disabled(tmp_path, caplog):
    brightness = tmp_path / "brightness"
    update = parse_config_body({"led": {"enable": "on"}})
    caplog.set_level("WARNING")

    result = SysfsLedAdapter(brightness_path="").reconcile(
        update,
        _caps(supports_led_control=False),
    )

    assert result.applied is True
    assert result.changed is False
    assert result.error == ""
    assert not brightness.exists()
    assert "Ignoring led.enable" in caplog.text


def test_sysfs_led_adapter_rejects_locate_when_capability_is_disabled(tmp_path):
    update = parse_config_body({"led": {"locate": True}})

    result = SysfsLedAdapter(trigger_path=str(tmp_path / "trigger")).reconcile(
        update,
        _caps(supports_led_control=False),
    )

    assert result.applied is False
    assert "LED locate requested" in result.error


def test_sysfs_led_adapter_rejects_locate_without_trigger_path(tmp_path):
    update = parse_config_body({"led": {"locate": True}})

    result = SysfsLedAdapter(
        brightness_path=str(tmp_path / "brightness"),
        trigger_path="",
    ).reconcile(update, _caps())

    assert result.applied is False
    assert "LED trigger path is not configured" in result.error


def test_sysfs_led_adapter_writes_locate_trigger(tmp_path):
    trigger = tmp_path / "trigger"
    update = parse_config_body({"led": {"locate": True}})

    result = SysfsLedAdapter(
        trigger_path=str(trigger),
        locate_trigger="timer",
        default_trigger="none",
    ).reconcile(update, _caps())

    assert result.applied is True
    assert result.changed is True
    assert trigger.read_text(encoding="ascii") == "timer\n"


def test_sysfs_led_adapter_restores_default_trigger_when_locate_stops(tmp_path):
    trigger = tmp_path / "trigger"
    update = parse_config_body({"led": {"locate": False}})

    result = SysfsLedAdapter(
        trigger_path=str(trigger),
        locate_trigger="timer",
        default_trigger="default-on",
    ).reconcile(update, _caps())

    assert result.applied is True
    assert trigger.read_text(encoding="ascii") == "default-on\n"


def test_sysfs_led_adapter_rejects_wifi_control_led_until_implemented(tmp_path):
    update = parse_config_body({"wifiControlLed": {"enable": "on"}})

    result = SysfsLedAdapter(brightness_path=str(tmp_path / "brightness")).reconcile(
        update,
        _caps(),
    )

    assert result.applied is False
    assert "WiFi control LED reconciliation is not implemented" in result.error


def test_openwrt_client_control_reconnects_client_through_hostapd_ubus():
    update = parse_config_body(
        {"clientOperation_cmd": [{"clientMac": "AA-BB-CC-DD-EE-FF", "operation": 2}]}
    )
    runner = RecordingRunner()

    result = OpenWrtClientControlAdapter(
        runner,
        hostapd_iface="wlan0",
        block_interface="br-guest",
    ).reconcile(update, _caps())

    assert result.applied is True
    assert result.changed is True
    assert runner.calls == [
        (
            (
                "ubus",
                "call",
                "hostapd.wlan0",
                "del_client",
                '{"addr":"aa:bb:cc:dd:ee:ff","reason":5,"deauth":true}',
            ),
            None,
        )
    ]


def test_openwrt_client_control_authenticates_portal_client_with_opennds():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "AA-BB-CC-DD-EE-FF", "unauth": False}]}
    )
    runner = RecordingRunner()

    result = OpenWrtClientControlAdapter(runner).reconcile(
        update,
        _caps(has_opennds=True),
    )

    assert result.applied is True
    assert result.changed is True
    assert runner.calls == [
        (("ndsctl", "auth", "aa:bb:cc:dd:ee:ff", "", "", "", "", "", ""), None)
    ]


def test_openwrt_client_control_passes_portal_session_length_to_opennds():
    update = ApplyDeviceConfigurationCommand(
        sequence_id=None,
        config_version=None,
        config_version_inc=None,
        client_configs=(
            ClientAuthConfig(
                client_mac="AA-BB-CC-DD-EE-FF",
                unauthenticated=False,
                session_timeout_seconds=8 * 3600 + 1,
            ),
        ),
    )
    runner = RecordingRunner()

    result = OpenWrtClientControlAdapter(runner).reconcile(
        update,
        _caps(has_opennds=True),
    )

    assert result.applied is True
    assert runner.calls == [
        (("ndsctl", "auth", "aa:bb:cc:dd:ee:ff", "481", "", "", "", "", ""), None)
    ]


def test_openwrt_client_control_deauthenticates_portal_client_with_opennds():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "aa:bb:cc:dd:ee:ff", "unauth": True}]}
    )
    runner = RecordingRunner()

    result = OpenWrtClientControlAdapter(runner).reconcile(
        update,
        _caps(has_opennds=True),
    )

    assert result.applied is True
    assert result.changed is True
    assert runner.calls == [
        (("ndsctl", "json", "aa:bb:cc:dd:ee:ff"), None),
        (("ndsctl", "deauth", "aa:bb:cc:dd:ee:ff"), None),
    ]


@dataclass
class PortalClientRunner(RecordingRunner):
    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        if command == ("ndsctl", "json", "aa:bb:cc:dd:ee:ff"):
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "clients": {
                            "aa:bb:cc:dd:ee:ff": {
                                "ip": "192.168.1.123",
                                "state": "Authenticated",
                            }
                        }
                    }
                ),
            )
        return CommandResult(returncode=0)


def test_openwrt_client_control_flushes_conntrack_after_portal_deauth():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "aa:bb:cc:dd:ee:ff", "unauth": True}]}
    )
    runner = PortalClientRunner()

    result = OpenWrtClientControlAdapter(runner).reconcile(
        update,
        _caps(has_opennds=True),
    )

    assert result.applied is True
    assert result.changed is True
    assert runner.calls == [
        (("ndsctl", "json", "aa:bb:cc:dd:ee:ff"), None),
        (("ndsctl", "deauth", "aa:bb:cc:dd:ee:ff"), None),
        (("conntrack", "-D", "-s", "192.168.1.123"), None),
        (("conntrack", "-D", "-d", "192.168.1.123"), None),
    ]


def test_openwrt_client_control_rejects_client_config_without_opennds():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "aa:bb:cc:dd:ee:ff", "unauth": False}]}
    )

    result = OpenWrtClientControlAdapter(RecordingRunner()).reconcile(
        update,
        _caps(has_opennds=False),
    )

    assert result.applied is False
    assert "requires openNDS" in result.error


def test_openwrt_client_control_blocks_client_with_bridge_nftables(tmp_path):
    update = parse_config_body(
        {"clientOperation": [{"clientMac": "aa:bb:cc:dd:ee:ff", "operation": 0}]}
    )
    runner = RecordingRunner(client_table_exists=False)

    result = OpenWrtClientControlAdapter(
        runner,
        hostapd_iface="wlan0",
        block_interface="br-guest",
        blocklist=HostapdClientBlocklist(tmp_path / "blocks.json", runner),
    ).reconcile(update, _caps())

    assert result.applied is True
    assert result.changed is True
    # The Wi-Fi block comes first; the nftables rule is the optional extra.
    assert runner.calls.pop(0)[0] == ("ubus", "list", "hostapd.*")
    assert runner.calls[0][0] == ("nft", "list", "table", "bridge", "openomada_clients")
    assert runner.calls[1][0] == ("nft", "-f", "-")
    assert "table bridge openomada_clients" in (runner.calls[1][1] or "")
    assert runner.calls[2] == (
        (
            "nft",
            "add",
            "element",
            "bridge",
            "openomada_clients",
            "blocked_macs",
            "{",
            "aa:bb:cc:dd:ee:ff",
            "}",
        ),
        None,
    )


def test_openwrt_client_control_applies_rate_limits_with_bridge_nftables(tmp_path):
    update = parse_config_body(
        {
            "clientRateConfig": {
                "action": 0,
                "clientRateLimit": [{"mac": "aa:bb:cc:dd:ee:ff", "down": 1024, "up": 512}],
            }
        }
    )
    runner = RecordingRunner()

    result = OpenWrtClientControlAdapter(
        runner,
        hostapd_iface="wlan0",
        block_interface="br-guest",
        rate_limits=ClientRateLimits(tmp_path / "rates.json", runner),
    ).reconcile(update, _caps(supports_client_rate_limits=True))

    assert result.applied is True
    assert result.changed is True
    # One nft transaction: the old limits stay until the new table loads.
    assert [call[0] for call in runner.calls] == [("nft", "-f", "-")]
    script = runner.calls[0][1] or ""
    assert script.startswith(
        "table bridge openomada_client_rates {}\n"
        "delete table bridge openomada_client_rates\n"
        "table bridge openomada_client_rates {\n"
    )
    assert "ether saddr aa:bb:cc:dd:ee:ff limit rate over 64000 bytes/second drop" in script
    assert "ether daddr aa:bb:cc:dd:ee:ff limit rate over 128000 bytes/second drop" in script
    # No interface match: in a bridge table iifname is the port, not br-lan.
    assert "ifname" not in script and "brname" not in script


def test_openwrt_client_control_rejects_rate_limits_when_capability_is_disabled():
    update = parse_config_body(
        {
            "clientRateConfig": {
                "action": 0,
                "clientRateLimit": [{"mac": "aa:bb:cc:dd:ee:ff", "down": 1, "up": 1}],
            }
        }
    )

    result = OpenWrtClientControlAdapter(
        RecordingRunner(),
        hostapd_iface="wlan0",
        block_interface="br-guest",
    ).reconcile(update, _caps(supports_client_rate_limits=False))

    assert result.applied is False
    assert "client rate-limit requested" in result.error


def test_build_client_block_nftables_rules_validates_interface():
    rules = build_client_block_nftables_rules("br-guest")

    assert "iifname \"br-guest\" ether saddr @blocked_macs drop" in rules


class _KernelLed:
    """Models Linux sysfs LED rules: trigger "none" turns the LED off and a
    brightness of 0 cancels a blinking trigger."""

    def __init__(self, tmp_path):
        self.brightness_path = tmp_path / "brightness"
        self.trigger_path = tmp_path / "trigger"
        self.brightness = "1"
        self.trigger = "none"

    def install(self, monkeypatch):
        import open_omada_device_agent.adapters.outbound.openwrt.device_commands as module

        led = self

        class _Path:
            def __init__(self, path):
                self.path = str(path)

            def write_text(self, text, encoding=None):
                value = text.strip()
                if self.path == str(led.trigger_path):
                    led.trigger = value
                    if value == "none":
                        led.brightness = "0"
                else:
                    led.brightness = value
                    if value == "0":
                        led.trigger = "none"

            def read_text(self, encoding=None):
                if self.path == str(led.trigger_path):
                    return " ".join(
                        f"[{name}]" if name == led.trigger else name
                        for name in ("none", "timer", "default-on")
                    ) + "\n"
                return led.brightness + "\n"

        monkeypatch.setattr(module, "Path", _Path)

    def adapter(self):
        return SysfsLedAdapter(
            brightness_path=str(self.brightness_path),
            trigger_path=str(self.trigger_path),
            on_value="1",
            off_value="0",
            locate_trigger="timer",
            default_trigger="none",
        )


def test_led_stays_on_after_locate_stops(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)
    adapter = led.adapter()

    adapter.reconcile(parse_config_body({"led": {"enable": "on", "locate": True}}), _caps())
    assert (led.trigger, led.brightness) == ("timer", "1")

    # Lab capture: the stop request repeats enable=on with locate=false.
    adapter.reconcile(parse_config_body({"led": {"enable": "on", "locate": False}}), _caps())
    assert (led.trigger, led.brightness) == ("none", "1")


def test_locate_stop_without_enable_restores_the_last_led_setting(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)
    adapter = led.adapter()

    adapter.reconcile(parse_config_body({"led": {"enable": "on"}}), _caps())
    adapter.reconcile(parse_config_body({"led": {"locate": True}}), _caps())
    adapter.reconcile(parse_config_body({"led": {"locate": False}}), _caps())

    assert (led.trigger, led.brightness) == ("none", "1")


def test_locate_keeps_blinking_when_the_led_is_set_off(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)

    led.adapter().reconcile(
        parse_config_body({"led": {"enable": "off", "locate": True}}), _caps()
    )

    assert led.trigger == "timer"


def test_locate_stop_after_agent_restart_keeps_the_led_on(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)
    led.trigger, led.brightness = "timer", "0"  # restarted mid-blink

    led.adapter().reconcile(parse_config_body({"led": {"locate": False}}), _caps())

    assert (led.trigger, led.brightness) == ("none", "1")


def test_locate_stop_after_agent_restart_keeps_an_off_led_off(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)
    led.trigger, led.brightness = "none", "0"

    led.adapter().reconcile(parse_config_body({"led": {"locate": False}}), _caps())

    assert (led.trigger, led.brightness) == ("none", "0")


def test_locate_stop_after_agent_restart_reads_an_on_led(tmp_path, monkeypatch):
    led = _KernelLed(tmp_path)
    led.install(monkeypatch)

    led.adapter().reconcile(parse_config_body({"led": {"locate": False}}), _caps())

    assert (led.trigger, led.brightness) == ("none", "1")


@dataclass
class FlatPortalClientRunner(RecordingRunner):
    """openNDS 10.3 prints ``ndsctl json <mac>`` without a ``clients`` wrapper."""

    auth_returncode: int = 0

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        if command == ("ndsctl", "json", "aa:bb:cc:dd:ee:ff"):
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "gatewayaddress": "10.77.0.1:2050",
                        "mac": "aa:bb:cc:dd:ee:ff",
                        "ip": "10.77.0.114",
                        "state": "Authenticated",
                    }
                ),
            )
        if command[:2] == ("ndsctl", "auth"):
            return CommandResult(returncode=self.auth_returncode)
        return CommandResult(returncode=0)


def test_openwrt_client_control_flushes_conntrack_with_flat_ndsctl_json():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "aa:bb:cc:dd:ee:ff", "unauth": True}]}
    )
    runner = FlatPortalClientRunner()

    result = OpenWrtClientControlAdapter(runner).reconcile(update, _caps(has_opennds=True))

    assert result.applied is True
    assert (("conntrack", "-D", "-s", "10.77.0.114"), None) in runner.calls


def test_openwrt_client_control_accepts_repeated_portal_login():
    update = parse_config_body(
        {"clientConfig": [{"clientMac": "aa:bb:cc:dd:ee:ff", "unauth": False}]}
    )
    runner = FlatPortalClientRunner(auth_returncode=1)

    result = OpenWrtClientControlAdapter(runner).reconcile(update, _caps(has_opennds=True))

    assert result.applied is True
    assert result.changed is False


def test_openwrt_client_control_keeps_changed_when_a_later_step_fails(tmp_path):
    # Rate limits load, then blocking a client fails: the result still says
    # the AP changed.
    class FailingBlockRunner(RecordingRunner):
        def run(self, args, *, input_text=None):
            if tuple(args[:3]) == ("nft", "add", "element"):
                self.calls.append((tuple(args), input_text))
                return CommandResult(returncode=1, stderr="nft add failed")
            return super().run(args, input_text=input_text)

    update = parse_config_body(
        {
            "clientRateConfig": {
                "action": 0,
                "clientRateLimit": [{"mac": "02:aa:bb:cc:dd:01", "down": 1024, "up": 512}],
            },
            "clientOperation": [{"clientMac": "02:aa:bb:cc:dd:02", "operation": 0}],
        }
    )

    runner = FailingBlockRunner()
    result = OpenWrtClientControlAdapter(
        runner,
        blocklist=HostapdClientBlocklist(tmp_path / "blocks.json", runner),
        rate_limits=ClientRateLimits(tmp_path / "rates.json", runner),
        hostapd_iface="wlan0",
        block_interface="br-guest",
    ).reconcile(update, _caps(supports_client_rate_limits=True))

    assert result.applied is False
    assert result.changed is True
    assert "nft add failed" in result.error


def test_openwrt_client_control_keeps_changed_when_block_table_was_created(tmp_path):
    # The block table is created, then adding the client fails.
    class FailingAddRunner(RecordingRunner):
        def run(self, args, *, input_text=None):
            if tuple(args[:3]) == ("nft", "add", "element"):
                self.calls.append((tuple(args), input_text))
                return CommandResult(returncode=1, stderr="nft add failed")
            return super().run(args, input_text=input_text)

    update = parse_config_body({"clientOperation": [{"clientMac": "02:aa:bb:cc:dd:02", "operation": 0}]})

    runner = FailingAddRunner(client_table_exists=False)
    result = OpenWrtClientControlAdapter(
        runner,
        blocklist=HostapdClientBlocklist(tmp_path / "blocks.json", runner),
        hostapd_iface="wlan0",
        block_interface="br-guest",
    ).reconcile(update, _caps())

    assert result.applied is False
    assert result.changed is True
    assert "nft add failed" in result.error


def test_full_sync_without_rate_config_clears_saved_limits(tmp_path):
    runner = RecordingRunner()
    rates = ClientRateLimits(tmp_path / "rates.json", runner)
    adapter = OpenWrtClientControlAdapter(runner, rate_limits=rates)
    adapter.reconcile(
        parse_config_body({"clientRateConfig": {"action": 0, "clientRateLimit": [
            {"mac": "02:aa:bb:cc:dd:01", "down": 2048, "up": 1024}]}}),
        _caps(supports_client_rate_limits=True),
    )

    # A live change without the key leaves them alone.
    adapter.reconcile(parse_config_body({"led": {"enable": 1}}), _caps(supports_client_rate_limits=True))
    assert rates.limits

    # A full sync without the key: the controller has no limited client.
    result = adapter.reconcile(
        parse_config_body({"configVersion": 7, "led": {"enable": 1}}),
        _caps(supports_client_rate_limits=True),
    )

    assert result.applied and result.changed
    assert rates.limits == {}
    assert "limit rate" not in (runner.calls[-1][1] or "")


def test_full_sync_with_no_limits_before_or_after_runs_nothing(tmp_path):
    runner = RecordingRunner()
    adapter = OpenWrtClientControlAdapter(
        runner, rate_limits=ClientRateLimits(tmp_path / "rates.json", runner)
    )

    result = adapter.reconcile(
        parse_config_body({"configVersion": 7}), _caps(supports_client_rate_limits=True)
    )

    assert result.applied and not result.changed
    assert runner.calls == []
