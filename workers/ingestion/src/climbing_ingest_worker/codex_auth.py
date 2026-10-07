from __future__ import annotations

import hashlib
import os
import pty
import re
import select
import shlex
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .codex_environment import (
    CANONICAL_CODEX_AUTH_FILE,
    CodexChildProcessConfig,
    codex_child_process_config,
    codex_popen_kwargs,
    disposable_codex_directory,
    require_child_uid_reaped,
    validate_codex_auth_file,
)
from .codex_jobs import record_readiness
from .heavy_job import heavy_job_lease


DEVICE_VERIFICATION_URI = "https://auth.openai.com/codex/device"
DEVICE_CODE_PATTERN = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{5}\b")
ANSI_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
LOGIN_TIMEOUT_SECONDS = 16 * 60
LEASE_SECONDS = 30


def _connect(database_url: str):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(database_url, row_factory=dict_row)


def next_auth_session_id(database_url: str) -> str | None:
    with _connect(database_url) as conn:
        if conn.execute("SELECT to_regclass('public.codex_auth_sessions')").fetchone()["to_regclass"] is None:
            return None
        row = conn.execute(
            """
            SELECT id::text
            FROM codex_auth_sessions
            WHERE status = 'queued'
               OR (status IN ('running','awaiting_user') AND lease_expires_at <= now())
            ORDER BY requested_at, id
            LIMIT 1
            """
        ).fetchone()
    return str(row["id"]) if row else None


def _claim_auth_session(database_url: str) -> dict[str, Any] | None:
    with _connect(database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE codex_auth_sessions
                SET status = 'failed', verification_uri = NULL, user_code = NULL,
                    error_code = 'controller_restarted', lease_expires_at = NULL,
                    completed_at = now(), updated_at = now()
                WHERE status IN ('running','awaiting_user') AND lease_expires_at <= now()
                """
            )
            row = conn.execute(
                """
                SELECT id::text
                FROM codex_auth_sessions
                WHERE status = 'queued'
                ORDER BY requested_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            claimed = conn.execute(
                """
                UPDATE codex_auth_sessions
                SET status = 'running', started_at = now(),
                    lease_expires_at = now() + make_interval(secs => %s), updated_at = now()
                WHERE id = %s AND status = 'queued'
                RETURNING id::text
                """,
                (LEASE_SECONDS, row["id"]),
            ).fetchone()
            return dict(claimed) if claimed else None


def _heartbeat(database_url: str, session_id: str) -> str:
    with _connect(database_url) as conn:
        row = conn.execute(
            """
            UPDATE codex_auth_sessions
            SET lease_expires_at = now() + make_interval(secs => %s), updated_at = now()
            WHERE id = %s AND status IN ('running','awaiting_user')
            RETURNING status
            """,
            (LEASE_SECONDS, session_id),
        ).fetchone()
        if row:
            return str(row["status"])
        current = conn.execute(
            "SELECT status FROM codex_auth_sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
    return str(current["status"]) if current else "cancelled"


def _publish_device_code(database_url: str, session_id: str, user_code: str) -> bool:
    with _connect(database_url) as conn:
        updated = conn.execute(
            """
            UPDATE codex_auth_sessions
            SET status = 'awaiting_user', verification_uri = %s, user_code = %s,
                expires_at = now() + interval '15 minutes',
                lease_expires_at = now() + make_interval(secs => %s), updated_at = now()
            WHERE id = %s AND status = 'running'
            """,
            (DEVICE_VERIFICATION_URI, user_code, LEASE_SECONDS, session_id),
        )
    return updated.rowcount == 1


def _finish_session(database_url: str, session_id: str, status: str, *, error_code: str | None = None,
                    account_fingerprint: str | None = None) -> None:
    with _connect(database_url) as conn:
        conn.execute(
            """
            UPDATE codex_auth_sessions
            SET status = %s, verification_uri = NULL, user_code = NULL,
                account_fingerprint = %s, error_code = %s, lease_expires_at = NULL,
                completed_at = now(), updated_at = now()
            WHERE id = %s AND status IN ('running','awaiting_user')
            """,
            (status, account_fingerprint, error_code, session_id),
        )


def _fresh_login_environment(root: Path, child: CodexChildProcessConfig) -> tuple[dict[str, str], Path]:
    runtime = root / "runtime"
    home = runtime / "home"
    codex_home = home / ".codex"
    child_tmp = runtime / "tmp"
    runtime.mkdir(mode=0o711)
    home.mkdir(mode=0o711)
    codex_home.mkdir(mode=0o700)
    child_tmp.mkdir(mode=0o700)
    os.chown(codex_home, child.uid, child.gid, follow_symlinks=False)
    os.chown(child_tmp, child.uid, child.gid, follow_symlinks=False)
    environment = dict(child.environment)
    environment.update({
        "HOME": str(home),
        "CODEX_HOME": str(codex_home),
        "TMP": str(child_tmp),
        "TEMP": str(child_tmp),
        "TMPDIR": str(child_tmp),
    })
    return environment, codex_home


def extract_device_code(transcript: str) -> str | None:
    cleaned = ANSI_PATTERN.sub("", transcript)
    code = DEVICE_CODE_PATTERN.search(cleaned)
    return code.group(0) if DEVICE_VERIFICATION_URI in cleaned and code else None


def _install_new_account(
    auth_path: Path,
    child: CodexChildProcessConfig,
    *,
    canonical_auth_path: Path = CANONICAL_CODEX_AUTH_FILE,
) -> str:
    validated = validate_codex_auth_file(
        auth_path,
        expected_uid=child.uid,
        expected_gid=child.gid,
        expected_mode=0o600,
    )
    parent = canonical_auth_path.parent
    descriptor, raw_temporary = tempfile.mkstemp(prefix=".auth-account-change-", dir=parent)
    temporary = Path(raw_temporary)
    try:
        os.fchmod(descriptor, 0o400)
        view = memoryview(validated.payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise RuntimeError("Codex auth install made no progress")
            view = view[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, canonical_auth_path)
        directory_descriptor = os.open(parent, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
    validate_codex_auth_file(
        canonical_auth_path,
        expected_uid=os.geteuid(),
        expected_gid=os.getegid(),
    )
    return hashlib.sha256(validated.account_id.encode("utf-8")).hexdigest()[:16]


def _requeue_auth_degraded_jobs(database_url: str) -> None:
    with _connect(database_url) as conn:
        conn.execute(
            """
            UPDATE codex_jobs
            SET state = 'queued', available_at = now(), started_at = NULL, finished_at = NULL,
                next_retry_at = NULL, last_error_code = 'account_reauthenticated', updated_at = now()
            WHERE last_error_code = 'codex_auth_unavailable'
              AND state IN ('queued','failed','rate_limited')
            """
        )


def _codex_login_command() -> list[str]:
    raw = os.environ.get("CODEX_REVIEW_COMMAND") or os.environ.get("AUTO_PATCH_CODEX_COMMAND") or "codex"
    return [*(shlex.split(raw) or ["codex"]), "login", "--device-auth"]


def _run_login_process(database_url: str, session_id: str) -> dict[str, Any]:
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="codex-account-login-") as root:
        root.chmod(0o711)
        environment, codex_home = _fresh_login_environment(root, child)
        master_descriptor, slave_descriptor = pty.openpty()
        process: subprocess.Popen[bytes] | None = None
        status = "running"
        published = False
        transcript = ""
        deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
        next_heartbeat = time.monotonic()
        try:
            process = subprocess.Popen(
                _codex_login_command(),
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=slave_descriptor,
                stderr=slave_descriptor,
                start_new_session=True,
                **{**codex_popen_kwargs(child), "env": environment},
            )
            os.close(slave_descriptor)
            slave_descriptor = -1
            os.set_blocking(master_descriptor, False)
            while process.poll() is None:
                readable, _, _ = select.select([master_descriptor], [], [], 0.5)
                if readable:
                    try:
                        chunk = os.read(master_descriptor, 4096)
                    except BlockingIOError:
                        chunk = b""
                    if chunk:
                        transcript = (transcript + chunk.decode("utf-8", errors="replace"))[-8192:]
                        code = extract_device_code(transcript)
                        if not published and code:
                            published = _publish_device_code(database_url, session_id, code)
                            if not published:
                                status = "cancelled"
                                break
                now = time.monotonic()
                if now >= next_heartbeat:
                    status = _heartbeat(database_url, session_id)
                    next_heartbeat = now + 5
                    if status not in ("running", "awaiting_user"):
                        break
                if now >= deadline:
                    status = "expired"
                    break
            if status not in ("running", "awaiting_user"):
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
                if status == "expired":
                    _finish_session(database_url, session_id, "expired", error_code="device_code_expired")
                return {"action": status, "sessionId": session_id}
            return_code = process.wait(timeout=10)
        finally:
            if slave_descriptor >= 0:
                os.close(slave_descriptor)
            os.close(master_descriptor)
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
            require_child_uid_reaped(child)

        if return_code != 0 or not published:
            _finish_session(database_url, session_id, "failed", error_code="device_login_failed")
            return {"action": "failed", "sessionId": session_id, "errorCode": "device_login_failed"}
        if _heartbeat(database_url, session_id) not in ("running", "awaiting_user"):
            return {"action": "cancelled", "sessionId": session_id}
        fingerprint = _install_new_account(codex_home / "auth.json", child)
        _finish_session(database_url, session_id, "succeeded", account_fingerprint=fingerprint)
        _requeue_auth_degraded_jobs(database_url)
        record_readiness(database_url, ready=True)
        return {"action": "account_changed", "sessionId": session_id, "accountFingerprint": fingerprint}


def run_pending_auth_session(database_url: str) -> dict[str, Any]:
    pending_id = next_auth_session_id(database_url)
    if not pending_id:
        return {"action": "idle"}
    with heavy_job_lease(database_url, workload="runtime_review", run_id=pending_id) as acquired:
        if not acquired:
            return {"action": "lease_busy", "sessionId": pending_id}
        session = _claim_auth_session(database_url)
        if not session:
            return {"action": "recovered_stale_session", "sessionId": pending_id}
        try:
            return _run_login_process(database_url, str(session["id"]))
        except Exception:
            _finish_session(database_url, str(session["id"]), "failed", error_code="device_login_failed")
            return {"action": "failed", "sessionId": str(session["id"]), "errorCode": "device_login_failed"}
