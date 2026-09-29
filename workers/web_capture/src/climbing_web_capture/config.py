from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _boolean(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _integer(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        value = default
    return min(maximum, max(minimum, value))


def _number(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name)
    try:
        value = float(raw) if raw is not None else default
    except ValueError:
        value = default
    if value != value or value in {float("inf"), float("-inf")}:
        value = default
    return min(maximum, max(minimum, value))


@dataclass(frozen=True)
class WebCaptureConfig:
    database_url: str
    storage_dir: Path
    poll_interval_seconds: float = 5.0
    run_once: bool = False
    work_class: str = "background"
    work_quantum_seconds: int = 780
    user_agent: str = "RockingestWebCapture/0.1 (+local-private-review-app)"
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 30.0
    write_timeout_seconds: float = 10.0
    pool_timeout_seconds: float = 10.0
    max_redirects: int = 5
    max_response_bytes: int = 128 * 1024 * 1024
    max_total_bytes: int = 2 * 1024 * 1024 * 1024
    max_pages: int = 5000
    max_sitemaps: int = 32
    max_sitemap_depth: int = 3
    minimum_request_interval_seconds: float = 0.25
    check_lease_seconds: int = 600
    heartbeat_interval_seconds: float = 60.0
    max_check_attempts: int = 3

    @classmethod
    def from_env(cls) -> "WebCaptureConfig":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("DATABASE_URL is required.")
        check_lease_seconds = _integer("WEB_CAPTURE_CHECK_LEASE_SECONDS", 600, 30, 86_400)
        heartbeat_interval_seconds = min(
            check_lease_seconds / 2,
            _number("WEB_CAPTURE_HEARTBEAT_INTERVAL_SECONDS", 60.0, 1.0, 3600.0),
        )
        return cls(
            database_url=database_url,
            storage_dir=Path(os.getenv("STORAGE_DIR", "./storage")),
            poll_interval_seconds=_number("WEB_CAPTURE_POLL_INTERVAL_SECONDS", 5.0, 0.1, 300.0),
            run_once=_boolean("WEB_CAPTURE_RUN_ONCE", False),
            work_class=_work_class(),
            work_quantum_seconds=_integer("TOPOMARE_WORK_QUANTUM_SECONDS", 780, 60, 3600),
            user_agent=os.getenv(
                "WEB_CAPTURE_USER_AGENT",
                "RockingestWebCapture/0.1 (+local-private-review-app)",
            ).strip(),
            connect_timeout_seconds=_number("WEB_CAPTURE_CONNECT_TIMEOUT_SECONDS", 10.0, 1.0, 60.0),
            read_timeout_seconds=_number("WEB_CAPTURE_READ_TIMEOUT_SECONDS", 30.0, 1.0, 180.0),
            write_timeout_seconds=_number("WEB_CAPTURE_WRITE_TIMEOUT_SECONDS", 10.0, 1.0, 60.0),
            pool_timeout_seconds=_number("WEB_CAPTURE_POOL_TIMEOUT_SECONDS", 10.0, 1.0, 60.0),
            max_redirects=_integer("WEB_CAPTURE_MAX_REDIRECTS", 5, 0, 10),
            max_response_bytes=_integer(
                "WEB_CAPTURE_MAX_RESPONSE_BYTES",
                128 * 1024 * 1024,
                64 * 1024,
                128 * 1024 * 1024,
            ),
            max_total_bytes=_integer(
                "WEB_CAPTURE_MAX_TOTAL_BYTES",
                2 * 1024 * 1024 * 1024,
                1024 * 1024,
                2 * 1024 * 1024 * 1024,
            ),
            max_pages=_integer("WEB_CAPTURE_MAX_PAGES", 5000, 1, 5000),
            max_sitemaps=_integer("WEB_CAPTURE_MAX_SITEMAPS", 32, 1, 200),
            max_sitemap_depth=_integer("WEB_CAPTURE_MAX_SITEMAP_DEPTH", 3, 0, 8),
            minimum_request_interval_seconds=_number(
                "WEB_CAPTURE_MIN_REQUEST_INTERVAL_SECONDS",
                0.25,
                0.0,
                30.0,
            ),
            check_lease_seconds=check_lease_seconds,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            max_check_attempts=_integer("WEB_CAPTURE_MAX_CHECK_ATTEMPTS", 3, 1, 20),
        )


def _work_class() -> str:
    value = os.getenv("TOPOMARE_WORK_CLASS", "background").strip()
    if value not in {"foreground", "background"}:
        raise ValueError("TOPOMARE_WORK_CLASS must be foreground or background.")
    return value
