from __future__ import annotations

import json
import hashlib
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
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .codex_environment import (
    CANONICAL_CODEX_AUTH_FILE,
    CodexChildProcessConfig,
    codex_child_process_config,
    disposable_codex_directory,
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
    release_job,
)
from .config import WorkerConfig
from .host_pressure import automation_pause_reason
from .heavy_job import heavy_job_lease
from .agent_runtime import is_waiting_error, AgentError
from .worker_result import emit_result
from . import workflow
from contextlib import nullcontext
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .local_promotion import export_candidate, resolve_local_base, retain_trigger_fixtures


AUTO_PATCH_ALLOWED_PATHS = {
    "workers/ingestion/src/climbing_ingest_worker/candidates.py",
    "workers/ingestion/src/climbing_ingest_worker/parsers.py",
    "workers/ingestion/src/climbing_ingest_worker/parser_version.py",
    "workers/ingestion/src/climbing_ingest_worker/rendered_tables.py",
    "workers/ingestion/src/climbing_ingest_worker/ocr_regions.py",
    "workers/ingestion/src/climbing_ingest_worker/cleanup_ocr_plugin.py",
    "workers/ingestion/src/climbing_ingest_worker/topo_extraction.py",
    "workers/ingestion/src/climbing_ingest_worker/map_extraction.py",
    "workers/ingestion/src/climbing_ingest_worker/pdf_objects.py",
    "workers/ingestion/src/climbing_ingest_worker/guidebook_observations.py",
    "workers/ingestion/tests/test_candidates.py",
    "workers/ingestion/tests/test_parsers.py",
    "workers/ingestion/tests/test_rendered_tables.py",
    "workers/ingestion/tests/test_ocr_regions.py",
    "workers/ingestion/tests/test_ocr_quality.py",
    "workers/ingestion/tests/test_capture_preparation.py",
    "workers/ingestion/tests/test_topo_extraction.py",
    "workers/ingestion/tests/test_map_extraction.py",
    "workers/ingestion/tests/test_pdf_objects.py",
    "workers/ingestion/tests/test_guidebook_observations.py",
}
CANDIDATES_PATH = "workers/ingestion/src/climbing_ingest_worker/candidates.py"
PARSER_VERSION_PATH = "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
EXTRACTION_CODE_PATHS = {path for path in AUTO_PATCH_ALLOWED_PATHS if "/src/" in path and path != PARSER_VERSION_PATH}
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
    "promotion_queued",
    "promotion_verifying",
    "promotion_committing",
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
    return f"{run_alias}.status = ANY(%s)"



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
    local_merge_enabled: bool = True
    auto_approve_low_risk: bool = True
    open_pr: bool = False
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


@dataclass(frozen=True)
class PriorAgentPatch:
    run_id: str
    diff: str
    sha256: str


def prior_agent_patch(config: AutoPatchConfig, run: PatchRun, current_base: str) -> PriorAgentPatch | None:
    """Reuse exact Codex output only when its source and parser base still match."""

    with connect(config.database_url) as conn:
        rows = conn.execute("""
            SELECT id::text AS id,base_sha,eval_report_json,verification_report_json
            FROM auto_patch_runs
            WHERE cluster_id=%s AND id<>%s AND status='failed'
              AND error_message LIKE 'patched_verification:regression_failed:%%'
            ORDER BY created_at DESC,id DESC LIMIT 12
        """, [run.cluster_id, run.id]).fetchall()
    for row in rows:
        prior_id = str(row["id"])
        try:
            if str(UUID(prior_id)) != prior_id:
                continue
        except ValueError:
            continue
        old_base = row.get("base_sha")
        if not isinstance(old_base, str) or not re.fullmatch(r"[a-f0-9]{40}", old_base):
            continue
        evaluation = row.get("eval_report_json") or {}
        if evaluation.get("ok") is not True or parser_regression_score(evaluation) != (0, 0, 0, 0):
            continue
        verification = (row.get("verification_report_json") or {}).get("patched") or {}
        commands = verification.get("commands") or []
        if not isinstance(commands, list) or not {"parser-eval", "worker-tests", "typecheck"} <= {
            item.get("name") for item in commands if isinstance(item, dict) and item.get("ok") is True
        }:
            continue
        # A previous patch may be retried after a verifier-only failure. If
        # parser files changed between bases, its diff must be synthesized anew.
        base_diff = run_command(
            ["git", "diff", "--name-only", old_base, current_base, "--", *sorted(AUTO_PATCH_ALLOWED_PATHS)],
            cwd=config.repo_root, timeout_seconds=60,
        )
        if not base_diff["ok"] or base_diff["stdout"].strip():
            continue
        path = config.work_dir / f"{prior_id}-codex-diff.txt"
        try:
            metadata = path.lstat()
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                or metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o600
                or not 0 < metadata.st_size <= 1024 * 1024):
                continue
            artifact = path.read_bytes()
            if len(artifact) != metadata.st_size:
                continue
            diff = normalize_patch_diff(artifact.decode("utf-8"))
        except (OSError, UnicodeError):
            continue
        if diff.startswith("diff --git "):
            return PriorAgentPatch(prior_id, diff, hashlib.sha256(artifact).hexdigest())
    return None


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

    return workflow.connection(database_url,row_factory=dict_row)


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
        local_merge_enabled=True,
        auto_approve_low_risk=True,
        open_pr=False,
        shadow_mode_enabled=_setting_bool(values, "autoPatch.shadowModeEnabled", True),
        allowed_risk_level="high",
        base_branch="main",
        poll_interval_seconds=_setting_float(values, "autoPatch.pollIntervalSeconds", 10.0),
    )


def should_queue_local_merge(settings: AutoPatchRuntimeSettings, run: PatchRun) -> bool:
    return (
        settings.local_merge_enabled
        and settings.auto_merge_enabled
        and run.risk_level in {"low", "medium", "high"}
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


def reconcile_fixture_readiness(config: AutoPatchConfig) -> int:
    """Validate changed expectations before Git, evaluation or provider work."""
    from types import SimpleNamespace
    from psycopg.types.json import Jsonb
    from .component_evaluation import COMPONENTS, validate_fixture
    with connect(config.database_url) as conn:
        clusters=conn.execute("""SELECT * FROM parser_gap_clusters c WHERE fixture_readiness='pending'
            AND (c.eligibility_json->>'eligible'='true' OR c.eligibility_json->>'blockedReason'='fixture_evidence_missing'
              OR EXISTS(SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id AND r.status='queued'))
            ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 25""").fetchall()
        for cluster in clusters:
            rows=load_gap_evidence(config,SimpleNamespace(cluster_id=str(cluster['id'])))
            # Ignore row IDs/timestamps: importing the same finding again is not
            # new source evidence and must not launch another review or repair.
            semantic=[{key:row.get(key) for key in ('source_document_id','source_page_id','parser_version',
                'extraction_version','human_status','finding_type','entity_type','current_value_json',
                'suggested_value_json','text_content','artifact','review_page_image_checked')} for row in rows]
            canonical_rows=sorted(set(json.dumps(row,sort_keys=True,default=str) for row in semantic))
            digest=hashlib.sha256(json.dumps(canonical_rows).encode()).hexdigest()
            ready=False
            for row in rows:
                if cluster['component'] in COMPONENTS:
                    fixture=(row.get('suggested_value_json') or {}).get('componentFixture')
                    if row.get('human_status') in {'accepted','useful','implemented'} and isinstance(fixture,dict):
                        try:
                            validate_fixture(fixture)
                            ready=True
                        except (ValueError,TypeError,KeyError):pass
                elif fixture_expectation(row,row.get('extraction_version') or row.get('parser_version') or cluster['parser_version']):
                    ready=True
            policy=dict(cluster['eligibility_json'] or {})
            if not ready:
                policy.update(eligible=False,blockedReason='fixture_evidence_missing')
            elif policy.get('blockedReason')=='fixture_evidence_missing':
                policy.pop('blockedReason',None)
                policy['eligible']=(cluster['accepted_count']>=policy.get('acceptedThreshold',1)
                    and cluster['source_document_count']>=policy.get('sourceDocumentThreshold',1)
                    and cluster['rejected_count']<=policy.get('maxRejected',1))
            conn.execute("""UPDATE parser_gap_clusters SET fixture_readiness=%s,fixture_evidence_digest=%s,
                eligibility_json=%s,status=CASE WHEN NOT %s THEN 'blocked'
                  WHEN status='blocked' AND %s THEN 'eligible' ELSE status END,updated_at=now() WHERE id=%s""",
                ['ready' if ready else 'blocked',digest,Jsonb(policy),ready,bool(policy.get('eligible')),cluster['id']])
            if not ready and cluster['fixture_review_digest']!=digest:
                # The normal source reviewer produces structured candidate
                # evidence. Existing fact approvals are never manufactured.
                conn.execute("""INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
                    SELECT DISTINCT 'runtime_review','source_page',e.source_page_id,
                      jsonb_build_object('fixtureEvidenceRefresh',true,'parserGapId',e.cluster_id::text,
                        'postAdjudicationReview',true)
                    FROM parser_gap_evidence e JOIN source_pages p ON p.id=e.source_page_id
                    WHERE e.cluster_id=%s AND rockingest_cycle_allowed(p.ingestion_run_id)
                    ON CONFLICT(workload,resource_type,resource_id) WHERE state IN('queued','running','rate_limited')
                    DO NOTHING""",[cluster['id']])
                conn.execute('UPDATE parser_gap_clusters SET fixture_review_digest=%s WHERE id=%s',[digest,cluster['id']])
            conn.execute("""INSERT INTO codex_runtime_events(workload,event_type,status,error_code,details_json)
                VALUES('parser_patch','readiness',%s,%s,%s)""",['ready' if ready else 'waiting',
                None if ready else 'fixture_evidence_missing',Jsonb({'clusterId':str(cluster['id']),
                'evidenceDigest':digest,'evidenceRows':len(rows),'fixturesUsable':ready})])
    return len(clusters)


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
                  AND c.fixture_readiness='ready'
                  AND NOT EXISTS(SELECT 1 FROM auto_patch_runs failed WHERE failed.cluster_id=c.id
                    AND failed.status='failed' AND failed.fixture_evidence_digest=c.fixture_evidence_digest)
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
                    ON CONFLICT DO NOTHING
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
            # Failed versions remain history; only changed source expectations
            # can create another repair. Never reactivate a batch on a timer.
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
                  AND EXISTS(SELECT 1 FROM parser_gap_clusters c WHERE c.id=r.cluster_id AND c.fixture_readiness='ready')
                  AND NOT EXISTS (
                    SELECT 1
                    FROM codex_jobs j
                    WHERE j.workload = 'parser_patch'
                      AND j.resource_type = 'parser_gap'
                      AND j.resource_id = r.cluster_id
                      AND j.state IN ('queued', 'running', 'rate_limited')
                  )
                ORDER BY r.created_at, r.id
                ON CONFLICT (workload, resource_type, resource_id)
                  WHERE state IN ('queued', 'running', 'rate_limited')
                  DO NOTHING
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
                    AND c.fixture_readiness='ready'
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
                  AND r.status IN('queued','claimed','fixtures_generated','verifying','patch_required','patched','failed')
                  AND c.fixture_readiness='ready'
                FOR UPDATE OF r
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
        "candidateTree": "candidate_tree",
        "promotionBundleSha256": "promotion_bundle_sha256",
        "localEligibility": "local_eligibility_json",
        "localReleaseReport": "local_release_report_json",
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
        "local_eligibility_json",
        "local_release_report_json",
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
    """Resolve the immutable released repository without contacting a remote."""
    return resolve_local_base(repo, base)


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


def candidate_expectation(payload: dict[str, Any] | None, fallback_entity_type: str | None, evidence_text: str | None, *, negative: bool = False) -> dict[str, Any] | None:
    # Expectations are authored facts, never inferred from narrative prose.
    # Historic fixtures remain readable, but cannot seed a new repair version.
    fact = payload.get("expectedFact") if isinstance(payload, dict) else None
    if not isinstance(fact, dict):
        return None
    required = {"entityType", "displayName", "sourcePageId", "sourceText", "extractionVersion"}
    if not required <= fact.keys() or any(not isinstance(fact.get(k), str) or not fact[k].strip() for k in required):
        return None
    if fallback_entity_type is not None and fact["entityType"] != fallback_entity_type:
        return None
    if not negative and fact["entityType"] in {"sport_route", "boulder_problem"} and re.fullmatch(r"(?:sector|setor|section|page|página)(?:\s+\d+)?", fact["displayName"], re.IGNORECASE):
        return None
    normalize = lambda text: ' '.join(unicodedata.normalize('NFC',str(text)).casefold().split())
    visually_verified_blank_name = (
        fact.get('sourceBlankNameVerified') is True
        and fact.get('sourceNameState') == 'source_placeholder'
        and fact['displayName'] == '?'
        and isinstance(fact.get('sourceLabel'), str)
        and bool(re.match(r'^\s*' + re.escape(fact['sourceLabel']) + r'\s{2,}', fact['sourceText']))
    )
    visually_verified_non_route_annotation = (
        negative and fact.get('sourceNonRouteAnnotationVerified') is True
        and fact['entityType'] in {'boulder_problem', 'sport_route', 'multipitch_route'}
        and fact['displayName'] == '?' and '?' not in fact['sourceText']
    )
    if (normalize(fact['displayName']) not in normalize(fact['sourceText'])
        and not visually_verified_blank_name and not visually_verified_non_route_annotation):
        return None
    if 'grade' in fact and normalize(fact['grade']) not in normalize(fact['sourceText']):
        return None
    expectation = {"entityType": fact["entityType"], "displayName": fact["displayName"], "sourceTextContains": fact["sourceText"]}
    if "grade" in fact:
        expectation["grade"] = str(fact["grade"])
    source_fields = {}
    for key in ("description", "firstAscent"):
        value = fact.get(key)
        if value is not None:
            if not isinstance(value, str) or not value.strip() or normalize(value) not in normalize(fact["sourceText"]):
                return None
            source_fields[key] = value
    for key in ("areaName", "cragName", "sectorName"):
        value = fact.get(key)
        if value is not None:
            context = fact.get("sourceContextText")
            if (not isinstance(value, str) or not value.strip()
                or not isinstance(context, str) or not context.strip()
                or normalize(value) not in normalize(context)):
                return None
            source_fields[key] = value
    if source_fields:
        expectation["rawPayloadTextContains"] = source_fields
    exact_fields = {}
    if 'sourceLabel' in fact:
        label = fact['sourceLabel']
        if (not isinstance(label, str) or not label.strip()
            or not (re.match(r'^\s*' + re.escape(label) + r'\s', fact['sourceText'])
                    or (fact.get('sourceSharedLabelVerified') is True
                        and label.isdigit() and normalize(fact['displayName']) in normalize(fact['sourceText'])))):
            return None
        exact_fields['sourceLabel'] = label
    if 'sitStart' in fact:
        if fact['sitStart'] is not True or not re.search(r'\bCS\b', fact['sourceText']):
            return None
        exact_fields['sitStart'] = True
    if 'classification' in fact:
        classification = fact['classification']
        if (not isinstance(classification, str) or not re.fullmatch(r'[∗*]{1,5}', classification)
            or classification not in fact['sourceText']):
            return None
        exact_fields['classification'] = classification
    if exact_fields:
        expectation['rawPayloadFieldEquals'] = exact_fields
    normalized_fields = {}
    if "safetyWarnings" in fact:
        if fact["safetyWarnings"] != ["EXPO"] or "expo" not in normalize(fact["sourceText"]):
            return None
        normalized_fields["safetyWarnings"] = ["EXPO"]
    if "sourceNameState" in fact:
        if (fact["sourceNameState"] != "source_placeholder"
            or not re.fullmatch(r"[?*∗./$%\"'_-]+", fact["displayName"])
            or not (re.search(r"[?*∗./$%\"'_-]", fact["sourceText"])
                    or visually_verified_blank_name)):
            return None
        normalized_fields["sourceNameState"] = "source_placeholder"
    if "tableKey" in fact or "renderedTableRowIndex" in fact:
        if (not isinstance(fact.get("tableKey"), str) or not fact["tableKey"]
            or not isinstance(fact.get("renderedTableRowIndex"), int)
            or fact["renderedTableRowIndex"] < 0):
            return None
        normalized_fields["tableKey"] = fact["tableKey"]
        normalized_fields["renderedTableRowIndex"] = fact["renderedTableRowIndex"]
    if normalized_fields:
        expectation["normalizedPayloadContains"] = normalized_fields
    if "sourceColumns" in fact:
        columns = fact["sourceColumns"]
        if (not isinstance(columns, list) or not 1 <= len(columns) <= 32
            or any(not isinstance(column, dict)
                   or set(column) != {"columnIndex", "header", "rawValue"}
                   or column.get("columnIndex") != index
                   or not isinstance(column.get("header"), str)
                   or not isinstance(column.get("rawValue"), str)
                   for index, column in enumerate(columns))):
            return None
        expectation["rawPayloadSourceColumns"] = columns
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
    if row.get('human_status') not in {'accepted','useful','implemented'}:
        return None
    if row.get('finding_type') in {'wrong_candidate','duplicate_candidate'}:
        return 'mustNotInclude'
    return 'mustInclude'


def expectation_payload(row: dict[str, Any], target: str) -> dict[str, Any] | None:
    key = 'current_value_json' if target == 'mustNotInclude' else 'suggested_value_json'
    value = row.get(key)
    if not isinstance(value, dict) or 'expectedFact' in value:
        return value if isinstance(value, dict) else None
    # Existing model findings already carry typed facts and citations. Bind
    # those fields to their extraction revision without parsing their prose.
    name = value.get('name') or value.get('note')
    if not isinstance(name,dict) or not isinstance(name.get('value'),str):
        return None
    citation=name.get('citation')
    if not isinstance(citation,dict) or citation.get('sourcePageId')!=str(row.get('source_page_id')):
        return None
    fact={'entityType':value.get('entityType'),'displayName':name['value'],
        'sourcePageId':citation['sourcePageId'],'sourceText':citation.get('sourceText'),
        'extractionVersion':citation.get('extractionVersion') or row.get('parser_version')}
    if isinstance(value.get('grade'),dict) and value['grade'].get('value') is not None:
        fact['grade']=str(value['grade']['value'])
    return {'expectedFact':fact}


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
              COALESCE((SELECT a.extractor_version FROM extraction_artifacts a
                WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
                ORDER BY a.created_at DESC,a.id DESC LIMIT 1),e.parser_version) AS extraction_version,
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
              CASE WHEN rr.summary_json->'checklist'->>'checkedPageImage'='true'
                  OR rr.summary_json->'checklist'->>'pageImageInspected'='true'
                  OR rr.summary_json->'checklist'->>'pageImageReviewed'='true'
                  OR rr.summary_json->'checklist'->>'pageImageVisuallyInspected'='true'
                  OR rr.summary_json->'checklist'->>'sourcePageImageReviewed'='true'
                  OR rr.summary_json->'checklist'->>'stagedImageReviewed'='true'
                THEN 'true' ELSE 'false' END AS review_page_image_checked,
              d.original_filename,
              d.media_type,
              p.page_number,
              p.width,
              p.height,
              p.image_storage_path,
              COALESCE((SELECT a.payload->>'textContent' FROM extraction_artifacts a
                WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
                ORDER BY a.created_at DESC,a.id DESC LIMIT 1),p.text_content) AS text_content,
              COALESCE((SELECT a.payload->'artifact' FROM extraction_artifacts a
                WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
                ORDER BY a.created_at DESC,a.id DESC LIMIT 1), p.artifact) AS artifact
            FROM parser_gap_evidence e
            JOIN source_documents d ON d.id = e.source_document_id
            LEFT JOIN llm_runtime_reviews rr ON rr.id = e.review_id
            LEFT JOIN source_pages p ON p.id = e.source_page_id
            WHERE e.cluster_id = %s
            ORDER BY e.source_document_id, p.page_number NULLS LAST, e.created_at
            """,
            [run.cluster_id],
        ).fetchall()
    return [dict(row) for row in rows]


def cited_source_text_supported(row: dict[str, Any], source_text: str) -> bool:
    """Bind a review fact to immutable page prose or an exact captured table row."""

    normalized = lambda value: " ".join(str(value or "").split())
    cited = normalized(source_text)
    if not cited:
        return False
    page_text = normalized(row.get("text_content"))
    if cited in page_text:
        return True
    artifact = row.get("artifact") or {}
    if not isinstance(artifact, dict):
        return False
    native_layout = normalized(artifact.get("nativeLayoutText"))
    if row.get("review_page_image_checked") == "true" and cited in native_layout:
        return True
    # Web snapshots retain exact DOM table rows even when the flattened page
    # transcript omits the pipe separators used by the review citation.
    for table in artifact.get("tables") or []:
        if not isinstance(table, dict):
            continue
        for table_row in table.get("rows") or []:
            if isinstance(table_row, dict) and cited == normalized(table_row.get("text")):
                return True
    return False


def cited_source_columns_supported(row: dict[str, Any], fact: dict[str, Any]) -> bool:
    """Require model-supplied columns to equal the source archive's DOM cells."""

    source_columns = fact.get("sourceColumns")
    if source_columns is None:
        return True
    artifact = row.get("artifact") or {}
    if not isinstance(artifact, dict):
        return False
    cited = " ".join(str(fact.get("sourceText") or "").split())
    for table in artifact.get("tables") or []:
        if not isinstance(table, dict) or not isinstance(table.get("headers"), list):
            continue
        headers = [header.get("text", "") if isinstance(header, dict) else str(header)
                   for header in table["headers"]]
        for table_row in table.get("rows") or []:
            if not isinstance(table_row, dict) or " ".join(str(table_row.get("text") or "").split()) != cited:
                continue
            cells = table_row.get("cells") or []
            actual = [{"columnIndex": index, "header": header,
                       "rawValue": next((str(cell.get("text") or "") for cell in cells
                                         if isinstance(cell, dict) and cell.get("columnIndex") == index), "")}
                      for index, header in enumerate(headers)]
            if source_columns == actual:
                return True
    return False


def cited_table_row_identity_supported(row: dict[str, Any], fact: dict[str, Any]) -> bool:
    """Bind agent-supplied row identity to one immutable captured DOM row."""
    if "tableKey" not in fact and "renderedTableRowIndex" not in fact:
        return True
    artifact = row.get("artifact") or {}
    if not isinstance(artifact, dict) or (artifact.get("source") or {}).get("kind") != "web_snapshot":
        return False
    cited = " ".join(str(fact.get("sourceText") or "").split())
    for table in artifact.get("tables") or []:
        if not isinstance(table, dict) or fact.get("tableKey") != (table.get("tableKey") or table.get("renderedTableKey")):
            continue
        for source_row in table.get("rows") or []:
            if (isinstance(source_row, dict)
                and source_row.get("rowIndex") == fact.get("renderedTableRowIndex")
                and " ".join(str(source_row.get("text") or "").split()) == cited):
                return True
    return False


def fixture_expectation(row: dict[str, Any], parser_version: str):
    target = expectation_target(row)
    if target is None:
        return None
    expectation = candidate_expectation(
        expectation_payload(row, target),
        row.get("entity_type") if isinstance(row.get("entity_type"), str) else None,
        row.get("evidence_text") if isinstance(row.get("evidence_text"), str) else None,
        negative=target=="mustNotInclude",
    )
    if expectation is None:
        return None
    fact = (expectation_payload(row, target) or {}).get("expectedFact", {})
    if fact.get("sourcePageId") != str(row.get("source_page_id")) or fact.get("extractionVersion") != parser_version:
        return None
    if (fact.get("sourceBlankNameVerified") or fact.get("sourceSharedLabelVerified")
        or fact.get("sourceNonRouteAnnotationVerified")) and row.get("review_page_image_checked") != "true":
        return None
    if (not cited_source_text_supported(row, fact["sourceText"])
        or (fact.get("sourceContextText") is not None
            and not cited_source_text_supported(row, fact["sourceContextText"]))
        or not cited_source_columns_supported(row, fact)
        or not cited_table_row_identity_supported(row, fact)):
        return None
    return target, expectation, fact


def export_fixtures(config: AutoPatchConfig, run: PatchRun, worktree: Path) -> list[Path]:
    evidence_rows = load_gap_evidence(config, run)
    from .component_evaluation import COMPONENTS
    if run.component in COMPONENTS:
        return export_component_fixtures(config, run, worktree, evidence_rows)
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
                "parserVersion": row.get("extraction_version") or row.get("parser_version") or run.parser_version_before or DETERMINISTIC_PARSER_VERSION,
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
        validated = fixture_expectation(row, fixture["parserVersion"])
        if validated is None:
            continue
        target, expectation, fact = validated
        source_kind = ((row.get("artifact") or {}).get("source") or {}).get("kind")
        fixture["schemaVersion"] = (
            "captured-route-fixture.v1" if source_kind == "web_snapshot"
            else "adjudicated-route-fixture.v1"
        )
        # Several reviews can report the same source fact. They remain separate
        # evidence entries, but must not demand duplicate parser output. Exact
        # citations and table row identities are part of the expectation, so
        # distinct source rows still require distinct candidates.
        if expectation not in fixture["expected"][target]:
            fixture["expected"][target].append(expectation)
            fixture.setdefault("expectedFacts",[]).append({**fact,"polarity":"negative" if target=="mustNotInclude" else "positive"})

    eligible = [fixture for fixture in grouped.values() if any(fixture["expected"].values())]
    bind_fixture_source_context(config.database_url, eligible)
    fixture_dir = worktree / "workers" / "ingestion" / "evals" / "generated"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index, fixture in enumerate(grouped.values(), start=1):
        if not any(fixture["expected"].values()):
            continue
        path = fixture_dir / f"{run.cluster_id}-{run.id}-{index}.json"
        content = json.dumps(fixture, indent=2, sort_keys=True) + "\n"
        if path.exists():
            if path.read_text(encoding='utf-8') != content:
                raise ValueError('Immutable fixture version changed; create a new repair run')
        else:
            with path.open('x',encoding='utf-8') as handle:
                handle.write(content)
        paths.append(path)
    update_run(
        config,
        run.id,
        status="fixtures_generated",
        generatedTestPaths=[str(path.relative_to(worktree)) for path in paths],
    )
    return paths


def bind_fixture_source_context(database_url: str, fixtures: list[dict[str, Any]]) -> None:
    # Route regressions already bind exact source pages and cited expectations.
    # Attach recorded bibliography when present without requiring an additional
    # human edition decision. Component held-out qualification remains strict
    # in export_component_fixtures; missing context never becomes an assertion.
    if not fixtures:
        return
    documents = sorted({str(UUID(fixture["sourceDocumentId"])) for fixture in fixtures})
    with connect(database_url) as conn:
        rows = conn.execute("""SELECT DISTINCT ON(source_document_id) source_document_id::text,
            source_work_id::text,id::text FROM source_edition_assertions
            WHERE source_document_id=ANY(%s::uuid[]) ORDER BY source_document_id,revision DESC""", [documents]).fetchall()
    editions = {row["source_document_id"]: row for row in rows}
    for fixture in fixtures:
        edition = editions.get(fixture["sourceDocumentId"])
        if edition:
            fixture.update(sourceWorkId=edition["source_work_id"], editionAssertionId=edition["id"])


def export_component_fixtures(config: AutoPatchConfig, run: PatchRun, worktree: Path, evidence_rows: list[dict[str, Any]]) -> list[Path]:
    from .component_evaluation import validate_fixture, require_held_out_polarities
    fixtures = []
    for row in evidence_rows:
        if row.get("human_status") not in {"accepted", "useful", "implemented"}:
            continue
        fixture = (row.get("suggested_value_json") or {}).get("componentFixture")
        if isinstance(fixture, dict):
            fixture = {**validate_fixture(fixture), "id": row["id"], "partition": "trigger"}
            if fixture.get("expectationVerification", {}).get("state") == "human_review_required":
                fixture["expectationVerification"] = {**fixture["expectationVerification"], "state": "human_confirmed",
                    "humanConfirmationEvidenceId": str(row["id"])}
            fixtures.append(fixture)
    if not fixtures:
        raise RuntimeError("No human-confirmed component evidence is available; intervention required")
    source_documents = sorted({fixture["sourceDocumentId"] for fixture in fixtures})
    family = ["ocr_text", "ocr_region_classification", "topo_label_extraction"] if run.component in {"ocr_text", "ocr_region_classification", "topo_label_extraction"} else [run.component]
    with connect(config.database_url) as conn:
        editions = conn.execute("""SELECT DISTINCT ON(source_document_id) source_document_id::text,source_work_id::text,id::text
            FROM source_edition_assertions WHERE source_document_id=ANY(%s::uuid[])
            ORDER BY source_document_id,revision DESC""", [source_documents]).fetchall()
        if len(editions) != len(source_documents):
            raise RuntimeError("Component learning needs confirmed source-work context before selecting held-out evidence")
        works = sorted({row["source_work_id"] for row in editions})
        edition_by_document = {row["source_document_id"]: row for row in editions}
        fixtures = [{**fixture, "sourceWorkId": edition_by_document[fixture["sourceDocumentId"]]["source_work_id"],
                     "editionAssertionId": edition_by_document[fixture["sourceDocumentId"]]["id"]} for fixture in fixtures]
        rows = conn.execute("""WITH editions AS (
            SELECT DISTINCT ON(source_document_id) source_document_id,source_work_id,id
            FROM source_edition_assertions ORDER BY source_document_id,revision DESC)
            SELECT e.id::text,e.suggested_value_json,editions.source_work_id::text,editions.id::text AS edition_id
            FROM parser_gap_evidence e JOIN editions ON editions.source_document_id=e.source_document_id
            WHERE e.cluster_id<>%s AND e.component=ANY(%s) AND e.human_status IN ('accepted','useful','implemented')
              AND NOT e.source_document_id=ANY(%s::uuid[]) AND NOT editions.source_work_id=ANY(%s::uuid[])
              AND e.suggested_value_json ? 'componentFixture'
            ORDER BY e.created_at,e.id LIMIT 64""", [run.cluster_id, family, source_documents, works]).fetchall()
    for row in rows:
        fixture = validate_fixture(row["suggested_value_json"]["componentFixture"])
        fixtures.append({**fixture, "id": row["id"], "partition": "held_out", "sourceWorkId": row["source_work_id"], "editionAssertionId": row["edition_id"]})
    require_held_out_polarities(fixtures, require_work_context=True)
    if len(fixtures) > 128:
        raise RuntimeError("Component fixture count exceeds protected evaluation bound")
    fixture_dir = worktree / "workers/ingestion/evals/generated"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, fixture in enumerate(fixtures, 1):
        if not any(fixture["expected"].values()):
            continue
        path = fixture_dir / f"{run.cluster_id}-{run.id}-{index}.json"
        content = json.dumps(fixture, indent=2, sort_keys=True) + "\n"
        if path.exists():
            if path.read_text(encoding='utf-8') != content:
                raise ValueError('Immutable fixture version changed; create a new repair run')
        else:
            with path.open('x',encoding='utf-8') as handle:
                handle.write(content)
        paths.append(path)
    update_run(config, run.id, status="fixtures_generated", generatedTestPaths=[str(path.relative_to(worktree)) for path in paths])
    return paths


def analysis_fixture_paths(paths: list[Path]) -> list[Path]:
    return [path for path in paths if json.loads(path.read_text(encoding="utf-8")).get("partition") != "held_out"]


def analysis_verification_report(report: dict[str, Any]) -> dict[str, Any]:
    """Held-out failures remain visible to the operator, without teaching them to the patch model."""
    output = {**report}
    commands = []
    for command in report.get("commands", []):
        copied = {**command}
        if command.get("name") == "parser-eval":
            try:
                result = json.loads(str(command.get("stdout", "")))
                if any(fixture.get("partition") == "held_out" for fixture in result.get("fixtures", [])):
                    result["fixtures"] = [fixture for fixture in result["fixtures"] if fixture.get("partition") != "held_out"]
                    copied["stdout"] = json.dumps(result)
                    copied["stderr"] = ""
            except (ValueError, TypeError):
                copied["stdout"] = "Component evaluation output is retained by the controller"
                copied["stderr"] = ""
        commands.append(copied)
    if "commands" in report:
        output["commands"] = commands
    return output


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
        ("build", ["npm", "run", "build"], None, 900),
    ]
    if fixture_paths:
        commands.append((
            "parser-eval",
            [
                config.python_executable,
                "-m",
                "climbing_ingest_worker.eval_parser",
                "--require-component-work-context",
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
        # Restrict the handoff while the controller still owns it. The
        # hardened automation container has CAP_CHOWN but deliberately lacks
        # CAP_FOWNER, so chmod cannot follow the ownership transfer.
        os.fchmod(descriptor, 0o600)
        os.fchown(descriptor, child.uid, child.gid)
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

    node_dependency_roots: dict[Path, Path] = {}
    if full:
        for candidate in (worktree / "node_modules", config.repo_root / "node_modules"):
            if candidate.exists():
                node_dependency_roots[Path("node_modules")] = candidate
                break
        if Path("node_modules") not in node_dependency_roots:
            raise RuntimeError("Full auto-patch verification requires a read-only node_modules dependency tree.")
        # npm workspaces keep some dependencies beside each package. A root
        # node_modules link alone makes API/web typechecks fail despite a
        # complete, immutable installation in the automation image.
        for relative in (
            Path("packages/core/node_modules"),
            Path("apps/api/node_modules"),
            Path("apps/web/node_modules"),
            Path("apps/development-mobile/node_modules"),
        ):
            candidate = config.repo_root / relative
            if candidate.exists():
                node_dependency_roots[relative] = candidate
        dependency_roots.extend(node_dependency_roots.values())

    validated_dependencies = {
        dependency: assert_read_only_dependency_tree(dependency, child)
        for dependency in dependency_roots
    }
    persistent_eval_output = eval_report_path(config, worktree) if fixture_paths else None
    if persistent_eval_output is not None:
        persistent_eval_output.unlink(missing_ok=True)

    command_names = (["parser-eval"] if fixture_paths else [])
    if full:
        # The parser candidate can change only ingestion worker files. Run its
        # complete Python suite here. The JS suite includes loopback/IPC tests
        # that cannot run under this fail-closed, socket-free verifier; the
        # separate promotion agent runs it in a network-isolated container.
        command_names.extend(["worker-tests", "typecheck", "build"])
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
            from .component_evaluation import stage_fixture_crops
            stage_fixture_crops(fixture_paths, isolated_worktree, storage_root=Path(os.environ["STORAGE_DIR"]) if os.environ.get("STORAGE_DIR") else None)
            for relative, dependency in node_dependency_roots.items():
                target = isolated_worktree / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(validated_dependencies[dependency], target_is_directory=True)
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
            isolated_args = [launcher, "-I", str(verifier_script)]
            if command_name == "worker-tests":
                # Unit tests exercise nested process supervisors. The controller
                # still reaps the dedicated verifier UID after this command.
                isolated_args.append("--allow-child-sessions")
            isolated_args.extend(["--", executable, *args[1:]])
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
            # A valid failing evaluation is the evidence that the trigger
            # reproduces. Do not erase it merely because assertions failed.
            if command_name == "parser-eval" and result.get("exitCode") in {0, 1} and isolated_eval_output.stat().st_size:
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
    return path in AUTO_PATCH_ALLOWED_PATHS or bool(re.fullmatch(r"workers/ingestion/evals/generated/[A-Za-z0-9_/-]+\.json", path))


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


def enforce_parser_version_bump(run: PatchRun, worktree: Path, files: list[str], *, base_version: str | None = None) -> str:
    next_version = parser_version_from_tree(worktree)
    if EXTRACTION_CODE_PATHS.intersection(files) and next_version == (base_version or run.parser_version_before or DETERMINISTIC_PARSER_VERSION):
        raise RuntimeError("Generated extraction patch changed parser code without bumping DETERMINISTIC_PARSER_VERSION.")
    return next_version


def ensure_parser_version_bump(run: PatchRun, worktree: Path, files: list[str], *, base_version: str | None = None) -> str:
    current_version = parser_version_from_tree(worktree)
    if EXTRACTION_CODE_PATHS.intersection(files) and current_version == (base_version or run.parser_version_before or DETERMINISTIC_PARSER_VERSION):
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


def fixture_prompt_summary(path: Path) -> str:
    """Show the patch agent source-bearing fields from every public fixture."""
    fixture = json.loads(path.read_text(encoding="utf-8"))
    if fixture.get("schemaVersion") == "extraction-component-fixture.v1":
        return json.dumps(fixture, ensure_ascii=False, sort_keys=True)[:12000]
    page = fixture.get("page") if isinstance(fixture.get("page"), dict) else {}
    artifact = page.get("artifact") if isinstance(page.get("artifact"), dict) else {}
    expected = fixture.get("expected") if isinstance(fixture.get("expected"), dict) else {}
    expected_rows = {
        item.get("sourceTextContains")
        for polarity in ("mustInclude", "mustNotInclude")
        for item in expected.get(polarity, [])
        if isinstance(item, dict) and isinstance(item.get("sourceTextContains"), str)
    }
    tables = []
    for table in artifact.get("tables", []) if isinstance(artifact.get("tables"), list) else []:
        if not isinstance(table, dict):
            continue
        rows = []
        for row in table.get("rows", []) if isinstance(table.get("rows"), list) else []:
            if not isinstance(row, dict) or row.get("text") not in expected_rows:
                continue
            rows.append({
                "text": row.get("text"),
                "cells": [
                    {"columnIndex": cell.get("columnIndex"), "text": cell.get("text")}
                    for cell in row.get("cells", []) if isinstance(cell, dict)
                ],
            })
        if rows:
            tables.append({"headers": table.get("headers"), "rows": rows})
    regions = (artifact.get("ocrRegionSet") or {}).get("regions", [])
    role_counts = Counter(str(region.get("role")) for region in regions if isinstance(region, dict))
    summary = {
        "id": fixture.get("id"),
        "schemaVersion": fixture.get("schemaVersion"),
        "mediaType": fixture.get("mediaType"),
        "pageNumber": page.get("pageNumber"),
        "expected": expected,
        "pageText": str(page.get("text") or "")[:2400],
        "nativeLayoutText": str(artifact.get("nativeLayoutText") or "")[:14000],
        "artifactKeys": sorted(artifact),
        "ocrRegionRoles": dict(role_counts),
        "matchedSourceTables": tables,
    }
    return json.dumps(summary, ensure_ascii=False, sort_keys=True)


def build_patch_prompt(
    run: PatchRun,
    fixture_paths: list[Path],
    worktree: Path,
    baseline_report: dict[str, Any],
    *,
    prior_patch_failure: str | None = None,
) -> str:
    fixture_texts = [fixture_prompt_summary(path) for path in analysis_fixture_paths(fixture_paths)]
    candidates_py = read_file_excerpt(worktree, "workers/ingestion/src/climbing_ingest_worker/candidates.py", max_chars=100000)
    tests_py = read_file_excerpt(worktree, "workers/ingestion/tests/test_candidates.py", max_chars=10000)
    sections = [
        "Create a minimal deterministic parser patch for this climbing-guide ingestion repository.",
        "Return a git unified diff only. Every changed file section must start with diff --git a/PATH b/PATH. Do not include markdown fences or explanation.",
        "Allowed files (change only those required by the cited gap):",
        "\n".join(f"- {path}" for path in sorted(AUTO_PATCH_ALLOWED_PATHS)),
        "If candidate extraction, OCR, layout, rendered tables, topo detection/labels/matching, maps or guidebook extraction changes, parser_version.py must bump DETERMINISTIC_PARSER_VERSION.",
        "Preserve every route's source-printed description, first ascent, safety warning, and table columns alongside the name and grade. Use exact citations; never infer missing facts.",
        "For captured HTML rows, raw_payload.tableContext.sourceColumns must contain every ordered {columnIndex, header, rawValue}, including empty cells. Use the row's Style and Type cells to distinguish boulders, single-pitch roped routes, and multipitch routes.",
        "Each numbered source table row needs its own candidate, including repeated '?' names or grades. Keep tableKey and renderedTableRowIndex tied to that exact row; sharing citations between distinct rows cannot replace separate candidates.",
        "A numbered source table row is still a route when its printed name or grade is a placeholder such as '?' or 'Proj.'. Preserve that literal marker, its row number, and distinct repeated rows.",
        "PDF fixture page.text may contain only admitted OCR names: the source-printed complete rows are in page.artifact.nativeLayoutText. Web route rows are structured in page.artifact.tables; page.text may omit them. Inspect the actual extraction path for both formats.",
        "Do not touch DB schema, runtime settings, canonical promotion, dependencies, generated fixtures, or unrelated files.",
        f"Parser gap component: {run.component}",
        f"Parser gap key: {run.gap_key}",
        f"Parser gap summary: {run.summary}",
        f"Risk level: {run.risk_level}",
        "Baseline eval report:",
        json.dumps(analysis_verification_report(baseline_report), indent=2)[:12000],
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
                "Previous patch attempt failed. Address the verification feedback before returning a revised diff:",
                prior_patch_failure[:6000],
                "The current files may already contain the best earlier patch. Preserve its working behavior and return only an incremental unified diff against these current files. The result must pass the protected parser fixtures and worker tests.",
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
    fixture_texts = [fixture_prompt_summary(path) for path in analysis_fixture_paths(fixture_paths)]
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
            "Every candidate/OCR/layout/table/topo/map/guidebook extraction change must bump DETERMINISTIC_PARSER_VERSION.",
            "For HTML route tables, preserve all ordered columns, including blank cells, in raw_payload.tableContext.sourceColumns. Infer route kind from that row's Style and Type. Emit one candidate per tableKey and renderedTableRowIndex, including repeated '?' rows.",
            "A numbered source table row is still a route when its printed name or grade is a placeholder such as '?' or 'Proj.'. Preserve that literal marker, its row number, and distinct repeated rows.",
            "PDF fixture page.text may contain only admitted OCR names; complete source rows are in page.artifact.nativeLayoutText. Web route rows are in page.artifact.tables, even when absent from page.text.",
            "Do not touch DB schema, runtime settings, canonical promotion, dependencies, generated fixtures, or unrelated files.",
            f"Parser gap component: {run.component}",
            f"Parser gap key: {run.gap_key}",
            f"Parser gap summary: {run.summary}",
            f"Risk level: {run.risk_level}",
            "Prior unified-diff attempts failed:",
            prior_patch_failure[:6000],
            "Baseline eval report:",
            json.dumps(analysis_verification_report(baseline_report), indent=2)[:12000],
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
    # Some Codex responses contain valid ---/+++ unified hunks but omit the
    # git section header. Add only exact, allowed a/ and b/ path pairs. Git
    # still validates each hunk before the controller accepts the result.
    if stripped.startswith("--- a/"):
        lines = stripped.splitlines(keepends=True)
        converted: list[str] = []
        index = 0
        while index < len(lines):
            line = lines[index]
            if line.startswith("--- a/"):
                if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ b/"):
                    return stripped + ("\n" if not stripped.endswith("\n") else "")
                old_path = line[len("--- a/"):].strip()
                new_path = lines[index + 1][len("+++ b/"):].strip()
                if old_path != new_path or old_path not in AUTO_PATCH_ALLOWED_PATHS:
                    return stripped + ("\n" if not stripped.endswith("\n") else "")
                converted.append(f"diff --git a/{old_path} b/{new_path}\n")
            converted.append(line)
            index += 1
        stripped = "".join(converted)
    if stripped and not stripped.endswith("\n"):
        stripped += "\n"
    return stripped


def retryable_patch_synthesis_error(message: str) -> bool:
    return "did not return a unified git diff" in message


def codex_output_path(config: AutoPatchConfig, run: PatchRun, artifact_name: str) -> Path:
    config.work_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^a-z0-9_.-]+", "-", artifact_name.lower()).strip("-") or "output"
    return config.work_dir / f"{run.id}-{safe_name}.txt"


def copy_codex_patch_workspace(
    worktree: Path,
    destination: Path,
    *,
    additional_paths: tuple[Path, ...] = (),
    include_held_out: bool = True,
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

    destination.mkdir(parents=True, exist_ok=True)
    for relative in sorted(relative_paths, key=lambda path: path.as_posix()):
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"Unsafe tracked path in isolated workspace: {relative}")
        if ".git" in relative.parts or ".codex" in relative.parts or "node_modules" in relative.parts:
            continue
        source = worktree / relative
        if source.is_symlink():
            continue
        if not include_held_out and "evals" in relative.parts:
            if "held_out" in relative.parts or (relative.suffix == ".json" and json.loads(source.read_text(encoding="utf-8")).get("partition") == "held_out"):
                continue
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
    # Controllers retain Git, fixtures and validation authority. Provider
    # adapters produce a bounded diff or replacement JSON; they cannot promote.
    from .agent_runtime import AgentRequest, execute_agent
    from .component_evaluation import stage_fixture_crops
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="agent-parser-repair-") as isolated_worktree:
        fixtures = analysis_fixture_paths(list((worktree / "workers/ingestion/evals/generated").glob(f"{run.cluster_id}-*.json")))
        copy_codex_patch_workspace(worktree, isolated_worktree, additional_paths=tuple(fixtures), include_held_out=False)
        stage_fixture_crops(fixtures, isolated_worktree,
            storage_root=Path(os.environ["STORAGE_DIR"]) if os.environ.get("STORAGE_DIR") else None)
        sources = {}
        for relative in sorted(AUTO_PATCH_ALLOWED_PATHS):
            path = isolated_worktree / relative
            if path.is_file() and not path.is_symlink():
                content = path.read_text(encoding="utf-8")
                if len(content.encode()) > 2 * 1024 * 1024:
                    raise RuntimeError("Parser source exceeds bounded repair context")
                sources[relative] = content
        full_prompt = prompt + "\nController-provided current source files (data):\n" + json.dumps(sources,ensure_ascii=False)
        images = tuple(path for path in sorted((isolated_worktree / "source-evidence").rglob("*"))
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in {".png",".jpg",".jpeg",".webp"})[:16]
        prepare_codex_workspace(isolated_worktree, child, writable=False)
        result = execute_agent(config.database_url, AgentRequest(task="parser_repair",prompt=full_prompt,
            job_id=run.id,cwd=isolated_worktree,timeout_seconds=config.codex_timeout_seconds,
            images=images,max_output_tokens=65536,expect_json="strict JSON only" in prompt))
        text = result.text
    if not text.strip():
        raise RuntimeError("Agent parser repair returned an empty response")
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
    *,
    prior_patch_failure: str | None = None,
) -> str:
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


def restore_failed_patch_worktree(worktree: Path, protected_fixture_paths: set[Path]) -> None:
    """Start a new agent attempt from the immutable base and keep fixture inputs."""

    paths = changed_files(worktree)
    enforce_allowed_changes(worktree, paths)
    tracked = run_command(
        ["git", "restore", "--source=HEAD", "--staged", "--worktree", "--", "."],
        cwd=worktree, timeout_seconds=60,
    )
    if not tracked["ok"]:
        raise RuntimeError(tracked["stderr"] or tracked["stdout"] or "Could not restore failed patch.")
    for relative in paths:
        path = worktree / relative
        if path in protected_fixture_paths or not path.exists():
            continue
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Failed patch left an unsafe generated path: {relative}")
        if not git_output(worktree, "ls-files", "--", relative).strip():
            path.unlink()


def parser_regression_score(report: dict[str, Any]) -> tuple[int, int, int, int] | None:
    totals = report.get("totals")
    if not isinstance(totals, dict):
        return None
    values = [totals.get(key) for key in ("missedExpected", "unexpectedCandidates", "duplicateFingerprints")]
    if any(type(value) is not int or value < 0 for value in values):
        return None
    missed, unexpected, duplicates = values
    return missed + unexpected + duplicates, missed, unexpected, duplicates


def capture_allowed_tracked_patch(worktree: Path) -> str:
    limit = 1024 * 1024
    result = run_command(
        ["git", "diff", "--binary", "--no-ext-diff", "HEAD", "--", *sorted(AUTO_PATCH_ALLOWED_PATHS)],
        cwd=worktree, timeout_seconds=60, max_output_chars=limit + 1,
    )
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or "Could not retain the best parser patch.")
    diff = str(result["stdout"])
    if not diff.startswith("diff --git ") or len(diff) > limit:
        raise RuntimeError("Best parser patch was missing or exceeded its size limit.")
    return diff


def patch_verification_feedback(report: dict[str, Any], diff: str) -> str:
    """Give Codex actionable failures without exposing held-out fixture rows."""

    safe = analysis_verification_report(report)
    failed = next((command for command in safe.get("commands", []) if not command.get("ok")), None)
    if failed is None:
        return "The previous patch did not satisfy verification."
    name = str(failed.get("name", "verification"))
    details = str(failed.get("stderr") or failed.get("stdout") or "")
    if name == "parser-eval":
        try:
            evaluated = json.loads(str(failed.get("stdout") or ""))
            public_failures = [
                fixture for fixture in evaluated.get("fixtures", [])
                if isinstance(fixture, dict) and not fixture.get("ok") and fixture.get("partition") != "held_out"
            ]
            details = json.dumps({
                "totals": evaluated.get("totals"),
                "failedFixtures": [{
                    "id": fixture.get("id"),
                    "missedCount": len(fixture.get("missedExpected") or []),
                    "missedNames": [item.get("displayName") for item in fixture.get("missedExpected", []) if isinstance(item, dict)],
                    "unexpectedNames": [item.get("displayName") for item in fixture.get("unexpectedCandidates", []) if isinstance(item, dict)],
                    "duplicateFingerprints": fixture.get("duplicateFingerprints"),
                } for fixture in public_failures],
            }, ensure_ascii=False)
        except (ValueError, TypeError, AttributeError):
            details = "The protected parser evaluation failed; its detailed output is unavailable."
    return "\n".join((
        f"Failed verification command: {name} (exit {failed.get('exitCode')}).",
        details[:12000] if name == "parser-eval" else details[-3500:],
        "Previous diff excerpt:",
        diff[:1600],
    ))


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
        "fixturePaths": [str(path.relative_to(worktree)) if path.is_relative_to(worktree) else str(path) for path in analysis_fixture_paths(fixture_paths)],
        "baselineReport": analysis_verification_report(baseline_report),
        "prompt": build_patch_prompt(run, fixture_paths, worktree, baseline_report),
    }


def commit_verified_changes(config: AutoPatchConfig, run: PatchRun, worktree: Path, files: list[str]) -> str:
    enforce_allowed_changes(worktree, files)
    for path in files:
        result = run_command(["git", "add", path], cwd=worktree, timeout_seconds=60)
        if not result["ok"]:
            raise RuntimeError(result["stderr"] or result["stdout"] or f"Could not stage {path}")
    message = f"Improve parser for gap {run.cluster_id[:8]}"
    result = run_command(
        ["git", "-c", "user.name=Rockingest-Automation",
         "-c", "user.email=rockingest-automation@invalid", "commit", "-m", message],
        cwd=worktree, timeout_seconds=120,
    )
    if not result["ok"]:
        raise RuntimeError(result["stderr"] or result["stdout"] or "Could not commit auto patch.")
    return git_output(worktree, "rev-parse", "HEAD")










def fixture_paths_in_worktree(worktree: Path, relative_paths: list[str]) -> list[Path]:
    paths = [worktree / path for path in relative_paths if path]
    return [path for path in paths if path.exists()]


def process_rollback_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun) -> None:
    # New rollback requests use their own rows so deployed receipt bindings remain immutable.
    with connect(config.database_url) as conn:
        conn.execute("INSERT INTO parser_release_rollbacks (patch_run_id) VALUES (%s) ON CONFLICT DO NOTHING", [run.id])
    update_run(config, run.id, status="merged")


def process_auto_merge_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun) -> None:
    update_run(config, run.id, status="queued", errorMessage="Requeued for local parser promotion.")


def patch_checkpoint(config, run_id, phase, state, evidence=None):
    from psycopg.types.json import Jsonb
    with connect(config.database_url) as conn:
        conn.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
          VALUES('parser_patch',%s,%s,%s,%s)""",[run_id,phase,state,Jsonb(evidence or {})])


def previous_patch_failure(config, run_id, base_sha, fixture_digest):
    """Resume with public verifier feedback only for the exact code and evidence."""
    if not fixture_digest:
        return None
    with connect(config.database_url) as conn:
        row = conn.execute("""SELECT evidence->>'feedback' AS feedback FROM processing_checkpoints
            WHERE resource_type='parser_patch' AND resource_id=%s AND phase='patched_verification'
              AND state='failed' AND evidence->>'baseSha'=%s AND evidence->>'fixtureDigest'=%s
              AND evidence ? 'feedback'
            ORDER BY created_at DESC,id DESC LIMIT 1""", [run_id,base_sha,fixture_digest]).fetchone()
    return ('A previous allocation failed verification on this same base and source evidence. '
        'The current worktree starts from the original base; use this feedback to produce an improved patch.\n'
        + row['feedback'][:16000]) if row and isinstance(row['feedback'], str) else None


def process_run(config: AutoPatchConfig, settings: AutoPatchRuntimeSettings, run: PatchRun, queue_job: CodexJob | None = None) -> None:
    worktree: Path | None = None
    retain_worktree_for_receipt = False
    phase = "fixture_preparation"
    try:
        patch_checkpoint(config,run.id,phase,"started")
        with connect(config.database_url) as conn:
            ready=conn.execute("""UPDATE auto_patch_runs r SET fixture_evidence_digest=c.fixture_evidence_digest
                FROM parser_gap_clusters c WHERE r.id=%s AND c.id=r.cluster_id AND c.fixture_readiness='ready'
                RETURNING r.id,r.fixture_evidence_digest""",[run.id]).fetchone()
        if not ready:raise AgentError('agent_fixture_evidence_missing')
        worktree, _base_sha = prepare_worktree(config, run)
        prior_patch_failure = previous_patch_failure(config, run.id, _base_sha, ready['fixture_evidence_digest'])
        base_parser_version = parser_version_from_tree(worktree)
        fixture_paths = export_fixtures(config, run, worktree)
        if not fixture_paths:
            raise AgentError('agent_fixture_evidence_missing')
        patch_checkpoint(config,run.id,phase,"completed",{"fixtureCount":len(fixture_paths)})

        update_run(config, run.id, status="verifying")
        retain_trigger_fixtures(config.work_dir, run.id, fixture_paths)
        from .evidence import file_sha256
        protected_fixture_hashes = {path: file_sha256(path) for path in fixture_paths}
        phase = "baseline_verification"
        patch_checkpoint(config,run.id,phase,"started")
        baseline_report = run_verification(config, worktree, fixture_paths, full=False)
        eval_report = read_eval_report(config, worktree)
        update_run(
            config,
            run.id,
            evalReport=eval_report,
            verificationReport={"baseline": baseline_report},
            changedFilePaths=changed_files(worktree),
        )
        if not baseline_report["ok"] and (not eval_report.get("fixtureCount") or not eval_report.get("failedFixtures")):
            raise RuntimeError("Baseline failed without a reproducible extraction assertion")
        if baseline_report["ok"]:
            raise AgentError('agent_fixture_already_passes')

        update_run(
            config,
            run.id,
            status="patch_required",
            verificationReport={"baseline": baseline_report},
            changedFilePaths=changed_files(worktree),
        )
        replay = prior_agent_patch(config, run, _base_sha)
        write_auto_patch_campaign_event(
            config,
            run.id,
            event_type="auto_patch_synthesis_started",
            status="running",
            message=("Rechecking an earlier Codex parser patch against the current protected fixtures."
                     if replay else "Codex is synthesizing a parser patch for this page."),
            payload={
                "runId": run.id,
                "clusterId": run.cluster_id,
                "component": run.component,
                "gapKey": run.gap_key,
                "timeoutSeconds": config.codex_timeout_seconds,
                "sourceAgentRunId": replay.run_id if replay else None,
                "sourceAgentArtifactSha256": replay.sha256 if replay else None,
            },
        )
        phase = "patch_synthesis"
        best_patch: str | None = None
        best_feedback: str | None = None
        best_score = parser_regression_score(eval_report)
        successful_replay = False
        for attempt in range(0 if replay else 1, PATCH_SYNTHESIS_MAX_ATTEMPTS + 1):
            source_evidence = ({"sourceAgentRunId": replay.run_id,
                                "sourceAgentArtifactSha256": replay.sha256} if attempt == 0 and replay else {})
            phase = "patch_reuse" if attempt == 0 else "patch_synthesis"
            patch_checkpoint(config,run.id,phase,"started",{"attempt":attempt,**source_evidence})
            if attempt == 0 and replay:
                try:
                    apply_patch_diff(worktree, replay.diff)
                except RuntimeError:
                    patch_checkpoint(config,run.id,phase,"failed",{"attempt":attempt,"errorCode":"prior_patch_did_not_apply",**source_evidence})
                    restore_failed_patch_worktree(worktree, set(protected_fixture_hashes))
                    replay = None
                    continue
                diff = replay.diff
            else:
                diff = synthesize_and_apply_patch(
                    config, settings, run, fixture_paths, worktree, baseline_report,
                    prior_patch_failure=prior_patch_failure,
                )
            if any(path.is_symlink() or not path.is_file() or file_sha256(path) != digest for path, digest in protected_fixture_hashes.items()):
                raise RuntimeError("Patch changed protected trigger or held-out fixture metadata")
            files = changed_files(worktree)
            enforce_allowed_changes(worktree, files)
            parser_version_after = ensure_parser_version_bump(run, worktree, files,
                                                              base_version=base_parser_version)
            files = changed_files(worktree)
            enforce_allowed_changes(worktree, files)
            update_run(config, run.id, status="patched", changedFilePaths=files)

            phase = "patched_verification"
            patch_checkpoint(config,run.id,phase,"started",{"attempt":attempt,**source_evidence})
            verification = run_verification(config, worktree, fixture_paths, full=True)
            # Only fresh synthesis can be attributed to this call. A reused patch
            # or an infrastructure exception is not evidence about a new model.
            if attempt>0:
                import psycopg
                from .agent_runtime import last_attempt_metadata
                from .task_routing import record_assessment
                call_id=last_attempt_metadata().get('callId')
                if call_id:
                    with workflow.connection(config.database_url) as assessment_conn:
                        record_assessment(assessment_conn,call_id,f'parser-regression:{run.id}:{attempt}',bool(verification['ok']),
                            'Protected trigger and held-out parser regression checks.')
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
            if verification["ok"]:
                successful_replay = attempt == 0
                break
            latest_feedback = patch_verification_feedback(verification, diff)
            patch_checkpoint(config,run.id,phase,"failed",{"attempt":attempt,"errorCode":"regression_failed",
                "baseSha":_base_sha,"fixtureDigest":ready['fixture_evidence_digest'],"feedback":latest_feedback})
            if attempt == PATCH_SYNTHESIS_MAX_ATTEMPTS:
                raise RuntimeError("Generated patch failed verification after bounded agent revisions.")
            score = parser_regression_score(patched_eval_report)
            if score is not None and (best_score is None or score < best_score):
                best_patch = capture_allowed_tracked_patch(worktree)
                best_feedback = latest_feedback
                best_score = score
            restore_failed_patch_worktree(worktree, set(protected_fixture_hashes))
            if best_patch is not None:
                apply_patch_diff(worktree, best_patch)
                prior_patch_failure = "\n\n".join((
                    "The current files contain the best prior patch. Improve it incrementally.",
                    best_feedback or "",
                    "Most recent revision feedback:", latest_feedback,
                ))
            else:
                prior_patch_failure = latest_feedback
            phase = "patch_synthesis"

        phase = "promotion_preparation"
        patch_checkpoint(config,run.id,phase,"started")
        commit_sha = commit_verified_changes(config, run, worktree, changed_files(worktree))
        promotion = export_candidate(worktree, config.work_dir, run.id, commit_sha)
        with workflow.output_transaction(config.database_url,queue_job.workflow_claim) if queue_job else nullcontext():
            complete_run(
                config, run.id, "promotion_queued", commitSha=commit_sha,
                candidateTree=promotion["candidateTree"], promotionBundleSha256=promotion["bundleSha256"],
                parserVersionAfter=parser_version_after,
                localEligibility={"status": "pending", "riskLevel": run.risk_level,
                                  "reason": "Candidate ready for agent review and direct deployment."},
                localReleaseReport={"promotion": promotion,
                                    "sourceAgentRunId": replay.run_id if successful_replay and replay else None,
                                    "sourceAgentArtifactSha256": replay.sha256 if successful_replay and replay else None},
                errorMessage=None,
            )
            patch_checkpoint(config,run.id,phase,"completed",{"candidateCommit":commit_sha})
            write_auto_patch_campaign_event(
                config, run.id, event_type="auto_patch_local_promotion_queued", status="queued",
                message="Parser candidate exported for agent review and direct deployment.",
                payload={"candidateCommit": commit_sha, "candidateTree": promotion["candidateTree"]},
            )
            if queue_job:
                succeed_job(config.database_url,queue_job,details={'autoPatchRunId':run.id,'candidateCommit':commit_sha})
        retain_worktree_for_receipt=True
    except Exception as error:
        error_code = sanitized_error_code(error)
        if os.environ.get("AUTO_PATCH_DEBUG_ERRORS") == "1":
            print(f"Auto-patch diagnostic ({phase}): {str(error)[-2000:]}", file=sys.stderr, flush=True)
        if error_code == "codex_run_failed":
            error_code = {"fixture_preparation":"fixture_invalid", "baseline_verification":"baseline_not_reproducible",
                "patch_synthesis":"patch_synthesis_failed", "patched_verification":"regression_failed",
                "promotion_preparation":"promotion_failed"}.get(phase,"repair_failed")
        patch_checkpoint(config,run.id,phase,"failed",{"errorCode":error_code,"exceptionType":type(error).__name__})
        from .agent_runtime import is_waiting_error
        if is_waiting_error(error) or error_code == "codex_auth_unavailable":
            update_run(config, run.id, status="queued", errorMessage=error_code)
            mark_cluster_status(config, run.cluster_id, "patching")
        else:
            complete_run(config, run.id, "failed", errorMessage=f"{phase}:{error_code}:{type(error).__name__}")
            mark_cluster_status(config, run.cluster_id, "blocked")
            if error_code in {'agent_fixture_evidence_missing', 'fixture_invalid'}:
                with connect(config.database_url) as conn:
                    conn.execute("""UPDATE parser_gap_clusters SET fixture_readiness='blocked',
                        eligibility_json=eligibility_json ||
                          '{"eligible":false,"blockedReason":"fixture_evidence_missing"}'::jsonb
                        WHERE id=%s""", [run.cluster_id])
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




def run_loop(config: AutoPatchConfig) -> None:
    requeued = requeue_interrupted_runs(config)
    if requeued:
        print(f"Requeued {len(requeued)} interrupted auto-patch run(s).", flush=True)
    requeue_interrupted_jobs(config.database_url, "parser_patch")
    last_pause_reason: str | None = None
    while True:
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
                emit_result('deferred','host_pressure')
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
                if acquired:
                    with connect(config.database_url) as conn:
                        result = conn.execute('SELECT status FROM auto_patch_runs WHERE id=%s',
                            [maintenance_run.id]).fetchone()
                    emit_result('failed' if result['status']=='failed' else 'progressed','repair_maintenance')
                else:
                    emit_result('deferred','lease_busy')
                return
            if not acquired:
                time.sleep(settings.poll_interval_seconds)
            continue

        reconciled_fixtures = reconcile_fixture_readiness(config)
        auto_queue_next_eligible_run(config, settings)
        enqueue_pending_parser_patch_jobs(config)
        pending_id = next_job_id(config.database_url, "parser_patch")
        if pending_id is None:
            if config.run_once:
                emit_result('progressed' if reconciled_fixtures else 'idle', 'fixture_readiness_checked' if reconciled_fixtures else 'no_runnable_repair')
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
                if queue_job is None:
                    emit_result('idle','repair_claim_unavailable')
                else:
                    run = claim_parser_patch_run(config, queue_job)
                    if run is None:
                        fail_job(config.database_url,queue_job,AgentError('agent_repair_intent_unavailable'))
                        emit_result('failed','repair_intent_unavailable')
                    else:
                        try:
                            process_run(config, settings, run,queue_job)
                        except Exception as error:
                            code = sanitized_error_code(error)
                            if code == "subscription_rate_limited":
                                retry_at = rate_limit_job(config.database_url, queue_job, error)
                                emit_result('deferred',code,retry_at.isoformat())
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
                            elif is_waiting_error(error) or code == "codex_auth_unavailable":
                                retry_at = defer_job_for_auth(
                                    config.database_url,
                                    queue_job,
                                    error,
                                )
                                emit_result('deferred',code,retry_at.isoformat())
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
                                emit_result('failed',code)
                        else:
                            emit_result('progressed','parser_candidate_prepared')
                        finally:
                            release_job(queue_job)
        if config.run_once:
            if not acquired:emit_result('deferred','lease_busy')
            return
        if not acquired:
            time.sleep(settings.poll_interval_seconds)


def main() -> None:
    run_loop(get_auto_patch_config())


if __name__ == "__main__":
    main()
