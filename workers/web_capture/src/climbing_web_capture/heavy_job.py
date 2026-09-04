from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


GLOBAL_HEAVY_JOB_ADVISORY_LOCK = 731058197222968115


def _pressure() -> tuple[float, int, str | None]:
    load_one = float(Path("/proc/loadavg").read_text(encoding="ascii").split()[0])
    memory_available_kib: int | None = None
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            fields = line.split()
            if len(fields) == 3 and fields[2] == "kB":
                memory_available_kib = int(fields[1])
            break
    if memory_available_kib is None:
        raise RuntimeError("Host MemAvailable is unavailable")
    memory_available_mb = memory_available_kib // 1024
    reason = (
        "host_load_not_below_6"
        if load_one >= 6
        else "memory_available_below_1536mb"
        if memory_available_mb < 1536
        else None
    )
    return load_one, memory_available_mb, reason


@contextmanager
def heavy_job_lease(database_url: str, *, run_id: str) -> Iterator[bool]:
    import psycopg

    load_one, memory_available_mb, reason = _pressure()
    with psycopg.connect(database_url, autocommit=True) as connection:
        if reason:
            connection.execute(
                """
                INSERT INTO heavy_job_attempts
                  (workload, run_id, state, reason_code, load_one, memory_available_mb)
                VALUES ('web_capture', %s, 'pressure_paused', %s, %s, %s)
                """,
                (run_id, reason, load_one, memory_available_mb),
            )
            yield False
            return
        acquired = bool(connection.execute(
            "SELECT pg_try_advisory_lock(%s)",
            (GLOBAL_HEAVY_JOB_ADVISORY_LOCK,),
        ).fetchone()[0])
        if not acquired:
            connection.execute(
                """
                INSERT INTO heavy_job_attempts
                  (workload, run_id, state, reason_code, load_one, memory_available_mb)
                VALUES ('web_capture', %s, 'lease_busy', 'global_heavy_job_active', %s, %s)
                """,
                (run_id, load_one, memory_available_mb),
            )
            yield False
            return
        connection.execute(
            """
            INSERT INTO heavy_job_attempts
              (workload, run_id, state, load_one, memory_available_mb)
            VALUES ('web_capture', %s, 'started', %s, %s)
            """,
            (run_id, load_one, memory_available_mb),
        )
        try:
            yield True
        except BaseException as error:
            connection.execute(
                """
                INSERT INTO heavy_job_attempts (workload, run_id, state, reason_code)
                VALUES ('web_capture', %s, 'failed', %s)
                """,
                (run_id, type(error).__name__[:120]),
            )
            raise
        else:
            connection.execute(
                """
                INSERT INTO heavy_job_attempts (workload, run_id, state)
                VALUES ('web_capture', %s, 'completed')
                """,
                (run_id,),
            )
        finally:
            connection.execute("SELECT pg_advisory_unlock(%s)", (GLOBAL_HEAVY_JOB_ADVISORY_LOCK,))
