"""Status LED from the device tree."""
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from open_omada_device_agent.adapters.outbound.openwrt.status_led import StatusLed, find_status_led


def _u32(value):
    return value.to_bytes(4, "big")


def _board(tmp_path, *, alias="led-running", node="led-0", props=None, sysfs=("red:status",)):
    dt = tmp_path / "dt"
    (dt / "aliases").mkdir(parents=True)
    (dt / "aliases" / alias).write_bytes(f"/leds/{node}\0".encode())
    led = dt / "leds" / node
    led.mkdir(parents=True)
    for name, value in (props if props is not None else {"color": _u32(1), "function": b"status\0"}).items():
        (led / name).write_bytes(value)
    leds = tmp_path / "leds"
    for name in sysfs:
        (leds / name).mkdir(parents=True)
        (leds / name / "brightness").write_text("0\n")
        (leds / name / "trigger").write_text("[none] timer\n")
    return dt, leds


def test_color_and_function_name_the_led(tmp_path):
    dt, leds = _board(tmp_path)
    assert find_status_led(dt, leds) == StatusLed(
        "red:status", str(leds / "red:status" / "brightness"), str(leds / "red:status" / "trigger")
    )


def test_a_label_wins(tmp_path):
    dt, leds = _board(tmp_path, props={"label": b"board:green:power\0", "color": _u32(2)}, sysfs=("board:green:power",))
    assert find_status_led(dt, leds).name == "board:green:power"


def test_function_enumerator_is_added(tmp_path):
    props = {"color": _u32(3), "function": b"status\0", "function-enumerator": _u32(1)}
    dt, leds = _board(tmp_path, props=props, sysfs=("blue:status-1",))
    assert find_status_led(dt, leds).name == "blue:status-1"


def test_led_boot_is_used_when_there_is_no_led_running(tmp_path):
    dt, leds = _board(tmp_path, alias="led-boot")
    assert find_status_led(dt, leds).name == "red:status"


def test_no_alias_no_node_or_no_sysfs_led_means_none(tmp_path):
    assert find_status_led(tmp_path / "missing", tmp_path / "leds") is None
    dt, leds = _board(tmp_path, sysfs=("green:status",))
    assert find_status_led(dt, leds) is None
    dt2, leds2 = _board(tmp_path / "b", props={"function": b"status\0"})  # no color
    assert find_status_led(dt2, leds2) is None
    dt3, leds3 = _board(tmp_path / "c", props={"color": _u32(99), "function": b"status\0"})
    assert find_status_led(dt3, leds3) is None


def _caps(env, led):
    return detect_platform_capabilities(
        env=env,
        command_exists=lambda name: f"/usr/bin/{name}" if name in {"uci", "ubus"} else None,
        command_output=lambda *_a, **_k: "",
        command_succeeds=lambda *_a, **_k: False,
        status_led=lambda: led,
    )


def test_led_control_is_on_when_the_board_names_a_status_led():
    led = StatusLed("red:status", "/sys/class/leds/red:status/brightness", "/sys/class/leds/red:status/trigger")
    assert _caps({"OMADA_PLATFORM": "openwrt"}, led).supports_led_control
    assert not _caps({"OMADA_PLATFORM": "openwrt"}, None).supports_led_control
    assert not _caps({"OMADA_PLATFORM": "openwrt", "OMADA_CAP_LED": "false"}, led).supports_led_control
    assert _caps({"OMADA_PLATFORM": "openwrt", "OMADA_LED_BRIGHTNESS_PATH": "/x"}, None).supports_led_control
