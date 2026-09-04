from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


GLOBAL_HEAVY_JOB_ADVISORY_LOCK = 731058197222968115
MAX_LOAD_ONE = 6.0
MIN_MEMORY_AVAILABLE_MB = 1536


@dataclass(frozen=True)
class HostPressure:
    load_one: float
    memory_available_mb: int


def read_host_pressure(
    *,
    loadavg_path: Path = Path("/proc/loadavg"),
    meminfo_path: Path = Path("/proc/meminfo"),
) -> HostPressure:
    load_fields = loadavg_path.read_text(encoding="ascii").split()
    if not load_fields:
        raise RuntimeError("Host load average is unavailable")
    load_one = float(load_fields[0])
    memory_kib: int | None = None
    for line in meminfo_path.read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            fields = line.split()
            if len(fields) != 3 or fields[2] != "kB":
                break
            memory_kib = int(fields[1])
            break
    if memory_kib is None:
        raise RuntimeError("Host MemAvailable is unavailable")
    return HostPressure(load_one=load_one, memory_available_mb=memory_kib // 1024)


def pressure_reason(pressure: HostPressure) -> str | None:
    if pressure.load_one >= MAX_LOAD_ONE:
        return "host_load_not_below_6"
    if pressure.memory_available_mb < MIN_MEMORY_AVAILABLE_MB:
        return "memory_available_below_1536mb"
    return None


@contextmanager
def heavy_job_lease(database_url: str, *, workload: str, run_id: str) -> Iterator[bool]:
    """Hold the one global session advisory lock for an entire heavy operation."""

    import psycopg

    pressure = read_host_pressure()
    reason = pressure_reason(pressure)
    with psycopg.connect(database_url, autocommit=True) as conn:
        if reason:
            conn.execute(
                """
                INSERT INTO heavy_job_attempts
                  (workload, run_id, state, reason_code, load_one, memory_available_mb)
                VALUES (%s, %s, 'pressure_paused', %s, %s, %s)
                """,
                (workload, run_id, reason, pressure.load_one, pressure.memory_available_mb),
            )
            yield False
            return
        acquired = bool(conn.execute(
            "SELECT pg_try_advisory_lock(%s)",
            (GLOBAL_HEAVY_JOB_ADVISORY_LOCK,),
        ).fetchone()[0])
        if not acquired:
            conn.execute(
                """
                INSERT INTO heavy_job_attempts
                  (workload, run_id, state, reason_code, load_one, memory_available_mb)
                VALUES (%s, %s, 'lease_busy', 'global_heavy_job_active', %s, %s)
                """,
                (workload, run_id, pressure.load_one, pressure.memory_available_mb),
            )
            yield False
            return
        conn.execute(
            """
            INSERT INTO heavy_job_attempts
              (workload, run_id, state, load_one, memory_available_mb)
            VALUES (%s, %s, 'started', %s, %s)
            """,
            (workload, run_id, pressure.load_one, pressure.memory_available_mb),
        )
        try:
            yield True
        except BaseException as error:
            conn.execute(
                """
                INSERT INTO heavy_job_attempts (workload, run_id, state, reason_code)
                VALUES (%s, %s, 'failed', %s)
                """,
                (workload, run_id, type(error).__name__[:120]),
            )
            raise
        else:
            conn.execute(
                """
                INSERT INTO heavy_job_attempts (workload, run_id, state)
                VALUES (%s, %s, 'completed')
                """,
                (workload, run_id),
            )
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (GLOBAL_HEAVY_JOB_ADVISORY_LOCK,))
