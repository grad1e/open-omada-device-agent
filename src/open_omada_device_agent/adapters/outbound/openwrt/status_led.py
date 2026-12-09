"""Find the board's status LED from the device tree.

OpenWrt boards name their status LED in the device tree alias
``led-running`` (``led-boot`` on some). The alias points at a node under
``/leds``. Linux names the sysfs LED from the node's ``label``, or else from
its ``color`` and ``function`` (``red:status``). Board files differ, so the
agent reads this instead of a fixed name (Observed: Jio JIDU6101, OpenWrt
25.12, alias ``led-running`` -> ``/leds/led-0``, color 1, function
``status``, sysfs ``red:status``).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEVICE_TREE = Path("/proc/device-tree")
SYS_LEDS = Path("/sys/class/leds")
ALIASES = ("led-running", "led-boot")
# Linux include/dt-bindings/leds/common.h, LED_COLOR_ID_*.
COLOR_NAMES = (
    "white", "red", "green", "blue", "amber", "violet", "yellow", "ir",
    "multicolor", "rgb", "purple", "orange", "pink", "cyan", "lime",
)


@dataclass(frozen=True)
class StatusLed:
    name: str
    brightness_path: str
    trigger_path: str


def find_status_led(device_tree: Path = DEVICE_TREE, sys_leds: Path = SYS_LEDS) -> StatusLed | None:
    """The status LED's sysfs files, or None when the board names none."""
    for alias in ALIASES:
        target = _text(device_tree / "aliases" / alias)
        if not target or not target.startswith("/"):
            continue
        node = device_tree / target.lstrip("/")
        for name in _names(node):
            led = sys_leds / name
            if (led / "brightness").exists():
                return StatusLed(name, str(led / "brightness"), str(led / "trigger"))
    return None


def _names(node: Path) -> list[str]:
    label = _text(node / "label")
    if label:
        return [label]
    function = _text(node / "function")
    color = _u32(node / "color")
    if not function or color is None or color >= len(COLOR_NAMES):
        return []
    name = f"{COLOR_NAMES[color]}:{function}"
    enumerator = _u32(node / "function-enumerator")
    return [f"{name}-{enumerator}", name] if enumerator is not None else [name]


def _text(path: Path) -> str:
    try:
        return path.read_bytes().split(b"\0", 1)[0].decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _u32(path: Path) -> int | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return int.from_bytes(raw[:4], "big") if len(raw) >= 4 else None
