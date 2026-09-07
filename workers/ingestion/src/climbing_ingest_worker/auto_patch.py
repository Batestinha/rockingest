from __future__ import annotations

import json
import os
import re
import shutil
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .codex_environment import (
    CANONICAL_CODEX_AUTH_FILE,
    CodexChildProcessConfig,
    codex_child_process_config,
    prepare_codex_workspace,
    stage_codex_home as stage_subscription_codex_home,
    synchronize_refreshed_codex_auth,
    validate_codex_auth_file,
)
from .codex_jobs import (
    CodexJob,
    claim_job,
    defer_job_for_auth,
    fail_job,
    next_job_id,
    rate_limit_job,
    record_host_pressure_pause,
    record_readiness,
    requeue_interrupted_jobs,
    sanitized_error_code,
    succeed_job,
)
from .config import WorkerConfig
from .host_pressure import automation_pause_reason
from .heavy_job import heavy_job_lease
from .parser_version import DETERMINISTIC_PARSER_VERSION


AUTO_PATCH_ALLOWED_PATHS = {
    "workers/ingestion/src/climbing_ingest_worker/candidates.py",
    "workers/ingestion/src/climbing_ingest_worker/parsers.py",
    "workers/ingestion/src/climbing_ingest_worker/parser_version.py",
    "workers/ingestion/src/climbing_ingest_worker/rendered_tables.py",
    "workers/ingestion/tests/test_candidates.py",
    "workers/ingestion/tests/test_parsers.py",
    "workers/ingestion/tests/test_rendered_tables.py",
}
CANDIDATES_PATH = "workers/ingestion/src/climbing_ingest_worker/candidates.py"
PARSER_VERSION_PATH = "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
ACTIVE_PATCH_STATUSES = [
    "queued",
    "claimed",
    "fixtures_generated",
    "verifying",
    "patch_required",
    "patched",
    "verified",
    "pr_opened",
    "auto_merge_queued",
    "rollback_queued",
]
PATCH_SYNTHESIS_MAX_ATTEMPTS = 3
TRUSTED_PULL_REQUEST_URL_PATTERN = re.compile(
    r"https://github\.com/Batestinha/rockingest/pull/[1-9][0-9]*"
)
INTERRUPTED_PATCH_RUN_STATUSES = [
    "fixtures_generated",
    "verifying",
    "patch_required",
    "patched",
]


def active_campaign_blocking_cluster_sql(cluster_alias: str) -> str:
    return f"""
EXISTS (
  SELECT 1
  FROM parser_gap_evidence e
  JOIN deterministic_feedback_items d
    ON d.id = e.source_id
   AND e.source_kind = 'deterministic_feedback'
  JOIN llm_runtime_reviews rr ON rr.id = d.review_id
  JOIN training_campaign_metrics m
    ON m.ingestion_run_id = rr.ingestion_run_id
   AND m.status = 'awaiting_parser_patch'
  JOIN training_campaigns tc
    ON tc.id = m.campaign_id
   AND tc.current_iteration_id = m.iteration_id
  WHERE e.cluster_id = {cluster_alias}.id
    AND rr.provider = 'codex-candidate-feedback'
    AND d.status IN ('useful', 'implemented')
    AND tc.status = 'running'
    AND tc.auto_run_enabled IS TRUE
)"""


def active_patch_run_suppresses_queue_sql(cluster_alias: str, run_alias: str) -> str:
    return f"""
(
  {run_alias}.status = ANY(%s)
  AND (
    {run_alias}.status <> 'verified'
    OR NOT EXISTS (
      SELECT 1
      FROM parser_gap_evidence freshness_evidence
      WHERE freshness_evidence.cluster_id = {cluster_alias}.id
      GROUP BY freshness_evidence.cluster_id
      HAVING MAX(GREATEST(freshness_evidence.created_at, freshness_evidence.updated_at))
        > COALESCE({run_alias}.completed_at, {run_alias}.updated_at, {run_alias}.created_at)
    )
  )
)"""


def active_campaign_eligible_cluster_exists_sql(cluster_alias: str) -> str:
    return f"""
EXISTS (
  SELECT 1
  FROM parser_gap_clusters {cluster_alias}
  WHERE (
      {cluster_alias}.status = 'eligible'
      OR (
        {cluster_alias}.status = 'superseded'
        AND {cluster_alias}.eligibility_json->>'eligible' = 'true'
        AND {active_campaign_blocking_cluster_sql(cluster_alias)}
      )
    )
    AND NOT EXISTS (
      SELECT 1
      FROM auto_patch_runs er
      WHERE er.cluster_id = {cluster_alias}.id
        AND {active_patch_run_suppresses_queue_sql(cluster_alias, "er")}
    )
    AND {active_campaign_blocking_cluster_sql(cluster_alias)}
)"""


@dataclass(frozen=True)
class AutoPatchConfig:
    database_url: str
    repo_root: Path
    work_dir: Path
    run_once: bool
    python_executable: str
    codex_command: list[str]
    codex_timeout_seconds: int


@dataclass(frozen=True)
class AutoPatchRuntimeSettings:
    automation_safe_mode_enabled: bool = False
    automation_safe_mode_reason: str | None = None
    automation_max_host_load_1m: float = 6.0
    automation_min_available_memory_mb: int = 1536
    enabled: bool = True
    auto_queue_eligible: bool = True
    auto_merge_enabled: bool = True
    local_merge_enabled: bool = False
    auto_approve_low_risk: bool = True
    open_pr: bool = True
    shadow_mode_enabled: bool = True
    allowed_risk_level: str = "high"
    base_branch: str = "main"
    poll_interval_seconds: float = 10.0


@dataclass(frozen=True)
class PatchRun:
    id: str
    cluster_id: str
    base_branch: str
    branch_name: str
    risk_level: str
    parser_version_before: str | None
    approved_for_auto_merge: bool
    status: str
    commit_sha: str | None
    pr_url: str | None
    generated_test_paths: list[str]
    component: str
    gap_key: str
    summary: str


@dataclass(frozen=True)
class FileReplacement:
    path: str
    content: str


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _default_python(repo_root: Path) -> str:
    venv_python = repo_root / ".venv" / "bin" / "python"
    return str(venv_python) if venv_python.exists() else sys.executable


def get_auto_patch_config() -> AutoPatchConfig:
    worker_config = WorkerConfig()
    repo_root = Path(os.environ.get("AUTO_PATCH_REPO_ROOT", Path.cwd())).resolve()
    codex_command = shlex.split(os.environ.get("AUTO_PATCH_CODEX_COMMAND", "codex")) or ["codex"]
    return AutoPatchConfig(
        database_url=worker_config.database_url,
        repo_root=repo_root,
        work_dir=Path(os.environ.get("AUTO_PATCH_WORKDIR", "/tmp/climbing-auto-patch")).resolve(),
        run_once=_env_bool("AUTO_PATCH_RUN_ONCE"),
        python_executable=os.environ.get("AUTO_PATCH_PYTHON", _default_python(repo_root)),
        codex_command=codex_command,
        codex_timeout_seconds=max(60, int(os.environ.get("AUTO_PATCH_CODEX_TIMEOUT_SECONDS", "900"))),
    )


def connect(database_url: str):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(database_url, row_factory=dict_row)


def is_requeueable_interrupted_run(
    *,
    status: str,
    commit_sha: str | None,
    pr_url: str | None,
    rollback_requested_at: Any | None,
) -> bool:
    return interrupted_run_resume_status(
        status=status,
        commit_sha=commit_sha,
        pr_url=pr_url,
        rollback_requested_at=rollback_requested_at,
    ) is not None


def interrupted_run_resume_status(
    *,
    status: str,
    commit_sha: str | None,
    pr_url: str | None,
    rollback_requested_at: Any | None,
) -> str | None:
    if status in INTERRUPTED_PATCH_RUN_STATUSES:
        return "queued"
    if status != "claimed":
        return None
    if rollback_requested_at is not None and commit_sha and re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        return "rollback_queued"
    if rollback_requested_at is None and commit_sha and re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        return "auto_merge_queued"
    if commit_sha is None and pr_url is None and rollback_requested_at is None:
        return "queued"
    return None


def requeue_interrupted_runs(config: AutoPatchConfig) -> list[str]:
    try:
        with connect(config.database_url) as conn:
            with conn.transaction():
                rows = conn.execute(
                    """
                    UPDATE auto_patch_runs
                    SET status = CASE
                          WHEN status = 'claimed' AND rollback_requested_at IS NOT NULL
                            THEN 'rollback_queued'
                          WHEN status = 'claimed' AND commit_sha ~ '^[a-f0-9]{40}$'
                            THEN 'auto_merge_queued'
                          ELSE 'queued'
                        END,
                        updated_at = now()
                    WHERE status = ANY(%s)
                       OR (
                         status = 'claimed'
                         AND (
                           (rollback_requested_at IS NOT NULL AND commit_sha ~ '^[a-f0-9]{40}$')
                           OR (rollback_requested_at IS NULL AND commit_sha ~ '^[a-f0-9]{40}$')
                           OR (commit_sha IS NULL AND pr_url IS NULL AND rollback_requested_at IS NULL)
                         )
                       )
                    RETURNING id, status
                    """,
                    [INTERRUPTED_PATCH_RUN_STATUSES],
                ).fetchall()
    except Exception as error:
        if getattr(error, "sqlstate", None) == "42P01":
            return []
        raise

    resumed_runs = [(str(row["id"]), str(row["status"])) for row in rows]
    for run_id, resume_status in resumed_runs:
        write_auto_patch_campaign_event(
            config,
            run_id,
            event_type="auto_patch_run_requeued_after_worker_restart",
            status=resume_status,
            message=f"Resumed interrupted auto-patch run as {resume_status} after worker restart.",
            payload={"runId": run_id, "resumeStatus": resume_status},
        )
    return [run_id for run_id, _resume_status in resumed_runs]


def _setting_bool(values: dict[str, Any], key: str, fallback: bool) -> bool:
    value = values.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes", "on"}
    return fallback


def _setting_int(values: dict[str, Any], key: str, fallback: int) -> int:
    try:
        parsed = int(values.get(key))
    except (TypeError, ValueError):
        return fallback
    return max(0, parsed)


def _setting_float(values: dict[str, Any], key: str, fallback: float) -> float:
    try:
        parsed = float(values.get(key))
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _setting_nonnegative_float(values: dict[str, Any], key: str, fallback: float) -> float:
    try:
        parsed = float(values.get(key))
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0 else fallback


def _setting_str(values: dict[str, Any], key: str, fallback: str) -> str:
    value = values.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _setting_optional_str(values: dict[str, Any], key: str) -> str | None:
    value = values.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (normalized[:48] or "parser").strip("-") or "parser"


def risk_level_for_parser_gap(component: str, gap_key: str, summary: str, severity: str) -> str:
    text = f"{component} {gap_key} {summary}".lower()
    safety_pattern = r"\b(access|hazard|danger|rockfall|loose|closed|restricted|private|ban|banned|perigo|queda|privad|interdito|proibido)\b"
    if component == "note_parser" or re.search(safety_pattern, text):
        return "high"
    if component in {"normalizer", "topo_parser"}:
        return "medium"
    if component == "route_parser" and "route_table_candidate_detection" in gap_key:
        return "low"
    if component == "route_parser" and severity != "high":
        return "low"
    return "medium"


def read_auto_patch_settings(config: AutoPatchConfig) -> AutoPatchRuntimeSettings:
    try:
        with connect(config.database_url) as conn:
            rows = conn.execute(
                """
                SELECT key, value_json
                FROM runtime_settings
                WHERE key LIKE 'autoPatch.%'
                   OR key LIKE 'automation.%'
                """
            ).fetchall()
    except Exception:
        rows = []
    values = {str(row["key"]): row["value_json"] for row in rows}

    env_values: dict[str, Any] = {
        "autoPatch.openPr": os.environ.get("AUTO_PATCH_OPEN_PR"),
        "autoPatch.shadowModeEnabled": os.environ.get("AUTO_PATCH_SHADOW_MODE_ENABLED"),
        "autoPatch.baseBranch": os.environ.get("AUTO_PATCH_BASE_BRANCH"),
        "autoPatch.pollIntervalSeconds": os.environ.get("AUTO_PATCH_POLL_INTERVAL_SECONDS"),
        "automation.safeModeEnabled": os.environ.get("AUTOMATION_SAFE_MODE_ENABLED"),
        "automation.safeModeReason": os.environ.get("AUTOMATION_SAFE_MODE_REASON"),
        "automation.maxHostLoad1m": os.environ.get("AUTOMATION_MAX_HOST_LOAD_1M"),
        "automation.minAvailableMemoryMb": os.environ.get("AUTOMATION_MIN_AVAILABLE_MEMORY_MB"),
    }
    values.update({
        key: value
        for key, value in env_values.items()
        if isinstance(value, str) and value.strip()
    })

    return AutoPatchRuntimeSettings(
        automation_safe_mode_enabled=_setting_bool(values, "automation.safeModeEnabled", False),
        automation_safe_mode_reason=_setting_optional_str(values, "automation.safeModeReason"),
        automation_max_host_load_1m=6,
        automation_min_available_memory_mb=1536,
        enabled=True,
        auto_queue_eligible=True,
        auto_merge_enabled=True,
        local_merge_enabled=False,
        auto_approve_low_risk=True,
        open_pr=_setting_bool(values, "autoPatch.openPr", True),
        shadow_mode_enabled=_setting_bool(values, "autoPatch.shadowModeEnabled", True),
        allowed_risk_level="high",
        base_branch=_setting_str(values, "autoPatch.baseBranch", "main"),
        poll_interval_seconds=_setting_float(values, "autoPatch.pollIntervalSeconds", 10.0),
    )


def should_queue_local_merge(settings: AutoPatchRuntimeSettings, run: PatchRun) -> bool:
    return (
        settings.local_merge_enabled
        and settings.auto_merge_enabled
        and run.approved_for_auto_merge
        and run.risk_level == "low"
    )


def run_command(
    args: list[str],
    *,
    cwd: Path,
    timeout_seconds: int = 300,
    env: dict[str, str] | None = None,
    inherit_environment: bool = True,
    user: int | None = None,
    group: int | None = None,
    extra_groups: tuple[int, ...] | None = None,
    umask: int = -1,
    kill_process_group_on_exit: bool = False,
    input_text: str | None = None,
    max_output_chars: int = 12000,
) -> dict[str, Any]:
    started = time.time()
    # The outer verifier already owns a controller-created process group and
    # its seccomp filter intentionally rejects setsid/setpgid.  Nested trusted
    # test helpers must remain in that group so the controller can reap them.
    inside_isolated_verification = os.environ.get("ROCKDEV_ISOLATED_VERIFICATION") == "1"
    process = subprocess.Popen(
        args,
        cwd=cwd,
        env={**os.environ, **(env or {})} if inherit_environment else dict(env or {}),
        text=True,
        stdin=subprocess.PIPE if input_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=not inside_isolated_verification,
        close_fds=True,
        user=user,
        group=group,
        extra_groups=extra_groups,
        umask=umask,
    )
    try:
        try:
            stdout, stderr = process.communicate(input=input_text, timeout=timeout_seconds)
            exit_code = process.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = process.communicate()
            exit_code = -signal.SIGKILL
            stderr = (stderr or "") + f"\nCommand timed out after {timeout_seconds} seconds."
    finally:
        if kill_process_group_on_exit:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    return {
        "command": args,
        "cwd": str(cwd),
        "exitCode": exit_code,
        "durationSeconds": round(time.time() - started, 3),
        "stdout": (stdout or "")[-max_output_chars:],
        "stderr": (stderr or "")[-max_output_chars:],
        "ok": exit_code == 0,
    }


def child_uid_process_ids(uid: int, *, proc_root: Path = Path("/proc")) -> list[int]:
    """List live processes carrying the dedicated untrusted child UID."""

    process_ids: list[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isascii() or not entry.name.isdecimal():
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as error:
            raise RuntimeError(
                f"Cannot inspect process {entry.name} while enforcing the child-UID boundary."
            ) from error
        process_uids: set[int] = set()
        state = ""
        for line in status.splitlines():
            if line.startswith("Uid:"):
                process_uids = {
                    int(value)
                    for value in line.removeprefix("Uid:").split()
                    if value.isascii() and value.isdecimal()
                }
            elif line.startswith("State:"):
                state = line.removeprefix("State:").strip()[:1]
        if uid in process_uids and state != "Z":
            process_ids.append(int(entry.name))
    return sorted(process_ids)


def reap_child_uid_processes(
    uid: int,
    *,
    timeout_seconds: float = 3.0,
    proc_root: Path = Path("/proc"),
) -> bool:
    """Stop and kill every surviving process for the single-purpose child UID."""

    if uid <= 0 or uid == os.geteuid():
        raise RuntimeError("The reaped child UID must be positive and distinct from the controller UID.")
    deadline = time.monotonic() + timeout_seconds
    while True:
        process_ids = child_uid_process_ids(uid, proc_root=proc_root)
        if not process_ids:
            return True
        for process_id in process_ids:
            try:
                os.kill(process_id, signal.SIGSTOP)
            except (PermissionError, ProcessLookupError):
                pass
        for process_id in child_uid_process_ids(uid, proc_root=proc_root):
            try:
                os.kill(process_id, signal.SIGKILL)
            except (PermissionError, ProcessLookupError):
                pass
        if time.monotonic() >= deadline:
            return not child_uid_process_ids(uid, proc_root=proc_root)
        time.sleep(0.02)


def require_child_uid_reaped(child: CodexChildProcessConfig) -> None:
    """Fail the container closed if any child process survives its command."""

    try:
        if reap_child_uid_processes(child.uid):
            return
        detail = f"UID {child.uid} survived process-group and UID cleanup."
    except Exception as error:
        detail = f"UID {child.uid} cleanup could not be proven: {error}"
    print(
        f"Security boundary failure: {detail}",
        file=sys.stderr,
        flush=True,
    )
    os._exit(70)


def git_output(repo: Path, *args: str) -> str:
    result = run_command(["git", *args], cwd=repo, timeout_seconds=60)
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or f"git {' '.join(args)} failed")
    return str(result["stdout"]).strip()


def git_safe_directory_args(repo: Path) -> list[str]:
    return ["git", "config", "--global", "--add", "safe.directory", str(repo)]


def ensure_git_safe_directory(repo: Path) -> None:
    result = run_command(git_safe_directory_args(repo), cwd=Path("/"), timeout_seconds=60)
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or f"Could not mark {repo} as a safe git directory.")


def auto_queue_next_eligible_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings) -> str | None:
    blocks_active_campaign_sql = active_campaign_blocking_cluster_sql("c")
    queueable_cluster_sql = f"""
    (
      c.status = 'eligible'
      OR (
        c.status = 'superseded'
        AND c.eligibility_json->>'eligible' = 'true'
        AND {blocks_active_campaign_sql}
      )
    )
    """
    with connect(config.database_url) as conn:
        with conn.transaction():
            rows = conn.execute(
                f"""
                SELECT
                  c.id::text,
                  c.component,
                  c.gap_key,
                  c.summary,
                  c.parser_version,
                  c.severity,
                  {blocks_active_campaign_sql} AS blocks_active_campaign
                FROM parser_gap_clusters c
                WHERE {queueable_cluster_sql}
                  AND NOT EXISTS (
                    SELECT 1
                    FROM auto_patch_runs r
                    WHERE r.cluster_id = c.id
                      AND {active_patch_run_suppresses_queue_sql("c", "r")}
                )
                ORDER BY
                  {blocks_active_campaign_sql} DESC,
                  CASE
                    WHEN c.parser_version ~ '-v[0-9]+$' THEN substring(c.parser_version from '-v([0-9]+)$')::int
                    ELSE 0
                  END DESC,
                  c.parser_version DESC NULLS LAST,
                  c.updated_at ASC,
                  c.created_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 25
                """,
                [ACTIVE_PATCH_STATUSES],
            ).fetchall()

            for row in rows:
                risk_level = risk_level_for_parser_gap(
                    str(row["component"]),
                    str(row["gap_key"]),
                    str(row["summary"]),
                    str(row["severity"]),
                )

                cluster_id = str(row["id"])
                branch_name = f"auto/parser-gap/{cluster_id[:8]}/{slug(str(row['component']))}"
                approved_for_auto_merge = settings.auto_approve_low_risk and risk_level == "low"
                trigger_reason = (
                    f"Autonomous flight queued parser gap {cluster_id} because it blocks an active training campaign."
                    if bool(row["blocks_active_campaign"])
                    else f"Autonomous flight queued eligible parser gap {cluster_id}."
                )
                inserted = conn.execute(
                    """
                    INSERT INTO auto_patch_runs (
                      cluster_id,
                      base_branch,
                      branch_name,
                      status,
                      risk_level,
                      trigger_reason,
                      parser_version_before,
                      approved_for_auto_merge
                    )
                    VALUES (%s, %s, %s, 'queued', %s, %s, %s, %s)
                    RETURNING id::text
                    """,
                    [
                        cluster_id,
                        settings.base_branch,
                        branch_name,
                        risk_level,
                        trigger_reason,
                        row["parser_version"],
                        approved_for_auto_merge,
                    ],
                ).fetchone()
                conn.execute(
                    """
                    UPDATE parser_gap_clusters
                    SET status = 'patching',
                        branch_name = %s,
                        updated_at = now()
                    WHERE id = %s
                    """,
                    [branch_name, cluster_id],
                )
                run_id = str(inserted["id"]) if inserted else None
                if run_id is not None:
                    conn.execute(
                        """
                        INSERT INTO codex_jobs (
                          workload, resource_type, resource_id, input_json
                        )
                        SELECT
                          'parser_patch',
                          'parser_gap',
                          %s,
                          jsonb_build_object('autoPatchRunId', %s::text)
                        WHERE NOT EXISTS (
                          SELECT 1
                          FROM codex_jobs
                          WHERE workload = 'parser_patch'
                            AND resource_type = 'parser_gap'
                            AND resource_id = %s
                            AND state IN ('queued', 'running', 'rate_limited')
                        )
                        """,
                        [cluster_id, run_id, cluster_id],
                    )
                    write_auto_patch_campaign_event(
                        config,
                        run_id,
                        event_type="auto_patch_run_queued",
                        status="queued",
                        message=f"Queued auto-patch run for parser gap {row['summary']}.",
                        payload={
                            "clusterId": cluster_id,
                            "component": row["component"],
                            "gapKey": row["gap_key"],
                            "riskLevel": risk_level,
                            "branchName": branch_name,
                            "blocksActiveCampaign": bool(row["blocks_active_campaign"]),
                        },
                    )
                return run_id

    return None


def enqueue_pending_parser_patch_jobs(config: AutoPatchConfig) -> int:
    """Make every queued synthesis run visible to the durable Codex queue."""

    with connect(config.database_url) as conn:
        with conn.transaction():
            rows = conn.execute(
                """
                INSERT INTO codex_jobs (
                  workload, resource_type, resource_id, input_json
                )
                SELECT
                  'parser_patch',
                  'parser_gap',
                  r.cluster_id,
                  jsonb_build_object('autoPatchRunId', r.id::text)
                FROM auto_patch_runs r
                WHERE r.status = 'queued'
                  AND NOT EXISTS (
                    SELECT 1
                    FROM codex_jobs j
                    WHERE j.workload = 'parser_patch'
                      AND j.resource_type = 'parser_gap'
                      AND j.resource_id = r.cluster_id
                      AND j.state IN ('queued', 'running', 'rate_limited')
                  )
                ORDER BY r.created_at, r.id
                RETURNING id
                """
            ).fetchall()
    return len(rows)


def claim_next_run(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    *,
    include_queued: bool = True,
) -> PatchRun | None:
    blocks_active_campaign_sql = active_campaign_blocking_cluster_sql("c")
    active_campaign_eligible_cluster_sql = active_campaign_eligible_cluster_exists_sql("eligible_cluster")
    with connect(config.database_url) as conn:
        with conn.transaction():
            row = conn.execute(
                f"""
                SELECT
                  r.id::text,
                  r.cluster_id::text,
                  r.base_branch,
                  r.branch_name,
                  r.risk_level,
                  r.parser_version_before,
                  r.approved_for_auto_merge,
                  r.status,
                  r.commit_sha,
                  r.pr_url,
                  r.generated_test_paths,
                  c.component,
                  c.gap_key,
                  c.summary,
                  {blocks_active_campaign_sql} AS blocks_active_campaign
                FROM auto_patch_runs r
                JOIN parser_gap_clusters c ON c.id = r.cluster_id
                WHERE (
                    r.status = 'rollback_queued'
                  OR r.status = 'auto_merge_queued'
                  OR (
                    %s
                    AND
                    r.status = 'queued'
                    AND (
                      {blocks_active_campaign_sql}
                      OR NOT {active_campaign_eligible_cluster_sql}
                    )
                  )
                )
                ORDER BY
                  CASE r.status
                    WHEN 'rollback_queued' THEN 0
                    WHEN 'auto_merge_queued' THEN 1
                    ELSE 2
                  END,
                  CASE
                    WHEN r.status = 'queued' AND {blocks_active_campaign_sql} THEN 0
                    ELSE 1
                  END,
                  r.created_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                [include_queued, ACTIVE_PATCH_STATUSES],
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET status = 'claimed',
                    started_at = COALESCE(started_at, now()),
                    updated_at = now()
                WHERE id = %s
                """,
                [row["id"]],
            )

    run = PatchRun(
        id=str(row["id"]),
        cluster_id=str(row["cluster_id"]),
        base_branch=str(row["base_branch"]),
        branch_name=str(row["branch_name"]),
        risk_level=str(row["risk_level"]),
        parser_version_before=str(row["parser_version_before"]) if row["parser_version_before"] else None,
        approved_for_auto_merge=bool(row["approved_for_auto_merge"]),
        status=str(row["status"]),
        commit_sha=str(row["commit_sha"]) if row["commit_sha"] else None,
        pr_url=str(row["pr_url"]) if row["pr_url"] else None,
        generated_test_paths=list(row["generated_test_paths"] or []),
        component=str(row["component"]),
        gap_key=str(row["gap_key"]),
        summary=str(row["summary"]),
    )
    write_auto_patch_campaign_event(
        config,
        run.id,
        event_type="auto_patch_run_claimed",
        status="claimed",
        message=f"Auto-patch run claimed for parser gap {run.summary}.",
        payload={"clusterId": run.cluster_id, "component": run.component, "gapKey": run.gap_key},
    )
    return run


def claim_parser_patch_run(config: AutoPatchConfig, queue_job: CodexJob) -> PatchRun | None:
    run_id = queue_job.input_payload.get("autoPatchRunId")
    if not isinstance(run_id, str):
        return None
    with connect(config.database_url) as conn:
        with conn.transaction():
            row = conn.execute(
                """
                SELECT
                  r.id::text,
                  r.cluster_id::text,
                  r.base_branch,
                  r.branch_name,
                  r.risk_level,
                  r.parser_version_before,
                  r.approved_for_auto_merge,
                  r.status,
                  r.commit_sha,
                  r.pr_url,
                  r.generated_test_paths,
                  c.component,
                  c.gap_key,
                  c.summary
                FROM auto_patch_runs r
                JOIN parser_gap_clusters c ON c.id = r.cluster_id
                WHERE r.id = %s
                  AND r.cluster_id = %s
                  AND r.status = 'queued'
                FOR UPDATE OF r SKIP LOCKED
                """,
                [run_id, queue_job.resource_id],
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET status = 'claimed',
                    started_at = COALESCE(started_at, now()),
                    updated_at = now()
                WHERE id = %s
                """,
                [run_id],
            )

    run = PatchRun(
        id=str(row["id"]),
        cluster_id=str(row["cluster_id"]),
        base_branch=str(row["base_branch"]),
        branch_name=str(row["branch_name"]),
        risk_level=str(row["risk_level"]),
        parser_version_before=str(row["parser_version_before"]) if row["parser_version_before"] else None,
        approved_for_auto_merge=bool(row["approved_for_auto_merge"]),
        status=str(row["status"]),
        commit_sha=str(row["commit_sha"]) if row["commit_sha"] else None,
        pr_url=str(row["pr_url"]) if row["pr_url"] else None,
        generated_test_paths=list(row["generated_test_paths"] or []),
        component=str(row["component"]),
        gap_key=str(row["gap_key"]),
        summary=str(row["summary"]),
    )
    write_auto_patch_campaign_event(
        config,
        run.id,
        event_type="auto_patch_run_claimed",
        status="claimed",
        message=f"Auto-patch run claimed for parser gap {run.summary}.",
        payload={
            "clusterId": run.cluster_id,
            "component": run.component,
            "gapKey": run.gap_key,
            "codexJobId": queue_job.id,
        },
    )
    return run


def requeue_deferred_claim(config: AutoPatchConfig, run: PatchRun) -> bool:
    """Restore the exact queue state when the global heavy-job gate defers a claim."""

    resume_status = run.status
    if resume_status not in {"queued", "auto_merge_queued", "rollback_queued"}:
        raise RuntimeError(f"Cannot defer an auto-patch claim from {resume_status}.")
    with connect(config.database_url) as conn:
        with conn.transaction():
            restored = conn.execute(
                """
                UPDATE auto_patch_runs
                SET status = %s,
                    updated_at = now()
                WHERE id = %s
                  AND status = 'claimed'
                RETURNING id
                """,
                [resume_status, run.id],
            ).fetchone()
    if restored is None:
        return False
    write_auto_patch_campaign_event(
        config,
        run.id,
        event_type="auto_patch_run_deferred_by_heavy_job_gate",
        status=resume_status,
        message=f"Deferred auto-patch run and restored it to {resume_status}.",
        payload={"runId": run.id, "resumeStatus": resume_status},
    )
    return True


def write_auto_patch_campaign_event(
    config: AutoPatchConfig,
    run_id: str,
    *,
    event_type: str,
    status: str,
    message: str,
    payload: dict[str, Any] | None = None,
) -> None:
    try:
        with connect(config.database_url) as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO training_campaign_events (
                      campaign_id,
                      iteration_id,
                      source_document_id,
                      ingestion_run_id,
                      source_page_id,
                      event_type,
                      phase,
                      status,
                      message,
                      payload_json
                    )
                    SELECT DISTINCT
                      m.campaign_id,
                      m.iteration_id,
                      r.source_document_id,
                      r.ingestion_run_id,
                      r.source_page_id,
                      %s,
                      'auto_patch',
                      %s,
                      %s,
                      %s::jsonb
                    FROM auto_patch_runs apr
                    JOIN parser_gap_evidence e ON e.cluster_id = apr.cluster_id
                    JOIN llm_runtime_reviews r ON r.id = e.review_id
                    JOIN training_campaign_metrics m ON m.ingestion_run_id = r.ingestion_run_id
                    WHERE apr.id = %s
                    """,
                    [event_type, status, message, json.dumps(payload or {}), run_id],
                )
    except Exception as error:
        if getattr(error, "sqlstate", None) == "42P01":
            return
        raise


def update_run(config: AutoPatchConfig, run_id: str, **fields: Any) -> None:
    if not fields:
        return
    column_aliases = {
        "baseSha": "base_sha",
        "commitSha": "commit_sha",
        "generatedTestPaths": "generated_test_paths",
        "changedFilePaths": "changed_file_paths",
        "testReport": "test_report_json",
        "evalReport": "eval_report_json",
        "verificationReport": "verification_report_json",
        "shadowReport": "shadow_report_json",
        "rollbackReport": "rollback_report_json",
        "rollbackCommitSha": "rollback_commit_sha",
        "deploymentStatus": "deployment_status",
        "deploymentCommitSha": "deployment_commit_sha",
        "deploymentReport": "deployment_report_json",
        "deploymentRequestedAt": "deployment_requested_at",
        "deploymentStartedAt": "deployment_started_at",
        "deploymentCompletedAt": "deployment_completed_at",
        "parserVersionBefore": "parser_version_before",
        "parserVersionAfter": "parser_version_after",
        "approvedForAutoMerge": "approved_for_auto_merge",
        "prUrl": "pr_url",
        "errorMessage": "error_message",
        "startedAt": "started_at",
        "completedAt": "completed_at",
    }
    assignments: list[str] = []
    values: list[Any] = []
    json_fields = {
        "generated_test_paths",
        "changed_file_paths",
        "test_report_json",
        "eval_report_json",
        "verification_report_json",
        "shadow_report_json",
        "rollback_report_json",
        "deployment_report_json",
    }
    for key, value in fields.items():
        column = column_aliases.get(key, re.sub(r"(?<!^)([A-Z])", r"_\1", key).lower())
        values.append(json.dumps(value) if column in json_fields else value)
        cast = "::jsonb" if column in json_fields else ""
        assignments.append(f"{column} = %s{cast}")
    assignments.append("updated_at = now()")
    values.append(run_id)
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                f"UPDATE auto_patch_runs SET {', '.join(assignments)} WHERE id = %s",
                values,
            )
    if "status" in fields:
        write_auto_patch_campaign_event(
            config,
            run_id,
            event_type="auto_patch_run_status",
            status=str(fields["status"]),
            message=f"Auto-patch run moved to {fields['status']}.",
            payload={
                "status": fields["status"],
                "changedFilePaths": fields.get("changedFilePaths"),
                "commitSha": fields.get("commitSha"),
                "prUrl": fields.get("prUrl"),
                "errorMessage": fields.get("errorMessage"),
            },
        )


def complete_run(config: AutoPatchConfig, run_id: str, status: str, **fields: Any) -> None:
    update_run(config, run_id, status=status, **fields)
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET completed_at = COALESCE(completed_at, now()), updated_at = now()
                WHERE id = %s
                """,
                [run_id],
            )
    write_auto_patch_campaign_event(
        config,
        run_id,
        event_type="auto_patch_run_completed",
        status=status,
        message=f"Auto-patch run completed as {status}.",
        payload={
            "status": status,
            "commitSha": fields.get("commitSha"),
            "parserVersionAfter": fields.get("parserVersionAfter"),
            "prUrl": fields.get("prUrl"),
            "errorMessage": fields.get("errorMessage"),
        },
    )


def load_run_json_field(config: AutoPatchConfig, run_id: str, column: str) -> dict[str, Any]:
    if column not in {"verification_report_json", "test_report_json", "eval_report_json", "shadow_report_json", "rollback_report_json"}:
        raise ValueError(f"Unsupported JSON field: {column}")
    with connect(config.database_url) as conn:
        row = conn.execute(
            f"SELECT {column} AS value FROM auto_patch_runs WHERE id = %s",
            [run_id],
        ).fetchone()
    value = row["value"] if row else None
    return dict(value) if isinstance(value, dict) else {}


def mark_cluster_status(config: AutoPatchConfig, cluster_id: str, status: str, *, pr_url: str | None = None) -> None:
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE parser_gap_clusters
                SET status = %s,
                    pr_url = COALESCE(%s, pr_url),
                    updated_at = now()
                WHERE id = %s
                """,
                [status, pr_url, cluster_id],
            )


def queue_deployment_request(
    config: AutoPatchConfig,
    *,
    run_id: str,
    cluster_id: str,
    branch_name: str,
    base_branch: str,
    commit_sha: str,
    pr_url: str | None,
    requested_by: str,
) -> bool:
    if not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise RuntimeError("Parser patch deployment requires one exact merged commit.")
    if pr_url is not None:
        pr_url = require_trusted_pull_request_url(pr_url)
    report = {
        "requestedBy": requested_by,
        "clusterId": cluster_id,
        "branchName": branch_name,
        "baseBranch": base_branch,
        "prUrl": pr_url,
        "sourceCommitSha": commit_sha,
    }
    with connect(config.database_url) as conn:
        with conn.transaction():
            updated = conn.execute(
                """
                UPDATE auto_patch_runs
                SET deployment_status = 'queued',
                    deployment_requested_at = now(),
                    deployment_started_at = NULL,
                    deployment_completed_at = NULL,
                    deployment_commit_sha = %s,
                    deployment_report_json = %s::jsonb,
                    error_message = NULL,
                    updated_at = now()
                WHERE id = %s
                  AND status = 'merged'
                  AND deployment_status = 'not_requested'
                  AND commit_sha = %s
                RETURNING id
                """,
                [commit_sha, json.dumps(report), run_id, commit_sha],
            ).fetchone()
            if updated is None:
                current = conn.execute(
                    """
                    SELECT status, deployment_status, deployment_commit_sha
                    FROM auto_patch_runs
                    WHERE id = %s
                    """,
                    [run_id],
                ).fetchone()
                if (
                    current is not None
                    and current["status"] == "merged"
                    and current["deployment_status"] in {"queued", "running", "deployed"}
                    and current["deployment_commit_sha"] == commit_sha
                ):
                    return False
                raise RuntimeError("The run is no longer one unrequested deployment for this merged commit.")
    write_auto_patch_campaign_event(
        config,
        run_id,
        event_type="auto_patch_deployment_queued",
        status="queued",
        message="Queued parser patch deployment.",
        payload=report,
    )
    return True


def request_deployment(config: AutoPatchConfig, run: PatchRun, *, commit_sha: str, pr_url: str | None) -> None:
    queue_deployment_request(
        config,
        run_id=run.id,
        cluster_id=run.cluster_id,
        branch_name=run.branch_name,
        base_branch=run.base_branch,
        commit_sha=commit_sha,
        pr_url=pr_url,
        requested_by="auto_patch_worker",
    )


def maybe_request_deployment(config: AutoPatchConfig, run: PatchRun, *, commit_sha: str, pr_url: str | None) -> None:
    try:
        request_deployment(config, run, commit_sha=commit_sha, pr_url=pr_url)
    except Exception as error:
        update_run(config, run.id, errorMessage=f"Deployment request failed: {error}")


def retry_unrequested_merged_deployments(config: AutoPatchConfig) -> list[str]:
    """Recover bounded deployment requests whose first database write failed."""

    try:
        with connect(config.database_url) as conn:
            rows = conn.execute(
                """
                SELECT
                  id::text,
                  cluster_id::text,
                  branch_name,
                  base_branch,
                  commit_sha,
                  pr_url
                FROM auto_patch_runs
                WHERE status = 'merged'
                  AND deployment_status = 'not_requested'
                  AND commit_sha ~ '^[a-f0-9]{40}$'
                ORDER BY completed_at ASC NULLS LAST, created_at ASC
                LIMIT 20
                """
            ).fetchall()
    except Exception as error:
        if getattr(error, "sqlstate", None) in {"42P01", "42703"}:
            return []
        raise

    queued: list[str] = []
    for row in rows:
        run_id = str(row["id"])
        if queue_deployment_request(
            config,
            run_id=run_id,
            cluster_id=str(row["cluster_id"]),
            branch_name=str(row["branch_name"]),
            base_branch=str(row["base_branch"]),
            commit_sha=str(row["commit_sha"]),
            pr_url=str(row["pr_url"]) if row["pr_url"] else None,
            requested_by="auto_patch_worker_reconciliation",
        ):
            queued.append(run_id)
    return queued


def pull_request_rollout_state(
    raw: str,
    *,
    expected_branch: str,
    expected_base_branch: str,
) -> tuple[str, str | None]:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as error:
        raise RuntimeError("GitHub returned invalid pull request metadata.") from error
    if not isinstance(payload, dict):
        raise RuntimeError("GitHub returned invalid pull request metadata.")
    if payload.get("headRefName") != expected_branch or payload.get("baseRefName") != expected_base_branch:
        raise RuntimeError("Pull request branch identity differs from the recorded automation run.")
    state = payload.get("state")
    if state == "OPEN":
        return "open", None
    if state == "CLOSED":
        return "closed", None
    if state != "MERGED":
        raise RuntimeError("Pull request has an unsupported rollout state.")
    merge_commit = payload.get("mergeCommit")
    commit_sha = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
    if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise RuntimeError("Merged pull request did not expose one exact merge commit.")
    return "merged", commit_sha


def require_trusted_pull_request_url(pr_url: str) -> str:
    if TRUSTED_PULL_REQUEST_URL_PATTERN.fullmatch(pr_url) is None:
        raise RuntimeError("Refused an untrusted Rockingest pull request URL.")
    return pr_url


def reconcile_open_pull_requests(config: AutoPatchConfig) -> list[str]:
    """Observe human-reviewed PR outcomes without granting local merge authority."""

    try:
        with connect(config.database_url) as conn:
            rows = conn.execute(
                """
                SELECT id::text, cluster_id::text, branch_name, base_branch, pr_url
                FROM auto_patch_runs
                WHERE status = 'pr_opened'
                  AND pr_url IS NOT NULL
                ORDER BY updated_at ASC, id
                LIMIT 20
                """
            ).fetchall()
    except Exception as error:
        if getattr(error, "sqlstate", None) in {"42P01", "42703"}:
            return []
        raise

    reconciled: list[str] = []
    for row in rows:
        run_id = str(row["id"])
        cluster_id = str(row["cluster_id"])
        branch_name = str(row["branch_name"])
        base_branch = str(row["base_branch"])
        pr_url = str(row["pr_url"])
        try:
            require_trusted_pull_request_url(pr_url)
        except RuntimeError as error:
            raise RuntimeError(
                f"Refused an untrusted automation pull request URL for run {run_id}."
            ) from error
        result = run_command(
            ["gh", "pr", "view", pr_url, "--json", "state,mergeCommit,headRefName,baseRefName"],
            cwd=config.repo_root,
            timeout_seconds=60,
        )
        if not result["ok"]:
            raise RuntimeError(result["stderr"] or result["stdout"] or "Could not inspect automation PR state.")
        state, merge_commit_sha = pull_request_rollout_state(
            str(result["stdout"]),
            expected_branch=branch_name,
            expected_base_branch=base_branch,
        )
        if state == "open":
            continue
        with connect(config.database_url) as conn:
            with conn.transaction():
                updated = conn.execute(
                    """
                    UPDATE auto_patch_runs
                    SET status = %s,
                        commit_sha = COALESCE(%s, commit_sha),
                        error_message = %s,
                        completed_at = COALESCE(completed_at, now()),
                        updated_at = now()
                    WHERE id = %s
                      AND status = 'pr_opened'
                      AND pr_url = %s
                    RETURNING id
                    """,
                    [
                        "merged" if state == "merged" else "cancelled",
                        merge_commit_sha,
                        None if state == "merged" else "Pull request was closed without merge.",
                        run_id,
                        pr_url,
                    ],
                ).fetchone()
        if updated is None:
            continue
        if state == "merged":
            mark_cluster_status(config, cluster_id, "merged", pr_url=pr_url)
            event_type = "auto_patch_human_pr_merged"
            message = "Human-reviewed parser patch merged and awaits a digest-bound deployment receipt."
        else:
            mark_cluster_status(config, cluster_id, "eligible", pr_url=pr_url)
            event_type = "auto_patch_human_pr_closed"
            message = "Human-reviewed parser patch PR closed without merge."
        write_auto_patch_campaign_event(
            config,
            run_id,
            event_type=event_type,
            status=state,
            message=message,
            payload={"prUrl": pr_url, "mergeCommitSha": merge_commit_sha},
        )
        reconciled.append(run_id)
    return reconciled


def reconcile_deployment_receipts(config: AutoPatchConfig) -> list[str]:
    """Attach any already-sealed host receipt after controller downtime or races."""

    try:
        with connect(config.database_url) as conn:
            with conn.transaction():
                rows = conn.execute(
                    """
                    WITH candidates AS (
                      SELECT id, COALESCE(deployment_commit_sha, commit_sha) AS source_commit
                      FROM auto_patch_runs
                      WHERE status = 'merged'
                        AND deployment_status <> 'deployed'
                        AND COALESCE(deployment_commit_sha, commit_sha) ~ '^[a-f0-9]{40}$'
                      ORDER BY completed_at ASC NULLS LAST, created_at ASC
                      LIMIT 20
                    ), matched AS (
                      SELECT candidates.id AS run_id,
                             candidates.source_commit,
                             receipt.id AS receipt_id,
                             receipt.health_gate_completed_at
                      FROM candidates
                      JOIN LATERAL (
                        SELECT id, health_gate_completed_at
                        FROM deployment_receipts
                        WHERE source_commit = candidates.source_commit
                          AND status = 'successful'
                        ORDER BY deployed_at DESC, id DESC
                        LIMIT 1
                      ) receipt ON true
                    )
                    UPDATE auto_patch_runs run
                    SET deployment_status = 'deployed',
                        deployment_requested_at = COALESCE(run.deployment_requested_at, matched.health_gate_completed_at),
                        deployment_started_at = COALESCE(run.deployment_started_at, matched.health_gate_completed_at),
                        deployment_completed_at = matched.health_gate_completed_at,
                        deployment_commit_sha = matched.source_commit,
                        deployment_receipt_id = matched.receipt_id,
                        deployment_report_json = run.deployment_report_json || jsonb_build_object(
                          'releaseCommit', matched.source_commit,
                          'deploymentReceiptId', matched.receipt_id,
                          'deploymentRequestRecoveredByReceipt', true
                        ),
                        error_message = NULL,
                        updated_at = now()
                    FROM matched
                    WHERE run.id = matched.run_id
                      AND run.deployment_status <> 'deployed'
                    RETURNING run.id::text
                    """
                ).fetchall()
    except Exception as error:
        if getattr(error, "sqlstate", None) in {"42P01", "42703"}:
            return []
        raise
    return [str(row["id"]) for row in rows]


def prepare_worktree(config: AutoPatchConfig, run: PatchRun) -> tuple[Path, str]:
    return prepare_worktree_for_branch(config, run.id, run.branch_name, run.base_branch, db_run_id=run.id)


def resolve_worktree_base(repo: Path, base: str) -> tuple[str, str]:
    """Fetch and resolve exactly the reviewed branch or commit used by a worktree."""

    if base == "main":
        remote_ref = "refs/remotes/origin/main"
        fetched = run_command(
            [
                "git",
                "fetch",
                "--force",
                "--no-tags",
                "--depth=50",
                "origin",
                f"refs/heads/main:{remote_ref}",
            ],
            cwd=repo,
            timeout_seconds=180,
        )
        if not fetched["ok"]:
            raise RuntimeError(fetched["stderr"] or fetched["stdout"] or "Could not fetch the main branch.")
        resolved = git_output(repo, "rev-parse", "--verify", f"{remote_ref}^{{commit}}")
        if not re.fullmatch(r"[0-9a-f]{40}", resolved):
            raise RuntimeError("The fetched main branch did not resolve to one exact commit.")
        return remote_ref, resolved

    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise RuntimeError("Auto-patch worktrees may be based only on main or one exact commit.")
    fetched = run_command(
        ["git", "fetch", "--force", "--no-tags", "--depth=2", "origin", base],
        cwd=repo,
        timeout_seconds=180,
    )
    if not fetched["ok"]:
        raise RuntimeError(fetched["stderr"] or fetched["stdout"] or "Could not fetch the exact patch commit.")
    resolved = git_output(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    if resolved != base:
        raise RuntimeError("The requested patch commit did not resolve exactly.")
    return base, resolved


def prepare_worktree_for_branch(
    config: AutoPatchConfig,
    worktree_id: str,
    branch_name: str,
    base_branch: str,
    *,
    db_run_id: str | None = None,
) -> tuple[Path, str]:
    ensure_git_safe_directory(config.repo_root)
    config.work_dir.mkdir(parents=True, exist_ok=True)
    remove_existing_worktrees_for_branch(config.repo_root, config.work_dir, branch_name)
    worktree = config.work_dir / worktree_id
    if worktree.exists():
        shutil.rmtree(worktree)
    base_ref, base_sha = resolve_worktree_base(config.repo_root, base_branch)
    result = run_command(
        ["git", "worktree", "add", "-B", branch_name, str(worktree), base_ref],
        cwd=config.repo_root,
        timeout_seconds=120,
    )
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or "Could not create git worktree.")

    root_node_modules = config.repo_root / "node_modules"
    worktree_node_modules = worktree / "node_modules"
    if root_node_modules.exists() and not worktree_node_modules.exists():
        worktree_node_modules.symlink_to(root_node_modules, target_is_directory=True)
    if db_run_id is not None:
        update_run(config, db_run_id, baseSha=base_sha)
    return worktree, base_sha


def worktree_paths_for_branch_from_porcelain(output: str, branch_name: str) -> list[str]:
    target = f"refs/heads/{branch_name}"
    paths: list[str] = []
    current_path: str | None = None
    current_branch: str | None = None
    for line in [*output.splitlines(), ""]:
        if not line:
            if current_path and current_branch == target:
                paths.append(current_path)
            current_path = None
            current_branch = None
            continue
        if line.startswith("worktree "):
            current_path = line.removeprefix("worktree ").strip()
        elif line.startswith("branch "):
            current_branch = line.removeprefix("branch ").strip()
    return paths


def remove_existing_worktrees_for_branch(repo: Path, work_dir: Path, branch_name: str) -> list[str]:
    list_result = run_command(["git", "worktree", "list", "--porcelain"], cwd=repo, timeout_seconds=60)
    if not list_result["ok"]:
        raise RuntimeError(list_result["stderr"] or list_result["stdout"] or "Could not list git worktrees.")
    paths = worktree_paths_for_branch_from_porcelain(str(list_result["stdout"]), branch_name)
    canonical_work_dir = work_dir.resolve(strict=True)
    if canonical_work_dir != Path(os.path.abspath(work_dir)) or not canonical_work_dir.is_dir():
        raise RuntimeError("The automation worktree root is not one canonical directory.")
    for path in paths:
        worktree_path = Path(path)
        if not worktree_path.is_absolute() or worktree_path.parent.resolve(strict=True) != canonical_work_dir:
            raise RuntimeError(f"Refused a registered worktree outside the automation worktree root: {path}")
        remove = run_command(["git", "worktree", "remove", "--force", path], cwd=repo, timeout_seconds=120)
        if not remove["ok"]:
            prune = run_command(["git", "worktree", "prune"], cwd=repo, timeout_seconds=120)
            if not prune["ok"]:
                raise RuntimeError(prune["stderr"] or prune["stdout"] or f"Could not prune stale worktree for {branch_name}.")
            if Path(path).exists():
                raise RuntimeError(remove["stderr"] or remove["stdout"] or f"Could not remove worktree for {branch_name}.")
    return paths


def retained_run_worktree_paths(work_dir: Path, run_id: str) -> tuple[Path, Path]:
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        run_id,
    ):
        raise RuntimeError("Automation worktree cleanup requires one exact run UUID.")
    return work_dir / run_id, work_dir / f"{run_id}-auto-merge"


def remove_retained_run_worktrees(
    config: AutoPatchConfig,
    run_id: str,
    branch_name: str,
) -> list[str]:
    """Remove exact run-owned worktrees, including those registered by a prior release."""

    canonical_work_dir = config.work_dir.resolve(strict=True)
    if canonical_work_dir != Path(os.path.abspath(config.work_dir)) or not canonical_work_dir.is_dir():
        raise RuntimeError("The automation worktree root is not one canonical directory.")
    removed = set(remove_existing_worktrees_for_branch(
        config.repo_root,
        canonical_work_dir,
        branch_name,
    ))
    for candidate in retained_run_worktree_paths(canonical_work_dir, run_id):
        try:
            candidate_stat = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or not stat.S_ISDIR(candidate_stat.st_mode):
            raise RuntimeError(f"Refused an indirect or non-directory automation worktree: {candidate}")
        if candidate.resolve(strict=True).parent != canonical_work_dir:
            raise RuntimeError(f"Refused an automation worktree outside its canonical root: {candidate}")
        shutil.rmtree(candidate)
        removed.add(str(candidate))
    return sorted(removed)


def field_value(payload: dict[str, Any], key: str) -> Any:
    value = payload.get(key)
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


EXAMPLE_GRADE_RE = r"(?:proj\.?s?|[1-9][abc](?:\+)?(?:/[1-9]?[abc]?(?:\+)?)?|[1-9][º°]\+?|[1-9]\+?|V\+?|VIII|VII|VI|IV)"


def quoted_segments(value: str) -> list[str]:
    return [match.strip() for match in re.findall(r"[“\"]([^”\"]+)[”\"]", value) if match.strip()]


def normalize_example_grade(value: str) -> str:
    grade = value.strip().rstrip(".")
    ordinal_match = re.fullmatch(r"(?P<number>[1-9])[º°](?P<plus>\+?)", grade)
    if ordinal_match:
        return f"{ordinal_match.group('number')}{ordinal_match.group('plus')}"
    return grade


def example_placeholder_name(entity_type: str, name: str, label: str | None) -> str:
    if not label or not re.fullmatch(r"[\s?*∗./$%\"'_-]+", name):
        return name
    if entity_type == "boulder_problem":
        return f"Unnamed boulder {label}"
    if entity_type == "sport_route":
        return f"Unnamed route {label}"
    return name


def route_example_expectation(entity_type: str, evidence_text: str | None) -> dict[str, Any]:
    if not evidence_text:
        return {}
    for segment in quoted_segments(evidence_text):
        match = re.search(
            rf"^\s*(?:(?P<label>\d{{1,3}})[\).:-]?\s+)?(?P<name>.+?)(?:\s+[—–-]\s+|\s+)(?P<grade>{EXAMPLE_GRADE_RE})(?=\s|[.,;:]|$)",
            segment,
            re.IGNORECASE,
        )
        if not match:
            continue
        name = re.sub(r"\s+CS$", "", match.group("name").strip(" -:;"), flags=re.IGNORECASE)
        name = example_placeholder_name(entity_type, name, match.groupdict().get("label"))
        if not name:
            continue
        expectation: dict[str, Any] = {"displayName": name[:120]}
        grade = normalize_example_grade(match.group("grade"))
        if grade and not re.fullmatch(r"proj\.?s?", grade, re.IGNORECASE):
            expectation["grade"] = grade
        return expectation
    return {}


def feedback_claim_expectation(evidence_text: str | None) -> dict[str, Any]:
    if not evidence_text:
        return {}
    match = re.search(
        r"\bfor\s+(?P<entity>[a-z_]+)\s+(?P<label>[^:]+):",
        evidence_text,
        re.IGNORECASE,
    )
    if not match:
        return {}
    label = match.group("label").strip(" .")
    if not label or label.lower() == "unnamed parser claim":
        return {}
    expectation: dict[str, Any] = {
        "entityType": match.group("entity").lower(),
        "displayName": label[:120],
    }
    grade_match = re.search(r"\bgrade\s+[\"']?(?P<grade>[0-9][abc](?:\+)?|V\+?|IV|VI|VII|VIII)[\"']?", evidence_text, re.IGNORECASE)
    if grade_match:
        expectation["grade"] = grade_match.group("grade")
    return expectation


def safety_provenance_expectation(evidence_text: str | None) -> dict[str, Any]:
    if not evidence_text:
        return {}
    warnings: list[str] = []
    if re.search(r"\bEXPO!?\b", evidence_text, re.IGNORECASE):
        warnings.append("EXPO")
    if not warnings:
        return {}
    return {"normalizedPayloadContains": {"safetyWarnings": warnings}}


def candidate_expectation(payload: dict[str, Any] | None, fallback_entity_type: str | None, evidence_text: str | None) -> dict[str, Any] | None:
    payload = payload if isinstance(payload, dict) else {}
    feedback_expectation = feedback_claim_expectation(evidence_text)
    entity_type = payload.get("entityType") or fallback_entity_type or feedback_expectation.get("entityType")
    if not isinstance(entity_type, str):
        return None
    expectation: dict[str, Any] = {"entityType": entity_type}
    evidence_expectation = route_example_expectation(entity_type, evidence_text)
    for key in ("name", "title", "description", "note", "sourceLabel", "targetName"):
        value = field_value(payload, key)
        if isinstance(value, str) and value.strip():
            expectation["displayName"] = value.strip()[:120]
            break
    if "displayName" not in expectation and evidence_expectation.get("displayName"):
        expectation["displayName"] = evidence_expectation["displayName"]
    if "displayName" not in expectation and feedback_expectation.get("displayName"):
        expectation["displayName"] = feedback_expectation["displayName"]
    grade = field_value(payload, "grade")
    if grade is not None:
        expectation["grade"] = str(grade)
    elif evidence_expectation.get("grade"):
        expectation["grade"] = evidence_expectation["grade"]
    elif feedback_expectation.get("grade"):
        expectation["grade"] = feedback_expectation["grade"]
    expectation.update(safety_provenance_expectation(evidence_text))
    if not any(key in expectation for key in ("displayName", "grade", "normalizedPayloadContains")):
        return None
    return expectation


def codex_feedback_decision(evidence_text: str | None) -> str | None:
    if not evidence_text:
        return None
    match = re.search(
        r"\bCodex proposal\s+\S+\s+\([^/)]+/(?P<decision>approved|edited|rejected|needs_more_context)\)",
        evidence_text,
        re.IGNORECASE,
    )
    return match.group("decision").lower() if match else None


def expectation_target(row: dict[str, Any]) -> str | None:
    human_status = str(row.get("human_status") or "").lower()
    evidence_text = row.get("evidence_text") if isinstance(row.get("evidence_text"), str) else None
    problem = row.get("problem") if isinstance(row.get("problem"), str) else ""
    decision = codex_feedback_decision(evidence_text)
    if human_status in {"rejected", "ignored"} or decision == "rejected" or "false-positive" in problem.lower():
        return "mustNotInclude"
    if human_status in {"accepted", "useful", "implemented"} or decision in {"approved", "edited", "needs_more_context"}:
        return "mustInclude"
    return None


def expectation_payload(row: dict[str, Any], target: str) -> dict[str, Any] | None:
    key = "current_value_json" if target == "mustNotInclude" else "suggested_value_json"
    value = row.get(key)
    return value if isinstance(value, dict) else None


def load_gap_evidence(config: AutoPatchConfig, run: PatchRun) -> list[dict[str, Any]]:
    with connect(config.database_url) as conn:
        rows = conn.execute(
            """
            SELECT
              e.id::text,
              e.source_kind,
              e.source_id::text,
              e.source_document_id::text,
              e.source_page_id::text,
              e.review_id::text,
              e.parser_version,
              e.component,
              e.human_status,
              e.severity,
              e.finding_type,
              e.entity_type,
              e.evidence_text,
              e.problem,
              e.suggested_rule,
              e.current_value_json,
              e.suggested_value_json,
              d.original_filename,
              d.media_type,
              p.page_number,
              p.width,
              p.height,
              p.image_storage_path,
              p.text_content,
              p.artifact
            FROM parser_gap_evidence e
            JOIN source_documents d ON d.id = e.source_document_id
            LEFT JOIN source_pages p ON p.id = e.source_page_id
            WHERE e.cluster_id = %s
            ORDER BY e.source_document_id, p.page_number NULLS LAST, e.created_at
            """,
            [run.cluster_id],
        ).fetchall()
    return [dict(row) for row in rows]


def export_fixtures(config: AutoPatchConfig, run: PatchRun, worktree: Path) -> list[Path]:
    evidence_rows = load_gap_evidence(config, run)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in evidence_rows:
        source_page_id = str(row.get("source_page_id") or "document")
        key = (str(row["source_document_id"]), source_page_id)
        fixture = grouped.setdefault(
            key,
            {
                "id": f"{run.cluster_id}-{len(grouped) + 1}",
                "parserGapClusterId": run.cluster_id,
                "sourceDocumentId": str(row["source_document_id"]),
                "sourcePageId": row.get("source_page_id"),
                "parserVersion": row.get("parser_version") or run.parser_version_before or DETERMINISTIC_PARSER_VERSION,
                "mediaType": row.get("media_type") or "application/pdf",
                "originalFilename": row.get("original_filename") or "fixture.pdf",
                "page": {
                    "pageNumber": int(row.get("page_number") or 1),
                    "width": row.get("width"),
                    "height": row.get("height"),
                    "imageStoragePath": row.get("image_storage_path"),
                    "text": row.get("text_content") or "",
                    "artifact": row.get("artifact") if isinstance(row.get("artifact"), dict) else {},
                },
                "expected": {
                    "mustInclude": [],
                    "mustNotInclude": [],
                },
                "evidence": [],
            },
        )
        fixture["evidence"].append(
            {
                "id": row.get("id"),
                "sourceKind": row.get("source_kind"),
                "humanStatus": row.get("human_status"),
                "severity": row.get("severity"),
                "findingType": row.get("finding_type"),
                "entityType": row.get("entity_type"),
                "problem": row.get("problem"),
                "suggestedRule": row.get("suggested_rule"),
                "evidenceText": row.get("evidence_text"),
            }
        )
        target = expectation_target(row)
        if target is None:
            continue
        expectation = candidate_expectation(
            expectation_payload(row, target),
            row.get("entity_type") if isinstance(row.get("entity_type"), str) else None,
            row.get("evidence_text") if isinstance(row.get("evidence_text"), str) else None,
        )
        if expectation is None:
            continue
        fixture["expected"][target].append(expectation)

    fixture_dir = worktree / "workers" / "ingestion" / "evals" / "generated"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index, fixture in enumerate(grouped.values(), start=1):
        path = fixture_dir / f"{run.cluster_id}-{index}.json"
        path.write_text(json.dumps(fixture, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        paths.append(path)
    update_run(
        config,
        run.id,
        status="fixtures_generated",
        generatedTestPaths=[str(path.relative_to(worktree)) for path in paths],
    )
    return paths


def eval_report_path(config: AutoPatchConfig, worktree: Path) -> Path:
    config.work_dir.mkdir(parents=True, exist_ok=True)
    return config.work_dir / f"{worktree.name}-eval-report.json"


def _child_mode_bits(path_stat: os.stat_result, child: CodexChildProcessConfig) -> int:
    mode = stat.S_IMODE(path_stat.st_mode)
    if path_stat.st_uid == child.uid:
        return (mode >> 6) & 0o7
    if path_stat.st_gid == child.gid:
        return (mode >> 3) & 0o7
    return mode & 0o7


def _assert_read_only_dependency_node(path: Path, path_stat: os.stat_result, child: CodexChildProcessConfig) -> None:
    if path_stat.st_uid == child.uid:
        raise RuntimeError(f"Verification dependency is owned by the child UID: {path}")
    child_bits = _child_mode_bits(path_stat, child)
    if child_bits & stat.S_IWOTH:
        raise RuntimeError(f"Verification dependency is writable by the child: {path}")
    if stat.S_ISDIR(path_stat.st_mode):
        if child_bits & (stat.S_IROTH | stat.S_IXOTH) != (stat.S_IROTH | stat.S_IXOTH):
            raise RuntimeError(f"Verification dependency directory is not readable by the child: {path}")
    elif stat.S_ISREG(path_stat.st_mode):
        if not child_bits & stat.S_IROTH:
            raise RuntimeError(f"Verification dependency file is not readable by the child: {path}")
    else:
        raise RuntimeError(f"Unsupported verification dependency node: {path}")


def _assert_dependency_ancestors(path: Path, child: CodexChildProcessConfig) -> None:
    for ancestor in path.parents:
        ancestor_stat = ancestor.stat()
        if ancestor_stat.st_uid == child.uid:
            raise RuntimeError(f"Verification dependency ancestor is owned by the child UID: {ancestor}")
        child_bits = _child_mode_bits(ancestor_stat, child)
        writable = bool(child_bits & stat.S_IWOTH)
        sticky = bool(ancestor_stat.st_mode & stat.S_ISVTX)
        if writable and not sticky:
            raise RuntimeError(f"Verification dependency ancestor is writable by the child: {ancestor}")
        if child_bits & (stat.S_IROTH | stat.S_IXOTH) != (stat.S_IROTH | stat.S_IXOTH):
            raise RuntimeError(f"Verification dependency ancestor is not readable by the child: {ancestor}")


def assert_read_only_dependency_tree(root: Path, child: CodexChildProcessConfig) -> Path:
    """Reject dependency inputs the untrusted verification UID could mutate."""

    _assert_dependency_ancestors(root.absolute(), child)
    resolved_root = root.resolve(strict=True)
    _assert_dependency_ancestors(resolved_root, child)
    pending = [resolved_root]
    visited_directories: set[tuple[int, int]] = set()
    while pending:
        path = pending.pop()
        path_stat = path.stat()
        _assert_read_only_dependency_node(path, path_stat, child)
        if not stat.S_ISDIR(path_stat.st_mode):
            continue
        identity = (path_stat.st_dev, path_stat.st_ino)
        if identity in visited_directories:
            continue
        visited_directories.add(identity)
        with os.scandir(path) as entries:
            for entry in entries:
                entry_path = Path(entry.path)
                if entry.is_symlink():
                    resolved = entry_path.resolve(strict=True)
                    _assert_dependency_ancestors(resolved, child)
                    pending.append(resolved)
                else:
                    pending.append(entry_path)
    return resolved_root


VERIFICATION_INHERITED_ENVIRONMENT_KEYS = {
    "PATH",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_COLLATE",
    "LC_MESSAGES",
    "LC_MONETARY",
    "LC_NUMERIC",
    "LC_TIME",
}


def verification_child_environment(
    child: CodexChildProcessConfig,
    isolated_root: Path,
    command_environment: dict[str, str] | None,
) -> dict[str, str]:
    extra = command_environment or {}
    unexpected = set(extra) - {"PYTHONPATH"}
    if unexpected:
        raise RuntimeError(f"Unsupported verification environment key(s): {', '.join(sorted(unexpected))}")
    environment = {
        key: value
        for key, value in child.environment.items()
        if key in VERIFICATION_INHERITED_ENVIRONMENT_KEYS
    }
    environment.update(
        {
            "HOME": str(isolated_root / "home"),
            "TMP": str(isolated_root / "tmp"),
            "TEMP": str(isolated_root / "tmp"),
            "TMPDIR": str(isolated_root / "tmp"),
            "XDG_CACHE_HOME": str(isolated_root / "cache"),
            "NPM_CONFIG_CACHE": str(isolated_root / "cache" / "npm"),
            "NPM_CONFIG_USERCONFIG": "/dev/null",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "ROCKDEV_ISOLATED_VERIFICATION": "1",
            **extra,
        }
    )
    return environment


def resolve_verification_executable(
    command: str,
    environment: dict[str, str],
    child: CodexChildProcessConfig,
) -> str:
    candidate = Path(command)
    if not candidate.is_absolute():
        resolved = shutil.which(command, path=environment.get("PATH"))
        if resolved is None:
            raise RuntimeError(f"Verification executable was not found on the isolated PATH: {command}")
        candidate = Path(resolved)
    candidate = candidate.absolute()
    assert_read_only_dependency_tree(candidate, child)
    return str(candidate)


def prepare_read_only_verification_workspace(workspace: Path) -> None:
    """Expose a controller-owned source snapshot read-only to the child UID."""

    root = workspace.resolve(strict=True)
    if workspace.is_symlink() or not root.is_dir():
        raise RuntimeError(f"Verification workspace must be a real directory: {workspace}")

    paths = [root]
    paths.extend(path for path in root.rglob("*") if not path.is_symlink())
    for path in paths:
        path_stat = path.lstat()
        if stat.S_ISDIR(path_stat.st_mode):
            os.chmod(path, 0o755, follow_symlinks=False)
        elif stat.S_ISREG(path_stat.st_mode):
            executable = bool(stat.S_IMODE(path_stat.st_mode) & 0o111)
            os.chmod(path, 0o555 if executable else 0o444, follow_symlinks=False)
        else:
            raise RuntimeError(f"Unsupported node in verification workspace: {path}")


def verification_commands(
    config: AutoPatchConfig,
    worktree: Path,
    fixture_paths: list[Path],
    *,
    eval_output: Path | None = None,
) -> list[tuple[str, list[str], dict[str, str] | None, int]]:
    python_env = {"PYTHONPATH": str(worktree / "workers" / "ingestion" / "src")}
    fixtures_arg = [str(path) for path in fixture_paths]
    eval_output = eval_output or eval_report_path(config, worktree)
    commands: list[tuple[str, list[str], dict[str, str] | None, int]] = [
        ("worker-tests", [config.python_executable, "-m", "unittest", "discover", "-s", "workers/ingestion/tests"], python_env, 300),
        ("typecheck", ["npm", "run", "typecheck"], None, 600),
        ("js-tests", ["npm", "test"], None, 600),
        ("build", ["npm", "run", "build"], None, 900),
    ]
    if fixture_paths:
        commands.append((
            "parser-eval",
            [
                config.python_executable,
                "-m",
                "climbing_ingest_worker.eval_parser",
                "--fixtures",
                *fixtures_arg,
                "--output",
                str(eval_output),
            ],
            python_env,
            300,
        ))
    return commands


MAX_VERIFICATION_REPORT_BYTES = 16 * 1024 * 1024


def verification_exec_path(config: AutoPatchConfig) -> Path:
    return config.repo_root / "workers" / "ingestion" / "src" / "climbing_ingest_worker" / "verification_exec.py"


def create_child_handoff_file(
    parent: Path,
    child: CodexChildProcessConfig,
    *,
    prefix: str,
    suffix: str,
) -> Path:
    descriptor, raw_path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=parent)
    try:
        os.fchown(descriptor, child.uid, child.gid)
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)
    return Path(raw_path)


def read_child_handoff_file(
    path: Path,
    child: CodexChildProcessConfig,
    *,
    max_bytes: int,
) -> bytes:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        mode = stat.S_IMODE(before.st_mode)
        if not stat.S_ISREG(before.st_mode):
            raise RuntimeError("Child handoff is not a regular file.")
        if before.st_uid != child.uid or before.st_gid != child.gid:
            raise RuntimeError("Child handoff has an unexpected owner.")
        if before.st_nlink != 1:
            raise RuntimeError("Child handoff must have exactly one link.")
        if mode & 0o077:
            raise RuntimeError("Child handoff is accessible outside the child owner.")
        if before.st_size <= 0 or before.st_size > max_bytes:
            raise RuntimeError("Child handoff has an invalid size.")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            payload = handle.read(max_bytes + 1)
        after = os.fstat(descriptor)
        if len(payload) != before.st_size or after.st_size != before.st_size:
            raise RuntimeError("Child handoff changed during controller read.")
        return payload
    finally:
        os.close(descriptor)


def create_verification_report_file(parent: Path, child: CodexChildProcessConfig) -> Path:
    return create_child_handoff_file(
        parent,
        child,
        prefix="eval-report-",
        suffix=".json",
    )


def read_verification_report_file(path: Path, child: CodexChildProcessConfig) -> bytes:
    payload = read_child_handoff_file(
        path,
        child,
        max_bytes=MAX_VERIFICATION_REPORT_BYTES,
    )
    decoded = json.loads(payload.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise RuntimeError("Verification report handoff must contain one JSON object.")
    return payload


def run_verification(config: AutoPatchConfig, worktree: Path, fixture_paths: list[Path], *, full: bool) -> dict[str, Any]:
    child = codex_child_process_config()
    dependency_roots: list[Path] = [worktree]
    git_metadata = config.repo_root / ".git"
    if git_metadata.exists():
        dependency_roots.append(git_metadata)
    venv = config.repo_root / ".venv"
    if venv.exists():
        dependency_roots.append(venv)
    python_path = Path(config.python_executable)
    if python_path.is_absolute() and python_path.exists() and not venv.exists():
        dependency_roots.append(python_path)

    node_modules: Path | None = None
    if full:
        for candidate in (worktree / "node_modules", config.repo_root / "node_modules"):
            if candidate.exists():
                node_modules = candidate
                break
        if node_modules is None:
            raise RuntimeError("Full auto-patch verification requires a read-only node_modules dependency tree.")
        dependency_roots.append(node_modules)

    validated_dependencies = {
        dependency: assert_read_only_dependency_tree(dependency, child)
        for dependency in dependency_roots
    }
    persistent_eval_output = eval_report_path(config, worktree) if fixture_paths else None
    if persistent_eval_output is not None:
        persistent_eval_output.unlink(missing_ok=True)

    command_names = ["worker-tests", "typecheck", "js-tests", "build"] if full else []
    if fixture_paths:
        command_names.append("parser-eval")
    verifier_script = verification_exec_path(config)
    assert_read_only_dependency_tree(verifier_script, child)

    results: list[dict[str, Any]] = []
    report_payload: bytes | None = None
    with tempfile.TemporaryDirectory(prefix="auto-patch-verification-") as temp_dir:
        isolated_root = Path(temp_dir)
        isolated_root.chmod(0o711)
        for index, command_name in enumerate(command_names, start=1):
            command_root = isolated_root / f"{index:02d}-{command_name}"
            isolated_worktree = command_root / "workspace"
            runtime_root = command_root / "runtime"
            copy_codex_patch_workspace(
                worktree,
                isolated_worktree,
                additional_paths=tuple(fixture_paths),
            )
            isolated_fixture_paths = [
                isolated_worktree / path.resolve(strict=True).relative_to(worktree.resolve(strict=True))
                for path in fixture_paths
            ]
            if node_modules is not None:
                (isolated_worktree / "node_modules").symlink_to(
                    validated_dependencies[node_modules],
                    target_is_directory=True,
                )
            for directory in ("home", "tmp", "cache", "cache/npm"):
                (runtime_root / directory).mkdir(parents=True, exist_ok=True)
            if command_name in {"worker-tests", "parser-eval"}:
                prepare_read_only_verification_workspace(isolated_worktree)
            else:
                prepare_codex_workspace(isolated_worktree, child, writable=True)
            prepare_codex_workspace(runtime_root, child, writable=True)

            isolated_eval_output = (
                create_verification_report_file(isolated_root, child)
                if command_name == "parser-eval"
                else isolated_root / "unused-eval-report.json"
            )
            commands = {
                name: (args, command_environment, timeout)
                for name, args, command_environment, timeout in verification_commands(
                    config,
                    isolated_worktree,
                    isolated_fixture_paths,
                    eval_output=isolated_eval_output,
                )
            }
            args, command_environment, timeout = commands[command_name]
            environment = verification_child_environment(child, runtime_root, command_environment)
            executable = resolve_verification_executable(args[0], environment, child)
            launcher = resolve_verification_executable(config.python_executable, environment, child)
            isolated_args = [launcher, "-I", str(verifier_script), "--", executable, *args[1:]]
            try:
                result = run_command(
                    isolated_args,
                    cwd=isolated_worktree,
                    env=environment,
                    inherit_environment=False,
                    user=child.uid,
                    group=child.gid,
                    extra_groups=(),
                    umask=0o077,
                    kill_process_group_on_exit=True,
                    timeout_seconds=timeout,
                )
            finally:
                require_child_uid_reaped(child)
            result["name"] = command_name
            results.append(result)
            if command_name == "parser-eval" and result["ok"]:
                report_payload = read_verification_report_file(isolated_eval_output, child)
            if not result["ok"]:
                break
            shutil.rmtree(command_root)

    if persistent_eval_output is not None and report_payload is not None:
        persistent_eval_output.touch(mode=0o600)
        persistent_eval_output.write_bytes(report_payload)
    return {
        "ok": all(result["ok"] for result in results),
        "commands": results,
    }


def read_eval_report(config: AutoPatchConfig, worktree: Path) -> dict[str, Any]:
    path = eval_report_path(config, worktree)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def changed_files(worktree: Path) -> list[str]:
    output = git_output(worktree, "status", "--short", "--untracked-files=all")
    files: list[str] = []
    seen: set[str] = set()
    for line in output.splitlines():
        if not line.strip():
            continue
        for path in git_status_paths(line):
            if path and path not in seen and not is_runtime_worktree_path(path):
                files.append(path)
                seen.add(path)
    return files


def git_status_paths(line: str) -> list[str]:
    path = line[3:].strip() if len(line) > 2 and line[2] == " " else line[2:].strip()
    if " -> " in path:
        source, destination = path.rsplit(" -> ", 1)
        return [source.strip(), destination.strip()]
    return [path] if path else []


def git_status_path(line: str) -> str:
    paths = git_status_paths(line)
    return paths[-1] if paths else ""


def is_runtime_worktree_path(path: str) -> bool:
    return path == "node_modules" or path.startswith("node_modules/")


def allowed_changed_file(path: str) -> bool:
    return path in AUTO_PATCH_ALLOWED_PATHS or path.startswith("workers/ingestion/evals/generated/")


def enforce_allowed_changes(worktree: Path, files: list[str]) -> None:
    blocked = [path for path in files if not allowed_changed_file(path)]
    if blocked:
        raise RuntimeError(f"Patch touched disallowed path(s): {', '.join(blocked)}")

    canonical_worktree = worktree.resolve(strict=True)
    unsafe: list[str] = []
    for path in files:
        relative = Path(path)
        candidate = worktree / relative
        try:
            metadata = candidate.lstat()
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(canonical_worktree)
        except (FileNotFoundError, OSError, ValueError):
            unsafe.append(path)
            continue
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or candidate.is_symlink()
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or resolved != canonical_worktree / relative
        ):
            unsafe.append(path)
    if unsafe:
        raise RuntimeError(
            "Patch changes must be single-link regular non-symlink files inside the worktree; "
            f"unsafe path(s): {', '.join(unsafe)}"
        )


def read_file_excerpt(worktree: Path, relative_path: str, *, max_chars: int = 18000) -> str:
    path = worktree / relative_path
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) <= max_chars:
        return text
    return text[: max_chars // 2] + "\n\n...[snip]...\n\n" + text[-max_chars // 2 :]


def parser_version_from_tree(worktree: Path) -> str:
    path = worktree / PARSER_VERSION_PATH
    text = path.read_text(encoding="utf-8")
    match = re.search(r"DETERMINISTIC_PARSER_VERSION\s*=\s*['\"]([^'\"]+)['\"]", text)
    if not match:
        raise RuntimeError("Could not read DETERMINISTIC_PARSER_VERSION from parser_version.py.")
    return match.group(1)


def next_parser_version(version: str) -> str:
    match = re.fullmatch(r"(.+-v)(\d+)", version)
    if match:
        return f"{match.group(1)}{int(match.group(2)) + 1}"
    return f"{version}-v2"


def bump_parser_version(worktree: Path, current_version: str) -> str:
    path = worktree / PARSER_VERSION_PATH
    text = path.read_text(encoding="utf-8")
    bumped_version = next_parser_version(current_version)
    updated, count = re.subn(
        r"(DETERMINISTIC_PARSER_VERSION\s*=\s*['\"])([^'\"]+)(['\"])",
        rf"\g<1>{bumped_version}\3",
        text,
        count=1,
    )
    if count != 1:
        raise RuntimeError("Could not bump DETERMINISTIC_PARSER_VERSION in parser_version.py.")
    path.write_text(updated, encoding="utf-8")
    return bumped_version


def enforce_parser_version_bump(run: PatchRun, worktree: Path, files: list[str]) -> str:
    next_version = parser_version_from_tree(worktree)
    if CANDIDATES_PATH in files and next_version == (run.parser_version_before or DETERMINISTIC_PARSER_VERSION):
        raise RuntimeError("Generated parser patch changed candidates.py without bumping DETERMINISTIC_PARSER_VERSION.")
    return next_version


def ensure_parser_version_bump(run: PatchRun, worktree: Path, files: list[str]) -> str:
    current_version = parser_version_from_tree(worktree)
    if CANDIDATES_PATH in files and current_version == (run.parser_version_before or DETERMINISTIC_PARSER_VERSION):
        return bump_parser_version(worktree, current_version)
    return current_version


def shadow_report(baseline_eval: dict[str, Any], patched_eval: dict[str, Any], files: list[str]) -> dict[str, Any]:
    return {
        "mode": "generated-fixture-shadow",
        "changedFiles": files,
        "baseline": {
            "ok": baseline_eval.get("ok"),
            "fixtureCount": baseline_eval.get("fixtureCount"),
            "totals": baseline_eval.get("totals"),
            "entityTypes": baseline_eval.get("entityTypes"),
        },
        "patched": {
            "ok": patched_eval.get("ok"),
            "fixtureCount": patched_eval.get("fixtureCount"),
            "totals": patched_eval.get("totals"),
            "entityTypes": patched_eval.get("entityTypes"),
        },
    }


def build_patch_prompt(
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
    *,
    prior_patch_failure: str | None = None,
) -> str:
    fixture_texts = []
    for path in fixture_paths[:6]:
        fixture_texts.append(path.read_text(encoding="utf-8", errors="replace")[:8000])
    candidates_py = read_file_excerpt(worktree, "workers/ingestion/src/climbing_ingest_worker/candidates.py")
    tests_py = read_file_excerpt(worktree, "workers/ingestion/tests/test_candidates.py", max_chars=10000)
    sections = [
        "Create a minimal deterministic parser patch for this climbing-guide ingestion repository.",
        "Return a unified diff only. Do not include markdown fences or explanation.",
        "Allowed files:",
        "- workers/ingestion/src/climbing_ingest_worker/candidates.py",
        "- workers/ingestion/src/climbing_ingest_worker/parser_version.py",
        "- workers/ingestion/tests/test_candidates.py",
        "- workers/ingestion/evals/generated/*.json",
        "If candidates.py changes, parser_version.py must bump DETERMINISTIC_PARSER_VERSION.",
        "Do not touch DB schema, runtime settings, canonical promotion, dependencies, or unrelated files.",
        f"Parser gap component: {run.component}",
        f"Parser gap key: {run.gap_key}",
        f"Parser gap summary: {run.summary}",
        f"Risk level: {run.risk_level}",
        "Baseline eval report:",
        json.dumps(baseline_report, indent=2)[:12000],
        "Generated fixtures:",
        "\n\n--- fixture ---\n\n".join(fixture_texts),
        "Current candidates.py:",
        candidates_py,
        "Current test_candidates.py:",
        tests_py,
    ]
    if prior_patch_failure:
        sections.extend(
            [
                "Previous generated diff failed git apply validation:",
                prior_patch_failure[:6000],
                "Return a corrected unified diff that applies cleanly to the current files.",
            ]
        )
    return "\n\n".join(sections)


def build_file_replacement_prompt(
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
    *,
    prior_patch_failure: str,
) -> str:
    fixture_texts = []
    for path in fixture_paths[:6]:
        fixture_texts.append(path.read_text(encoding="utf-8", errors="replace")[:8000])
    candidates_py = read_file_excerpt(
        worktree,
        "workers/ingestion/src/climbing_ingest_worker/candidates.py",
        max_chars=120000,
    )
    parser_version_py = read_file_excerpt(worktree, "workers/ingestion/src/climbing_ingest_worker/parser_version.py", max_chars=4000)
    tests_py = read_file_excerpt(worktree, "workers/ingestion/tests/test_candidates.py", max_chars=120000)
    return "\n\n".join(
        [
            "Create a minimal deterministic parser patch for this climbing-guide ingestion repository.",
            "Return strict JSON only. Do not include markdown fences or explanation.",
            'JSON schema: {"files":[{"path":"relative/path.py","content":"full file content"}]}',
            "Include only files that need to change. The content must be the complete replacement content for each file.",
            "The full current contents of each replaceable file are provided below; preserve all unrelated functions, tests, and behavior exactly.",
            "Do not rewrite candidates.py from memory, remove existing parser capabilities, or delete existing tests.",
            "All existing worker tests must continue to pass after these replacements.",
            "Allowed replacement files:",
            "- workers/ingestion/src/climbing_ingest_worker/candidates.py",
            "- workers/ingestion/src/climbing_ingest_worker/parser_version.py",
            "- workers/ingestion/tests/test_candidates.py",
            "If candidates.py changes, parser_version.py must bump DETERMINISTIC_PARSER_VERSION.",
            "Do not touch DB schema, runtime settings, canonical promotion, dependencies, generated fixtures, or unrelated files.",
            f"Parser gap component: {run.component}",
            f"Parser gap key: {run.gap_key}",
            f"Parser gap summary: {run.summary}",
            f"Risk level: {run.risk_level}",
            "Prior unified-diff attempts failed:",
            prior_patch_failure[:6000],
            "Baseline eval report:",
            json.dumps(baseline_report, indent=2)[:12000],
            "Generated fixtures:",
            "\n\n--- fixture ---\n\n".join(fixture_texts),
            "Current parser_version.py:",
            parser_version_py,
            "Current candidates.py:",
            candidates_py,
            "Current test_candidates.py:",
            tests_py,
        ]
    )


def extract_response_text(response: dict[str, Any]) -> str:
    texts: list[str] = []
    output = response.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"])
    if isinstance(response.get("output_text"), str):
        texts.append(response["output_text"])
    return "\n".join(texts).strip()


def normalize_patch_diff(text: str) -> str:
    diff_start = text.find("diff --git ")
    if diff_start >= 0:
        text = text[diff_start:]
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    fence_start = stripped.find("\n```")
    if fence_start >= 0:
        stripped = stripped[:fence_start].rstrip()
    if stripped and not stripped.endswith("\n"):
        stripped += "\n"
    return stripped


def retryable_patch_synthesis_error(message: str) -> bool:
    return "did not return a unified git diff" in message


def codex_output_path(config: AutoPatchConfig, run: PatchRun, artifact_name: str) -> Path:
    config.work_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^a-z0-9_.-]+", "-", artifact_name.lower()).strip("-") or "output"
    return config.work_dir / f"{run.id}-{safe_name}.txt"


CODEX_AUTO_PATCH_PERMISSION_PROFILE = "rockingest-auto-patch"


def codex_permission_profile_override(denied_read_paths: tuple[Path, ...]) -> str:
    if not denied_read_paths:
        raise RuntimeError("The Codex auto-patch profile requires at least one denied credential path.")
    denied = ", ".join(
        f"{json.dumps(str(path.resolve(strict=True)))}=\"deny\""
        for path in denied_read_paths
    )
    return (
        f"permissions.{CODEX_AUTO_PATCH_PERMISSION_PROFILE}="
        "{ extends=\":workspace\", "
        f"filesystem={{ {denied} }}, "
        "network={ enabled=false } }"
    )


def codex_exec_args(
    config: AutoPatchConfig,
    worktree: Path,
    output_path: Path,
    *,
    denied_read_paths: tuple[Path, ...],
) -> list[str]:
    args = [
        *config.codex_command,
        "--ask-for-approval",
        "never",
        "exec",
        "--ignore-user-config",
        "--strict-config",
        "--json",
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'shell_environment_policy={ inherit="all" }',
        "-c",
        f'default_permissions="{CODEX_AUTO_PATCH_PERMISSION_PROFILE}"',
        "-c",
        codex_permission_profile_override(denied_read_paths),
        "--ephemeral",
        "--skip-git-repo-check",
        "-C",
        str(worktree),
        "--output-last-message",
        str(output_path),
    ]
    args.extend(["-m", "gpt-5.6-sol"])
    args.append("-")
    return args


def copy_codex_patch_workspace(
    worktree: Path,
    destination: Path,
    *,
    additional_paths: tuple[Path, ...] = (),
) -> None:
    """Copy tracked source plus explicit fixtures into a disposable workspace."""

    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=worktree,
        check=False,
        capture_output=True,
    )
    if tracked.returncode != 0:
        details = tracked.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(details or "Could not enumerate tracked files for the isolated Codex workspace.")

    relative_paths = {
        Path(raw.decode("utf-8", errors="strict"))
        for raw in tracked.stdout.split(b"\0")
        if raw
    }
    for path in additional_paths:
        if path.is_symlink():
            raise RuntimeError(f"Isolated workspace input must not be a symlink: {path}")
        try:
            relative = path.resolve(strict=True).relative_to(worktree.resolve(strict=True))
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Isolated workspace input is outside the worktree: {path}") from error
        if ".git" in relative.parts or ".codex" in relative.parts or "node_modules" in relative.parts:
            raise RuntimeError(f"Unsafe isolated workspace input: {path}")
        relative_paths.add(relative)

    destination.mkdir(parents=True)
    for relative in sorted(relative_paths, key=lambda path: path.as_posix()):
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"Unsafe tracked path in isolated workspace: {relative}")
        if ".git" in relative.parts or ".codex" in relative.parts or "node_modules" in relative.parts:
            continue
        source = worktree / relative
        if source.is_symlink():
            continue
        source_stat = source.lstat()
        if not stat.S_ISREG(source_stat.st_mode):
            raise RuntimeError(f"Unsupported tracked workspace entry: {relative}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target, follow_symlinks=False)


def stage_codex_home(
    child: CodexChildProcessConfig,
    isolated_root: Path,
) -> dict[str, str]:
    """Create a disposable home from the validated subscription cache."""

    return stage_subscription_codex_home(child, isolated_root)


def run_codex_exec(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    worktree: Path,
    prompt: str,
    *,
    artifact_name: str,
) -> str:
    invocation_run_id = str(uuid4())
    return _run_codex_exec_locked(
        config,
        settings,
        run,
        worktree,
        prompt,
        artifact_name=artifact_name,
        invocation_run_id=invocation_run_id,
    )


def _run_codex_exec_locked(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    worktree: Path,
    prompt: str,
    *,
    artifact_name: str,
    invocation_run_id: str,
) -> str:
    child = codex_child_process_config()
    with tempfile.TemporaryDirectory(prefix="codex-auto-patch-") as temp_dir:
        isolated_root = Path(temp_dir)
        isolated_root.chmod(0o711)
        isolated_worktree = isolated_root / "workspace"
        runtime_root = isolated_root / "runtime"
        copy_codex_patch_workspace(worktree, isolated_worktree)
        child_environment = stage_codex_home(child, runtime_root)
        output_path = create_child_handoff_file(
            isolated_root,
            child,
            prefix="codex-output-",
            suffix=".txt",
        )
        prepare_codex_workspace(isolated_worktree, child, writable=True)
        try:
            result = run_command(
                codex_exec_args(
                    config,
                    isolated_worktree,
                    output_path,
                    denied_read_paths=(
                        Path(child_environment["CODEX_HOME"]),
                        CANONICAL_CODEX_AUTH_FILE.parent,
                    ),
                ),
                cwd=isolated_worktree,
                timeout_seconds=config.codex_timeout_seconds,
                env=child_environment,
                inherit_environment=False,
                user=child.uid,
                group=child.gid,
                extra_groups=(),
                umask=0o077,
                kill_process_group_on_exit=True,
                input_text=prompt,
                max_output_chars=16 * 1024 * 1024,
            )
        finally:
            require_child_uid_reaped(child)
            synchronize_refreshed_codex_auth(child_environment, child)
        if not result["ok"]:
            raise RuntimeError(
                "Codex-local patch synthesis failed: "
                + str(result.get("stderr") or result.get("stdout") or "codex exec failed")
            )
        text = read_child_handoff_file(
            output_path,
            child,
            max_bytes=MAX_VERIFICATION_REPORT_BYTES,
        ).decode("utf-8", errors="replace")
    if not text.strip():
        raise RuntimeError("Codex-local patch synthesis returned an empty response.")
    artifact_path = codex_output_path(config, run, artifact_name)
    artifact_path.unlink(missing_ok=True)
    artifact_path.touch(mode=0o600)
    artifact_path.write_text(text, encoding="utf-8")
    return text.strip()


def extract_json_object_text(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("Patch synthesis fallback did not return a JSON object.")
    return stripped[start : end + 1]


def parse_file_replacements(text: str) -> list[FileReplacement]:
    try:
        payload = json.loads(extract_json_object_text(text))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Patch synthesis fallback returned invalid JSON: {error}") from error
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list) or not files:
        raise RuntimeError("Patch synthesis fallback returned no file replacements.")
    replacements: list[FileReplacement] = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("content"), str):
            raise RuntimeError("Patch synthesis fallback returned an invalid file replacement.")
        replacements.append(FileReplacement(path=item["path"], content=item["content"]))
    return replacements


def synthesize_patch(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
    *,
    prior_patch_failure: str | None = None,
) -> str:
    prompt = build_patch_prompt(
        run,
        fixture_paths,
        worktree,
        baseline_report,
        prior_patch_failure=prior_patch_failure,
    )
    response_text = run_codex_exec(
        config,
        settings,
        run,
        worktree,
        prompt,
        artifact_name="codex-diff",
    )
    diff = normalize_patch_diff(response_text)
    if not diff.startswith("diff --git "):
        raise RuntimeError("Codex-local patch synthesis did not return a unified git diff.")
    return diff


def synthesize_file_replacements(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
    *,
    prior_patch_failure: str,
) -> list[FileReplacement]:
    prompt = build_file_replacement_prompt(
        run,
        fixture_paths,
        worktree,
        baseline_report,
        prior_patch_failure=prior_patch_failure,
    )
    response_text = run_codex_exec(
        config,
        settings,
        run,
        worktree,
        prompt,
        artifact_name="codex-file-replacements",
    )
    return parse_file_replacements(response_text)


def apply_patch_diff(worktree: Path, diff: str) -> None:
    patch_path = worktree / ".auto-patch.diff"
    patch_path.write_text(diff, encoding="utf-8")
    try:
        check = run_command(git_apply_check_args(patch_path), cwd=worktree, timeout_seconds=60)
        if not check["ok"]:
            raise RuntimeError(check["stderr"] or check["stdout"] or "Generated patch did not apply.")
        result = run_command(git_apply_args(patch_path), cwd=worktree, timeout_seconds=60)
        if not result["ok"]:
            raise RuntimeError(result["stderr"] or result["stdout"] or "Generated patch did not apply.")
    finally:
        patch_path.unlink(missing_ok=True)


def git_apply_check_args(patch_path: Path) -> list[str]:
    return ["git", "apply", "--recount", "--check", str(patch_path)]


def git_apply_args(patch_path: Path) -> list[str]:
    return ["git", "apply", "--recount", "--whitespace=fix", str(patch_path)]


def validate_replacement_path(path: str) -> None:
    parts = Path(path).parts
    if Path(path).is_absolute() or ".." in parts or path not in AUTO_PATCH_ALLOWED_PATHS:
        raise RuntimeError(f"Patch synthesis fallback touched disallowed path: {path}")


def apply_file_replacements(worktree: Path, replacements: list[FileReplacement]) -> None:
    canonical_worktree = worktree.resolve(strict=True)
    replacement_paths = [replacement.path for replacement in replacements]
    if len(replacement_paths) != len(set(replacement_paths)):
        raise RuntimeError("Patch synthesis fallback returned duplicate file replacements.")
    for replacement in replacements:
        validate_replacement_path(replacement.path)
    for replacement in replacements:
        relative = Path(replacement.path)
        target = canonical_worktree / relative
        try:
            resolved_parent = target.parent.resolve(strict=True)
        except OSError as error:
            raise RuntimeError(f"Patch replacement parent is unavailable: {replacement.path}") from error
        if resolved_parent != canonical_worktree / relative.parent:
            raise RuntimeError(f"Patch replacement parent escapes the worktree: {replacement.path}")
        try:
            target_stat = target.lstat()
        except FileNotFoundError:
            target_stat = None
        if target_stat is not None and (
            target.is_symlink()
            or not stat.S_ISREG(target_stat.st_mode)
            or target_stat.st_nlink != 1
        ):
            raise RuntimeError(f"Patch replacement target is not a safe regular file: {replacement.path}")

        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".auto-patch-replacement-",
            dir=resolved_parent,
        )
        temporary = Path(temporary_path)
        try:
            os.fchmod(descriptor, 0o644)
            with os.fdopen(descriptor, "w", encoding="utf-8", closefd=True) as handle:
                descriptor = -1
                handle.write(replacement.content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)


def synthesize_and_apply_patch(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
) -> str:
    prior_patch_failure: str | None = None
    last_error: str | None = None
    for attempt in range(1, PATCH_SYNTHESIS_MAX_ATTEMPTS + 1):
        try:
            diff = synthesize_patch(
                config,
                settings,
                run,
                fixture_paths,
                worktree,
                baseline_report,
                prior_patch_failure=prior_patch_failure,
            )
        except RuntimeError as error:
            last_error = str(error)
            if not retryable_patch_synthesis_error(last_error):
                raise
            prior_patch_failure = "\n\n".join(
                [
                    f"Attempt {attempt} failed with:",
                    last_error[:3000],
                    "The response did not contain a valid unified diff beginning with 'diff --git '.",
                ]
            )
            continue
        try:
            apply_patch_diff(worktree, diff)
            return diff
        except RuntimeError as error:
            last_error = str(error)
            prior_patch_failure = "\n\n".join(
                [
                    f"Attempt {attempt} failed with:",
                    last_error[:3000],
                    "Generated diff excerpt:",
                    diff[:3000],
                ]
            )
    replacements = synthesize_file_replacements(
        config,
        settings,
        run,
        fixture_paths,
        worktree,
        baseline_report,
        prior_patch_failure=prior_patch_failure or str(last_error or "Generated diff attempts failed."),
    )
    apply_file_replacements(worktree, replacements)
    return "file replacements"


def codex_patch_context(
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schemaVersion": "codex-parser-patch-context-v1",
        "provider": "codex-local",
        "instructions": (
            "Use local Codex to produce a minimal parser patch. Change only the allowed parser files, "
            "bump the deterministic parser version when parser code changes, and run the generated fixtures "
            "before importing or committing the patch."
        ),
        "run": {
            "id": run.id,
            "clusterId": run.cluster_id,
            "component": run.component,
            "gapKey": run.gap_key,
            "summary": run.summary,
            "riskLevel": run.risk_level,
            "parserVersionBefore": run.parser_version_before,
        },
        "allowedPaths": sorted(AUTO_PATCH_ALLOWED_PATHS),
        "fixturePaths": [str(path.relative_to(worktree)) if path.is_relative_to(worktree) else str(path) for path in fixture_paths],
        "baselineReport": baseline_report,
        "prompt": build_patch_prompt(run, fixture_paths, worktree, baseline_report),
    }


def commit_verified_changes(config: AutoPatchConfig, run: PatchRun, worktree: Path, files: list[str]) -> str:
    enforce_allowed_changes(worktree, files)
    for path in files:
        result = run_command(["git", "add", path], cwd=worktree, timeout_seconds=60)
        if not result["ok"]:
            raise RuntimeError(result["stderr"] or result["stdout"] or f"Could not stage {path}")
    message = f"Improve parser for gap {run.cluster_id[:8]}"
    result = run_command(["git", "commit", "-m", message], cwd=worktree, timeout_seconds=120)
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or "Could not commit auto patch.")
    return git_output(worktree, "rev-parse", "HEAD")


def maybe_open_pr(
    config: AutoPatchConfig,
    settings: AutoPatchRuntimeSettings,
    run: PatchRun,
    worktree: Path,
    verification: dict[str, Any],
    expected_head_commit: str,
) -> tuple[str | None, bool, str | None]:
    if not settings.open_pr:
        return None, False, None
    parser_version_after = parser_version_from_tree(worktree)
    push = run_command(["git", "push", "-u", "origin", run.branch_name], cwd=worktree, timeout_seconds=180)
    if not push["ok"]:
        raise RuntimeError(push["stderr"] or push["stdout"] or "Could not push auto-patch branch.")
    body = "\n".join(
        [
            f"Parser gap: `{run.cluster_id}`",
            "",
            run.summary,
            "",
            f"Risk level: `{run.risk_level}`",
            f"Parser version before: `{run.parser_version_before}`",
            f"Parser version after: `{parser_version_after}`",
            "",
            "Verification:",
            "```json",
            json.dumps({"ok": verification.get("ok")}, indent=2),
            "```",
        ]
    )
    create_args = [
        "gh",
        "pr",
        "create",
        "--base",
        run.base_branch,
        "--head",
        run.branch_name,
        "--title",
        f"Improve parser for gap {run.cluster_id[:8]}",
        "--body",
        body,
    ]
    should_auto_merge = (
        settings.auto_merge_enabled
        and run.approved_for_auto_merge
        and run.risk_level == "low"
    )
    if not should_auto_merge:
        create_args.insert(3, "--draft")
    result = run_command(
        create_args,
        cwd=worktree,
        timeout_seconds=120,
    )
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or "Could not open PR.")
    pr_url = require_trusted_pull_request_url(str(result["stdout"]).strip().splitlines()[-1])
    if not should_auto_merge:
        return pr_url, False, None

    checks = run_command(
        ["gh", "pr", "checks", pr_url, "--required", "--watch", "--fail-fast"],
        cwd=worktree,
        timeout_seconds=1800,
    )
    if not checks["ok"]:
        raise RuntimeError(checks["stderr"] or checks["stdout"] or "Required PR checks did not pass.")
    merge = run_command(
        github_pr_merge_args(pr_url, expected_head_commit),
        cwd=worktree,
        timeout_seconds=180,
    )
    if not merge["ok"]:
        raise RuntimeError(merge["stderr"] or merge["stdout"] or "Could not auto-merge PR.")
    return pr_url, True, merged_pr_commit_sha(worktree, pr_url, expected_head_commit)


def merged_pr_commit_sha(worktree: Path, pr_url: str, expected_head_commit: str) -> str:
    merge_args = github_pr_merge_args(pr_url, expected_head_commit)
    pr_url = merge_args[3]
    result = run_command(
        ["gh", "pr", "view", pr_url, "--json", "state,mergeCommit,headRefOid"],
        cwd=worktree,
        timeout_seconds=60,
    )
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or "Could not resolve merged PR commit.")
    try:
        payload = json.loads(str(result["stdout"]))
    except (TypeError, ValueError) as error:
        raise RuntimeError("GitHub returned invalid merged PR metadata.") from error
    state = payload.get("state") if isinstance(payload, dict) else None
    head_commit = payload.get("headRefOid") if isinstance(payload, dict) else None
    merge_commit = payload.get("mergeCommit") if isinstance(payload, dict) else None
    commit_sha = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
    if head_commit != expected_head_commit:
        raise RuntimeError("Pull request head drifted from the exact verified commit.")
    if state != "MERGED" or not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise RuntimeError("Pull request did not resolve to one exact merged commit.")
    return commit_sha


def github_pr_merge_args(pr_url: str, expected_head_commit: str) -> list[str]:
    trusted_pr_url = require_trusted_pull_request_url(pr_url)
    if not re.fullmatch(r"[0-9a-f]{40}", expected_head_commit):
        raise RuntimeError("Pull request merge requires one exact verified head commit.")
    return [
        "gh",
        "pr",
        "merge",
        trusted_pr_url,
        "--squash",
        "--match-head-commit",
        expected_head_commit,
    ]


def merge_existing_pr(worktree: Path, pr_url: str, expected_head_commit: str) -> str:
    merge_args = github_pr_merge_args(pr_url, expected_head_commit)
    pr_url = merge_args[3]
    merged_identity = run_command(
        ["gh", "pr", "view", pr_url, "--json", "state,mergeCommit,headRefOid"],
        cwd=worktree,
        timeout_seconds=60,
    )
    if not merged_identity["ok"]:
        raise RuntimeError(
            merged_identity["stderr"]
            or merged_identity["stdout"]
            or "Could not inspect pull request merge state."
        )
    try:
        merged_payload = json.loads(str(merged_identity["stdout"]))
    except (TypeError, ValueError) as error:
        raise RuntimeError("GitHub returned invalid pull request metadata.") from error
    head_commit = merged_payload.get("headRefOid") if isinstance(merged_payload, dict) else None
    if head_commit != expected_head_commit:
        raise RuntimeError("Pull request head drifted from the exact verified commit.")
    if isinstance(merged_payload, dict) and merged_payload.get("state") == "MERGED":
        merge_commit = merged_payload.get("mergeCommit")
        merged_sha = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
        if isinstance(merged_sha, str) and re.fullmatch(r"[0-9a-f]{40}", merged_sha):
            return merged_sha
        raise RuntimeError("Merged pull request did not expose one exact merge commit.")
    if not isinstance(merged_payload, dict) or merged_payload.get("state") != "OPEN":
        raise RuntimeError("Pull request is neither open nor already merged.")

    ready = run_command(["gh", "pr", "ready", pr_url], cwd=worktree, timeout_seconds=60)
    if not ready["ok"] and "already" not in str(ready["stderr"]).lower():
        # `gh pr merge` returns a clearer error for non-mergeable PRs; readiness is best effort.
        pass
    checks = run_command(
        ["gh", "pr", "checks", pr_url, "--required", "--watch", "--fail-fast"],
        cwd=worktree,
        timeout_seconds=1800,
    )
    if not checks["ok"]:
        raise RuntimeError(checks["stderr"] or checks["stdout"] or "Required PR checks did not pass.")
    merge = run_command(
        merge_args,
        cwd=worktree,
        timeout_seconds=180,
    )
    if not merge["ok"]:
        raise RuntimeError(merge["stderr"] or merge["stdout"] or "Could not auto-merge PR.")
    return merged_pr_commit_sha(worktree, pr_url, expected_head_commit)


def fixture_paths_in_worktree(worktree: Path, relative_paths: list[str]) -> list[Path]:
    paths = [worktree / path for path in relative_paths if path]
    return [path for path in paths if path.exists()]


def process_rollback_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun) -> None:
    if not run.commit_sha or not re.fullmatch(r"[0-9a-f]{40}", run.commit_sha):
        complete_run(config, run.id, "failed", errorMessage="Rollback requested but the patch run has no exact merged commit.")
        return

    rollback_branch = f"auto/rollback/{run.cluster_id[:8]}/{run.id[:8]}"
    worktree: Path | None = None
    try:
        worktree, _base_sha = prepare_worktree_for_branch(config, f"{run.id}-rollback", rollback_branch, run.base_branch)
        fetched = run_command(
            ["git", "fetch", "--force", "--no-tags", "--depth=2", "origin", run.commit_sha],
            cwd=worktree,
            timeout_seconds=180,
        )
        if not fetched["ok"]:
            raise RuntimeError(fetched["stderr"] or fetched["stdout"] or "Could not fetch the merged patch commit.")
        resolved_commit = git_output(worktree, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
        if resolved_commit != run.commit_sha:
            raise RuntimeError("The fetched rollback target did not resolve to the exact merged patch commit.")
        revert = run_command(["git", "revert", "--no-commit", run.commit_sha], cwd=worktree, timeout_seconds=120)
        if not revert["ok"]:
            raise RuntimeError(revert["stderr"] or revert["stdout"] or "Could not revert auto-patch commit.")

        files = changed_files(worktree)
        verification = run_verification(config, worktree, fixture_paths_in_worktree(worktree, run.generated_test_paths), full=True)
        if not verification["ok"]:
            raise RuntimeError("Rollback failed verification.")

        for path in files:
            result = run_command(["git", "add", path], cwd=worktree, timeout_seconds=60)
            if not result["ok"]:
                raise RuntimeError(result["stderr"] or result["stdout"] or f"Could not stage rollback file {path}")
        commit = run_command(["git", "commit", "-m", f"Roll back parser patch {run.id[:8]}"], cwd=worktree, timeout_seconds=120)
        if not commit["ok"]:
            raise RuntimeError(commit["stderr"] or commit["stdout"] or "Could not commit rollback.")
        rollback_sha = git_output(worktree, "rev-parse", "HEAD")

        pr_url: str | None = None
        if settings.open_pr:
            push = run_command(["git", "push", "-u", "origin", rollback_branch], cwd=worktree, timeout_seconds=180)
            if not push["ok"]:
                raise RuntimeError(push["stderr"] or push["stdout"] or "Could not push rollback branch.")
            body = f"Rollback for auto patch run `{run.id}`.\n\nOriginal commit: `{run.commit_sha}`"
            create = run_command(
                [
                    "gh",
                    "pr",
                    "create",
                    "--draft",
                    "--base",
                    run.base_branch,
                    "--head",
                    rollback_branch,
                    "--title",
                    f"Roll back parser patch {run.id[:8]}",
                    "--body",
                    body,
                ],
                cwd=worktree,
                timeout_seconds=120,
            )
            if not create["ok"]:
                raise RuntimeError(create["stderr"] or create["stdout"] or "Could not open rollback PR.")
            pr_url = require_trusted_pull_request_url(
                str(create["stdout"]).strip().splitlines()[-1]
            )

        complete_run(
            config,
            run.id,
            "rolled_back",
            rollbackCommitSha=rollback_sha,
            rollbackReport={"verification": verification, "changedFiles": files, "branchName": rollback_branch, "prUrl": pr_url},
            errorMessage=None,
        )
        mark_cluster_status(config, run.cluster_id, "superseded", pr_url=pr_url)
    except Exception as error:
        complete_run(config, run.id, "failed", errorMessage=str(error))
    finally:
        if worktree is not None and worktree.exists():
            remove = run_command(["git", "worktree", "remove", "--force", str(worktree)], cwd=config.repo_root, timeout_seconds=120)
            if not remove["ok"]:
                shutil.rmtree(worktree, ignore_errors=True)


def process_auto_merge_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun) -> None:
    if not settings.auto_merge_enabled:
        complete_run(config, run.id, "failed", errorMessage="Auto-merge was queued, but autoPatch.autoMergeEnabled is false.")
        return
    if not run.approved_for_auto_merge:
        complete_run(config, run.id, "failed", errorMessage="Auto-merge requires explicit approval.")
        return
    if run.risk_level != "low":
        complete_run(config, run.id, "failed", errorMessage="Only low-risk parser changes may auto-merge.")
        return
    if not run.commit_sha:
        complete_run(config, run.id, "failed", errorMessage="Auto-merge requested but the patch run has no commit_sha.")
        return

    worktree: Path | None = None
    retain_worktree_for_receipt = run.pr_url is not None
    try:
        worktree, _base_sha = prepare_worktree_for_branch(
            config,
            f"{run.id}-auto-merge",
            run.branch_name,
            run.commit_sha,
        )
        fixture_paths = fixture_paths_in_worktree(worktree, run.generated_test_paths)
        verification = run_verification(config, worktree, fixture_paths, full=True)
        if not verification["ok"]:
            raise RuntimeError("Auto-merge verification failed.")
        files = changed_files(worktree)
        if files:
            raise RuntimeError(f"Auto-merge verification left uncommitted changes: {', '.join(files)}")

        pr_url = run.pr_url
        local_merge_without_pr = settings.local_merge_enabled and not settings.open_pr
        merged_commit_sha: str | None = None
        if pr_url:
            merged_commit_sha = merge_existing_pr(worktree, pr_url, run.commit_sha)
            merged = True
        elif local_merge_without_pr:
            merged_commit_sha = run.commit_sha
            merged = True
        else:
            pr_url, merged, merged_commit_sha = maybe_open_pr(
                config,
                settings,
                run,
                worktree,
                verification,
                run.commit_sha,
            )
            retain_worktree_for_receipt = pr_url is not None
        if not merged or not merged_commit_sha:
            raise RuntimeError("Auto-merge did not produce a merged local or pull-request result.")

        complete_run(
            config,
            run.id,
            "merged",
            commitSha=merged_commit_sha,
            prUrl=pr_url,
            verificationReport={
                **load_run_json_field(config, run.id, "verification_report_json"),
                "autoMerge": verification,
                "mergeIdentity": {
                    "patchCommitSha": run.commit_sha,
                    "mergedCommitSha": merged_commit_sha,
                },
            },
            evalReport=read_eval_report(config, worktree),
            errorMessage=None,
        )
        maybe_request_deployment(config, run, commit_sha=merged_commit_sha, pr_url=pr_url)
        mark_cluster_status(config, run.cluster_id, "merged", pr_url=pr_url)
    except Exception as error:
        complete_run(config, run.id, "failed", errorMessage=str(error))
    finally:
        if not retain_worktree_for_receipt and worktree is not None and worktree.exists():
            remove = run_command(["git", "worktree", "remove", "--force", str(worktree)], cwd=config.repo_root, timeout_seconds=120)
            if not remove["ok"]:
                shutil.rmtree(worktree, ignore_errors=True)


def process_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun) -> None:
    worktree: Path | None = None
    retain_worktree_for_receipt = False
    try:
        worktree, _base_sha = prepare_worktree(config, run)
        fixture_paths = export_fixtures(config, run, worktree)
        if not fixture_paths:
            complete_run(
                config,
                run.id,
                "failed",
                errorMessage="No parser-gap evidence rows were available to generate fixtures.",
            )
            mark_cluster_status(config, run.cluster_id, "eligible")
            return

        update_run(config, run.id, status="verifying")
        baseline_report = run_verification(config, worktree, fixture_paths, full=False)
        eval_report = read_eval_report(config, worktree)
        update_run(
            config,
            run.id,
            evalReport=eval_report,
            verificationReport={"baseline": baseline_report},
            changedFilePaths=changed_files(worktree),
        )
        if baseline_report["ok"]:
            complete_run(
                config,
                run.id,
                "verified",
                parserVersionAfter=DETERMINISTIC_PARSER_VERSION,
                errorMessage=None,
            )
            mark_cluster_status(config, run.cluster_id, "superseded")
            return

        update_run(
            config,
            run.id,
            status="patch_required",
            verificationReport={"baseline": baseline_report},
            changedFilePaths=changed_files(worktree),
        )
        write_auto_patch_campaign_event(
            config,
            run.id,
            event_type="auto_patch_synthesis_started",
            status="running",
            message="Codex is synthesizing a parser patch for this page.",
            payload={
                "runId": run.id,
                "clusterId": run.cluster_id,
                "component": run.component,
                "gapKey": run.gap_key,
                "timeoutSeconds": config.codex_timeout_seconds,
            },
        )
        synthesize_and_apply_patch(config, settings, run, fixture_paths, worktree, baseline_report)
        files = changed_files(worktree)
        enforce_allowed_changes(worktree, files)
        parser_version_after = ensure_parser_version_bump(run, worktree, files)
        files = changed_files(worktree)
        enforce_allowed_changes(worktree, files)
        update_run(config, run.id, status="patched", changedFilePaths=files)

        verification = run_verification(config, worktree, fixture_paths, full=True)
        patched_eval_report = read_eval_report(config, worktree)
        shadow = shadow_report(eval_report, patched_eval_report, changed_files(worktree)) if settings.shadow_mode_enabled else {}
        update_run(
            config,
            run.id,
            testReport=verification,
            evalReport=patched_eval_report,
            verificationReport={"baseline": baseline_report, "patched": verification},
            shadowReport=shadow,
            changedFilePaths=changed_files(worktree),
        )
        if not verification["ok"]:
            raise RuntimeError("Generated patch failed verification.")

        commit_sha = commit_verified_changes(config, run, worktree, changed_files(worktree))
        pr_url, merged, merged_commit_sha = maybe_open_pr(
            config,
            settings,
            run,
            worktree,
            verification,
            commit_sha,
        )
        retain_worktree_for_receipt = pr_url is not None
        if merged:
            if not merged_commit_sha:
                raise RuntimeError("Merged pull request did not provide an exact merge commit.")
            complete_run(
                config,
                run.id,
                "merged",
                commitSha=merged_commit_sha,
                prUrl=pr_url,
                parserVersionAfter=parser_version_after,
                verificationReport={
                    **load_run_json_field(config, run.id, "verification_report_json"),
                    "mergeIdentity": {
                        "patchCommitSha": commit_sha,
                        "mergedCommitSha": merged_commit_sha,
                    },
                },
                errorMessage=None,
            )
            maybe_request_deployment(config, run, commit_sha=merged_commit_sha, pr_url=pr_url)
            mark_cluster_status(config, run.cluster_id, "merged", pr_url=pr_url)
        elif pr_url:
            complete_run(
                config,
                run.id,
                "pr_opened",
                commitSha=commit_sha,
                prUrl=pr_url,
                parserVersionAfter=parser_version_after,
                errorMessage=None,
            )
            mark_cluster_status(config, run.cluster_id, "pr_opened", pr_url=pr_url)
        elif should_queue_local_merge(settings, run):
            update_run(
                config,
                run.id,
                status="auto_merge_queued",
                commitSha=commit_sha,
                parserVersionAfter=parser_version_after,
                errorMessage=None,
            )
        else:
            complete_run(
                config,
                run.id,
                "verified",
                commitSha=commit_sha,
                parserVersionAfter=parser_version_after,
                errorMessage=None,
            )
            mark_cluster_status(config, run.cluster_id, "patching")
    except Exception as error:
        error_code = sanitized_error_code(error)
        if error_code in {"subscription_rate_limited", "codex_auth_unavailable"}:
            update_run(config, run.id, status="queued", errorMessage=error_code)
            mark_cluster_status(config, run.cluster_id, "patching")
        else:
            complete_run(config, run.id, "failed", errorMessage=error_code)
            mark_cluster_status(config, run.cluster_id, "eligible")
        raise
    finally:
        if not retain_worktree_for_receipt and worktree is not None and worktree.exists():
            remove = run_command(["git", "worktree", "remove", "--force", str(worktree)], cwd=config.repo_root, timeout_seconds=120)
            if not remove["ok"]:
                shutil.rmtree(worktree, ignore_errors=True)


def is_cleanup_safe_automation_branch(branch_name: str) -> bool:
    return (
        re.fullmatch(r"auto/parser-gap/[a-z0-9][a-z0-9._/-]{0,180}", branch_name) is not None
        and ".." not in branch_name
        and "//" not in branch_name
    )


def cleanup_deployed_remote_branches(config: AutoPatchConfig) -> list[str]:
    """Delete only branches whose successful deployment receipt is sealed."""

    try:
        with connect(config.database_url) as conn:
            rows = conn.execute(
                """
                SELECT r.id, r.branch_name
                FROM auto_patch_runs r
                JOIN deployment_receipts receipt ON receipt.id = r.deployment_receipt_id
                WHERE r.status = 'merged'
                  AND r.deployment_status = 'deployed'
                  AND NOT (r.deployment_report_json ? 'remoteAutomationBranchDeletedAt')
                ORDER BY receipt.deployed_at, r.id
                LIMIT 20
                """
            ).fetchall()
    except Exception as error:
        if getattr(error, "sqlstate", None) in {"42P01", "42703"}:
            return []
        raise

    cleaned: list[str] = []
    for row in rows:
        run_id = str(row["id"])
        branch_name = str(row["branch_name"])
        if not is_cleanup_safe_automation_branch(branch_name):
            raise RuntimeError(f"Refused unsafe deployed automation branch: {branch_name}")
        removed_worktrees = remove_retained_run_worktrees(config, run_id, branch_name)
        remote = run_command(
            ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch_name}"],
            cwd=config.repo_root,
            timeout_seconds=120,
        )
        if not remote["ok"]:
            raise RuntimeError(remote["stderr"] or "Could not inspect the deployed automation branch.")
        branch_existed = bool(str(remote["stdout"]).strip())
        if branch_existed:
            deleted = run_command(
                ["git", "push", "origin", "--delete", branch_name],
                cwd=config.repo_root,
                timeout_seconds=180,
            )
            if not deleted["ok"]:
                raise RuntimeError(deleted["stderr"] or "Could not delete the deployed automation branch.")
        with connect(config.database_url) as conn:
            with conn.transaction():
                updated = conn.execute(
                    """
                    UPDATE auto_patch_runs
                    SET deployment_report_json = deployment_report_json || jsonb_build_object(
                          'remoteAutomationBranch', %s,
                          'remoteAutomationBranchExisted', %s,
                          'remoteAutomationBranchDeletedAt', to_jsonb(now()),
                          'localAutomationWorktreesRemoved', %s
                        ),
                        updated_at = now()
                    WHERE id = %s
                      AND deployment_status = 'deployed'
                      AND deployment_receipt_id IS NOT NULL
                    RETURNING id
                    """,
                    [branch_name, branch_existed, len(removed_worktrees), run_id],
                ).fetchone()
                if updated is None:
                    raise RuntimeError("Deployment receipt disappeared during automation branch cleanup.")
        cleaned.append(branch_name)
    return cleaned


def run_loop(config: AutoPatchConfig) -> None:
    requeued = requeue_interrupted_runs(config)
    if requeued:
        print(f"Requeued {len(requeued)} interrupted auto-patch run(s).", flush=True)
    requeue_interrupted_jobs(config.database_url, "parser_patch")
    last_pause_reason: str | None = None
    while True:
        try:
            reconciled_pull_requests = reconcile_open_pull_requests(config)
            if reconciled_pull_requests:
                print(
                    f"Reconciled {len(reconciled_pull_requests)} human-reviewed pull request(s).",
                    flush=True,
                )
        except Exception as error:
            print(f"Deferred human-reviewed pull request reconciliation: {error}", flush=True)
        try:
            reconciled_receipts = reconcile_deployment_receipts(config)
            if reconciled_receipts:
                print(
                    f"Recovered {len(reconciled_receipts)} sealed parser deployment receipt(s).",
                    flush=True,
                )
        except Exception as error:
            print(f"Deferred parser deployment receipt reconciliation: {error}", flush=True)
        try:
            retried_deployments = retry_unrequested_merged_deployments(config)
            if retried_deployments:
                print(
                    f"Recovered {len(retried_deployments)} missed parser-patch deployment request(s).",
                    flush=True,
                )
        except Exception as error:
            print(f"Deferred parser-patch deployment request reconciliation: {error}", flush=True)
        try:
            cleaned_branches = cleanup_deployed_remote_branches(config)
            if cleaned_branches:
                print(
                    f"Deleted {len(cleaned_branches)} deployment-receipted automation branch(es).",
                    flush=True,
                )
        except Exception as error:
            print(f"Deferred deployed automation branch cleanup: {error}", flush=True)
        settings = read_auto_patch_settings(config)
        pause_reason = automation_pause_reason(
            safe_mode_enabled=settings.automation_safe_mode_enabled,
            safe_mode_reason=settings.automation_safe_mode_reason,
            max_host_load_1m=settings.automation_max_host_load_1m,
            min_available_memory_mb=settings.automation_min_available_memory_mb,
        )
        if pause_reason:
            if pause_reason != last_pause_reason:
                print(f"Auto-patch automation paused: {pause_reason}", flush=True)
                record_host_pressure_pause(config.database_url, "parser_patch")
                last_pause_reason = pause_reason
            if config.run_once:
                return
            time.sleep(settings.poll_interval_seconds)
            continue
        last_pause_reason = None

        maintenance_run = claim_next_run(config, settings, include_queued=False)
        if maintenance_run is not None:
            with heavy_job_lease(
                config.database_url,
                workload="parser_patch",
                run_id=maintenance_run.id,
            ) as acquired:
                if not acquired:
                    if not requeue_deferred_claim(config, maintenance_run):
                        raise RuntimeError(
                            f"Could not restore deferred auto-patch run {maintenance_run.id} "
                            f"to {maintenance_run.status}."
                        )
                    record_host_pressure_pause(config.database_url, "parser_patch")
                elif maintenance_run.status == "rollback_queued":
                    process_rollback_run(config, settings, maintenance_run)
                else:
                    process_auto_merge_run(config, settings, maintenance_run)
            if config.run_once:
                return
            if not acquired:
                time.sleep(settings.poll_interval_seconds)
            continue

        auto_queue_next_eligible_run(config, settings)
        enqueue_pending_parser_patch_jobs(config)
        pending_id = next_job_id(config.database_url, "parser_patch")
        if pending_id is None:
            if config.run_once:
                return
            time.sleep(settings.poll_interval_seconds)
            continue

        try:
            validate_codex_auth_file(CANONICAL_CODEX_AUTH_FILE)
            record_readiness(config.database_url, ready=True)
        except Exception:
            record_readiness(
                config.database_url,
                ready=False,
                error_code="codex_auth_unavailable",
            )
            if config.run_once:
                return
            time.sleep(settings.poll_interval_seconds)
            continue

        with heavy_job_lease(
            config.database_url,
            workload="parser_patch",
            run_id=pending_id,
        ) as acquired:
            if not acquired:
                record_host_pressure_pause(config.database_url, "parser_patch")
            else:
                queue_job = claim_job(config.database_url, "parser_patch")
                if queue_job is not None:
                    run = claim_parser_patch_run(config, queue_job)
                    if run is None:
                        succeed_job(
                            config.database_url,
                            queue_job,
                            details={"result": "already_resolved"},
                        )
                    else:
                        try:
                            process_run(config, settings, run)
                        except Exception as error:
                            code = sanitized_error_code(error)
                            if code == "subscription_rate_limited":
                                retry_at = rate_limit_job(config.database_url, queue_job, error)
                                print(
                                    json.dumps(
                                        {
                                            "action": "rate_limited",
                                            "jobId": queue_job.id,
                                            "nextRetryAt": retry_at.isoformat(),
                                        },
                                        sort_keys=True,
                                    ),
                                    flush=True,
                                )
                            elif code == "codex_auth_unavailable":
                                retry_at = defer_job_for_auth(
                                    config.database_url,
                                    queue_job,
                                    error,
                                )
                                record_readiness(
                                    config.database_url,
                                    ready=False,
                                    error_code=code,
                                )
                                print(
                                    json.dumps(
                                        {
                                            "action": "auth_degraded",
                                            "jobId": queue_job.id,
                                            "nextRetryAt": retry_at.isoformat(),
                                        },
                                        sort_keys=True,
                                    ),
                                    flush=True,
                                )
                            else:
                                fail_job(config.database_url, queue_job, error)
                        else:
                            succeed_job(
                                config.database_url,
                                queue_job,
                                details={"autoPatchRunId": run.id},
                            )
        if config.run_once:
            return
        if not acquired:
            time.sleep(settings.poll_interval_seconds)


def main() -> None:
    run_loop(get_auto_patch_config())


if __name__ == "__main__":
    main()
