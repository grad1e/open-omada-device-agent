import sys

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import SubprocessRunner
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import HOSTAPD_UBUS_TIMEOUT


def test_a_command_that_hangs_returns_124_instead_of_blocking():
    result = SubprocessRunner(timeout=0.2).run([sys.executable, "-c", "import time; time.sleep(5)"])

    assert result.returncode == 124
    assert "timed out" in result.stderr


def test_a_quick_command_still_returns_its_output():
    result = SubprocessRunner(timeout=5).run([sys.executable, "-c", "print('ok')"])

    assert (result.returncode, result.stdout.strip()) == (0, "ok")


def test_hostapd_calls_in_telemetry_have_a_short_time_limit():
    assert int(HOSTAPD_UBUS_TIMEOUT) <= 10
