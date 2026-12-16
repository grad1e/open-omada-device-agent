from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.reset_button import (
    BACKUP,
    HANDLER,
    MARKER,
    OpenWrtResetButtonAdapter,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2

ORIGINAL = "#!/bin/sh\n. /lib/functions.sh\n"


class FileRunner:
    """Keeps the reset handler and its backup in memory."""

    def __init__(self, handler: str | None = ORIGINAL, backup: str | None = None, fail: str = ""):
        self.files = {HANDLER: handler, BACKUP: backup, "/rom" + HANDLER: ORIGINAL}
        self.fail = fail
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append(tuple(args))
        if args[0] == self.fail:
            return CommandResult(1, "", f"{args[0]} failed")
        if args[0] == "cat":
            text = self.files.get(args[1])
            return CommandResult(0, text) if text is not None else CommandResult(1, "", "missing")
        if args[0] == "test":
            return CommandResult(0 if self.files.get(args[2]) is not None else 1)
        if args[0] == "tee":
            self.files[args[1]] = input_text
        if args[0] == "cp":
            self.files[args[-1]] = self.files[args[-2]]
        if args[0] == "mv":
            self.files[args[2]] = self.files[args[1]]
            self.files[args[1]] = None
        return CommandResult(0)


def _caps(on=True):
    return PlatformCapabilities(platform="openwrt", has_uci=True, supports_disable_hardware_reset=on)


def _set(value):
    return parse_config_body({"gpiod": {"disableResetButton": value}})


def test_parses_the_gpiod_key():
    assert _set(1).hardware_reset.disable_reset_button is True
    assert _set(0).hardware_reset.disable_reset_button is False
    assert parse_config_body({}).hardware_reset is None


def test_turning_the_button_off_keeps_the_original_handler():
    runner = FileRunner()

    result = OpenWrtResetButtonAdapter(runner).reconcile(_set(1), _caps())

    assert result.applied and result.changed
    assert MARKER in runner.files[HANDLER]
    assert runner.files[BACKUP] == ORIGINAL


def test_turning_it_off_twice_changes_nothing():
    runner = FileRunner()
    adapter = OpenWrtResetButtonAdapter(runner)
    adapter.reconcile(_set(1), _caps())

    again = adapter.reconcile(_set(1), _caps())

    assert again.applied and not again.changed
    assert runner.files[BACKUP] == ORIGINAL


def test_turning_it_on_puts_the_original_back():
    runner = FileRunner()
    adapter = OpenWrtResetButtonAdapter(runner)
    adapter.reconcile(_set(1), _caps())

    result = adapter.reconcile(_set(0), _caps())

    assert result.applied and result.changed
    assert runner.files[HANDLER] == ORIGINAL
    assert runner.files[BACKUP] is None


def test_turning_it_on_without_a_backup_uses_the_firmware_copy():
    runner = FileRunner(handler=f"#!/bin/sh\n{MARKER}\nreturn 0\n")

    result = OpenWrtResetButtonAdapter(runner).reconcile(_set(0), _caps())

    assert result.applied
    assert runner.files[HANDLER] == ORIGINAL


def test_a_button_that_was_never_turned_off_is_left_alone():
    runner = FileRunner()

    result = OpenWrtResetButtonAdapter(runner).reconcile(_set(0), _caps())

    assert result.applied and not result.changed
    assert not [call for call in runner.calls if call[0] in ("tee", "mv", "cp")]


def test_a_failed_write_puts_the_original_back():
    runner = FileRunner(fail="chmod")

    result = OpenWrtResetButtonAdapter(runner).reconcile(_set(1), _caps())

    assert not result.applied
    assert runner.files[HANDLER] == ORIGINAL


def test_the_set_fails_when_the_switch_is_off():
    result = OpenWrtResetButtonAdapter(FileRunner()).reconcile(_set(1), _caps(on=False))

    assert not result.applied


def test_the_component_is_reported_only_with_the_switch_on():
    assert ap_components_v2(_caps()).get("gpiod") == "1.0"
    assert "gpiod" not in ap_components_v2(_caps(on=False))


def test_a_set_with_only_gpiod_reaches_the_adapter():
    from open_omada_device_agent.adapters.outbound.openwrt.command_runner import ReconciliationResult
    from open_omada_device_agent.application.configuration import ApplyDeviceConfiguration

    class Port:
        seen = []

        def reconcile(self, update, capabilities):
            self.seen.append(update.hardware_reset)
            return ReconciliationResult(applied=True, changed=True)

    use_case = ApplyDeviceConfiguration(capability_detector=lambda: _caps(), platform_ports=(), command_ports=(Port(),))
    assert use_case.execute(_set(1)).changed
    assert Port.seen[0].disable_reset_button is True
