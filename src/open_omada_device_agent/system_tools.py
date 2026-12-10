"""Host telemetry helpers for the reference device profile."""
from __future__ import annotations

import time

import psutil


def get_system_uptime() -> int:
    """Return host uptime in seconds."""
    return max(0, int(time.time() - psutil.boot_time()))


def get_memory_utilization() -> int:
    """Return host memory use in whole percent, as an EAP225 sends it."""
    return round(float(psutil.virtual_memory().percent))


def get_cpu_utilization() -> int:
    """Return non-blocking host CPU use in whole percent, as an EAP225 sends it."""
    return round(float(psutil.cpu_percent(interval=None)))


def get_cpu_detail() -> dict[str, object]:
    """CPU count and non-blocking use per core in whole percent.

    The shape an EAP225 sends in ``deviceInfo.cpuDetail``:
    ``{"cpuNum": 1, "cpuUtiArray": [2]}`` (Observed: lab, 2026-12-09).
    """
    per_core = [round(float(value)) for value in psutil.cpu_percent(interval=None, percpu=True)]
    return {"cpuNum": len(per_core), "cpuUtiArray": per_core}
