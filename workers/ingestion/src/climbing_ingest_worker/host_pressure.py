from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HostPressure:
    load1: float | None
    available_memory_mb: int | None


def read_host_pressure(
    loadavg_path: Path = Path("/proc/loadavg"),
    meminfo_path: Path = Path("/proc/meminfo"),
) -> HostPressure:
    load1: float | None = None
    available_memory_mb: int | None = None

    try:
        load1 = float(loadavg_path.read_text(encoding="utf-8").split()[0])
    except (OSError, IndexError, ValueError):
        load1 = None

    try:
        for line in meminfo_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                available_memory_mb = int(int(parts[1]) / 1024)
                break
    except (OSError, IndexError, ValueError):
        available_memory_mb = None

    return HostPressure(load1=load1, available_memory_mb=available_memory_mb)


def automation_pause_reason(
    *,
    safe_mode_enabled: bool,
    safe_mode_reason: str | None,
    max_host_load_1m: float,
    min_available_memory_mb: int,
    pressure: HostPressure | None = None,
) -> str | None:
    if safe_mode_enabled:
        reason = safe_mode_reason.strip() if safe_mode_reason else ""
        return f"Automation safe mode is enabled: {reason}" if reason else "Automation safe mode is enabled."

    current = pressure or read_host_pressure()
    if max_host_load_1m > 0 and current.load1 is not None and current.load1 >= max_host_load_1m:
        return f"Host one-minute load {current.load1:.2f} is at or above automation limit {max_host_load_1m}."

    if (
        min_available_memory_mb > 0
        and current.available_memory_mb is not None
        and current.available_memory_mb < min_available_memory_mb
    ):
        return (
            f"Host available memory {current.available_memory_mb} MB is below automation minimum "
            f"{min_available_memory_mb} MB."
        )

    return None
