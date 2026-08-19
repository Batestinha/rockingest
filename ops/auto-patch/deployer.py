#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
import site
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DeployerConfig:
    database_url: str
    repo_root: Path
    compose_profile: str
    services: list[str]
    poll_interval_seconds: float
    release_image_manifest: Path
    release_image_manifest_sha256: str
    release_mode: str


def config_from_env() -> DeployerConfig:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required.")
    repo_root = Path(os.environ.get("AUTO_PATCH_DEPLOY_REPO_ROOT", Path.cwd())).resolve()
    add_repo_venv_to_path(repo_root)
    services = shlex.split(os.environ.get("AUTO_PATCH_DEPLOY_SERVICES", "worker auto_patch codex_runtime_review"))
    manifest_value = os.environ.get("CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST")
    if not manifest_value:
        raise RuntimeError("CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST is required.")
    release_image_manifest = Path(manifest_value)
    if not release_image_manifest.is_absolute():
        release_image_manifest = repo_root / release_image_manifest
    release_image_manifest_sha256 = os.environ.get(
        "CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256", ""
    )
    if not release_image_manifest_sha256:
        raise RuntimeError("CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256 is required.")
    release_mode = os.environ.get("CLIMBING_INGEST_RELEASE_MODE", "production")
    if release_mode not in {"local-rehearsal", "production"}:
        raise RuntimeError("CLIMBING_INGEST_RELEASE_MODE must be local-rehearsal or production.")
    return DeployerConfig(
        database_url=database_url,
        repo_root=repo_root,
        compose_profile=os.environ.get("AUTO_PATCH_DEPLOY_PROFILE", "auto-patch"),
        services=services or ["worker", "auto_patch", "codex_runtime_review"],
        poll_interval_seconds=float(os.environ.get("AUTO_PATCH_DEPLOY_POLL_INTERVAL_SECONDS", "60")),
        release_image_manifest=release_image_manifest.resolve(),
        release_image_manifest_sha256=release_image_manifest_sha256,
        release_mode=release_mode,
    )


def add_repo_venv_to_path(repo_root: Path) -> None:
    for lib_dir_name in ("lib64", "lib"):
        lib_dir = repo_root / ".venv" / lib_dir_name
        if not lib_dir.is_dir():
            continue
        for site_packages in sorted(lib_dir.glob("python*/site-packages")):
            if site_packages.is_dir():
                site.addsitedir(str(site_packages))


def connect(database_url: str):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(database_url, row_factory=dict_row)


def setting_bool(value: Any, fallback: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes", "on"}
    return fallback


def local_merge_enabled(config: DeployerConfig) -> bool:
    env_value = os.environ.get("AUTO_PATCH_LOCAL_MERGE_ENABLED")
    if isinstance(env_value, str) and env_value.strip():
        return setting_bool(env_value, True)
    try:
        with connect(config.database_url) as conn:
            row = conn.execute(
                "SELECT value_json FROM runtime_settings WHERE key = 'autoPatch.localMergeEnabled'"
            ).fetchone()
    except Exception:
        return True
    return setting_bool(row["value_json"] if row else None, True)


def run_command(args: list[str], cwd: Path, timeout_seconds: int = 900) -> dict[str, Any]:
    started = time.time()
    completed = subprocess.run(
        args,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
    )
    return {
        "command": args,
        "cwd": str(cwd),
        "exitCode": completed.returncode,
        "durationSeconds": round(time.time() - started, 3),
        "stdout": completed.stdout[-12000:],
        "stderr": completed.stderr[-12000:],
        "ok": completed.returncode == 0,
    }


def require_ok(result: dict[str, Any]) -> None:
    if not result.get("ok"):
        raise RuntimeError(str(result.get("stderr") or result.get("stdout") or result.get("error") or "command failed"))


def release_compose_command(config: DeployerConfig) -> list[str]:
    return [
        sys.executable,
        str(config.repo_root / "ops/release/image_manifest.py"),
        "run",
        "--manifest", str(config.release_image_manifest),
        "--manifest-sha256", config.release_image_manifest_sha256,
        "--mode", config.release_mode,
        "--repo-root", str(config.repo_root),
        "--",
        "docker", "compose", "--profile", config.compose_profile,
        "up", "-d", "--no-build", "--pull", "never", "--remove-orphans", *config.services,
    ]


def claim_next_deployment(config: DeployerConfig) -> dict[str, Any] | None:
    with connect(config.database_url) as conn:
        with conn.transaction():
            row = conn.execute(
                """
                SELECT
                  id::text,
                  cluster_id::text AS cluster_id,
                  base_branch,
                  branch_name,
                  commit_sha,
                  deployment_commit_sha,
                  pr_url,
                  risk_level,
                  status
                FROM auto_patch_runs
                WHERE deployment_status = 'queued'
                  AND status = 'merged'
                  AND deployment_commit_sha IS NOT NULL
                ORDER BY deployment_requested_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET deployment_status = 'running',
                    deployment_started_at = now(),
                    deployment_completed_at = NULL,
                    updated_at = now()
                WHERE id = %s
                """,
                [row["id"]],
            )
            return dict(row)


def claim_next_local_merge(config: DeployerConfig) -> dict[str, Any] | None:
    if not local_merge_enabled(config):
        return None
    with connect(config.database_url) as conn:
        with conn.transaction():
            row = conn.execute(
                """
                SELECT
                  id::text,
                  cluster_id::text AS cluster_id,
                  base_branch,
                  branch_name,
                  base_sha,
                  commit_sha,
                  pr_url,
                  risk_level,
                  status
                FROM auto_patch_runs
                WHERE status = 'auto_merge_queued'
                  AND deployment_status IN ('not_requested', 'failed')
                  AND approved_for_auto_merge = true
                  AND commit_sha IS NOT NULL
                ORDER BY updated_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET deployment_status = 'running',
                    deployment_started_at = now(),
                    deployment_completed_at = NULL,
                    updated_at = now()
                WHERE id = %s
                """,
                [row["id"]],
            )
            return dict(row)


def update_deployment(config: DeployerConfig, run_id: str, status: str, report: dict[str, Any]) -> None:
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET deployment_status = %s,
                    deployment_completed_at = now(),
                    deployment_report_json = %s::jsonb,
                    updated_at = now()
                WHERE id = %s
                """,
                [status, json.dumps(report), run_id],
            )


def complete_local_merge(config: DeployerConfig, run: dict[str, Any], report: dict[str, Any]) -> None:
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET status = 'merged',
                    completed_at = COALESCE(completed_at, now()),
                    deployment_status = 'deployed',
                    deployment_completed_at = now(),
                    deployment_commit_sha = %s,
                    deployment_report_json = %s::jsonb,
                    error_message = NULL,
                    updated_at = now()
                WHERE id = %s
                """,
                [run["commit_sha"], json.dumps(report), run["id"]],
            )
            conn.execute(
                """
                UPDATE parser_gap_clusters
                SET status = 'merged', updated_at = now()
                WHERE id = %s
                """,
                [run["cluster_id"]],
            )


def fail_local_merge(config: DeployerConfig, run: dict[str, Any], error: Exception) -> None:
    report = {
        "ok": False,
        "mode": "local_merge",
        "runId": run["id"],
        "clusterId": run.get("cluster_id"),
        "error": str(error),
    }
    with connect(config.database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE auto_patch_runs
                SET status = 'failed',
                    completed_at = COALESCE(completed_at, now()),
                    deployment_status = 'failed',
                    deployment_completed_at = now(),
                    deployment_report_json = %s::jsonb,
                    error_message = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                [json.dumps(report), str(error), run["id"]],
            )
            conn.execute(
                """
                UPDATE parser_gap_clusters
                SET status = 'eligible', updated_at = now()
                WHERE id = %s
                  AND status = 'patching'
                """,
                [run.get("cluster_id")],
            )


def git_output(config: DeployerConfig, *args: str) -> str:
    result = run_command(["git", *args], cwd=config.repo_root, timeout_seconds=120)
    require_ok(result)
    return str(result["stdout"]).strip()


def deploy_run(config: DeployerConfig, run: dict[str, Any]) -> dict[str, Any]:
    base_branch = str(run["base_branch"] or "main")
    commands: list[dict[str, Any]] = []

    dirty = git_output(config, "status", "--porcelain")
    if dirty:
        raise RuntimeError(f"Refusing to deploy with a dirty git worktree:\n{dirty}")

    current_branch = git_output(config, "rev-parse", "--abbrev-ref", "HEAD")
    fetch = run_command(["git", "fetch", "origin", base_branch], cwd=config.repo_root, timeout_seconds=300)
    commands.append(fetch)
    require_ok(fetch)

    if current_branch != base_branch:
        checkout = run_command(["git", "checkout", base_branch], cwd=config.repo_root, timeout_seconds=120)
        commands.append(checkout)
        require_ok(checkout)

    pull = run_command(["git", "pull", "--ff-only", "origin", base_branch], cwd=config.repo_root, timeout_seconds=300)
    commands.append(pull)
    require_ok(pull)

    deployed_head = git_output(config, "rev-parse", "HEAD")
    expected_head = str(run["deployment_commit_sha"])
    if deployed_head != expected_head:
        raise RuntimeError(
            f"Pulled release ended at {deployed_head}, expected queued deployment {expected_head}."
        )
    compose = run_command(
        release_compose_command(config),
        cwd=config.repo_root,
        timeout_seconds=1200,
    )
    commands.append(compose)
    require_ok(compose)

    return {
        "ok": True,
        "runId": run["id"],
        "clusterId": run["cluster_id"],
        "baseBranch": base_branch,
        "sourceCommitSha": run.get("deployment_commit_sha"),
        "deployedHeadSha": deployed_head,
        "prUrl": run.get("pr_url"),
        "composeProfile": config.compose_profile,
        "services": config.services,
        "releaseImageManifest": str(config.release_image_manifest),
        "releaseImageManifestSha256": config.release_image_manifest_sha256,
        "releaseMode": config.release_mode,
        "commands": commands,
    }


def deploy_local_merge(config: DeployerConfig, run: dict[str, Any]) -> dict[str, Any]:
    base_branch = str(run["base_branch"] or "main")
    commit_sha = str(run["commit_sha"])
    commands: list[dict[str, Any]] = []

    dirty = git_output(config, "status", "--porcelain")
    if dirty:
        raise RuntimeError(f"Refusing to local-merge with a dirty git worktree:\n{dirty}")

    current_branch = git_output(config, "rev-parse", "--abbrev-ref", "HEAD")
    if current_branch != base_branch:
        checkout = run_command(["git", "checkout", base_branch], cwd=config.repo_root, timeout_seconds=120)
        commands.append(checkout)
        require_ok(checkout)

    before_sha = git_output(config, "rev-parse", "HEAD")
    merge_base = git_output(config, "merge-base", "HEAD", commit_sha)
    if merge_base != before_sha:
        raise RuntimeError(
            f"Refusing non-fast-forward local merge: base {before_sha} is not an ancestor of {commit_sha}."
        )

    merge = run_command(["git", "merge", "--ff-only", commit_sha], cwd=config.repo_root, timeout_seconds=180)
    commands.append(merge)
    require_ok(merge)

    deployed_head = git_output(config, "rev-parse", "HEAD")
    if deployed_head != commit_sha:
        raise RuntimeError(f"Local merge ended at {deployed_head}, expected {commit_sha}.")

    compose = run_command(
        release_compose_command(config),
        cwd=config.repo_root,
        timeout_seconds=1200,
    )
    commands.append(compose)
    require_ok(compose)

    return {
        "ok": True,
        "mode": "local_merge",
        "runId": run["id"],
        "clusterId": run["cluster_id"],
        "baseBranch": base_branch,
        "branchName": run.get("branch_name"),
        "sourceCommitSha": commit_sha,
        "deployedHeadSha": deployed_head,
        "composeProfile": config.compose_profile,
        "services": config.services,
        "releaseImageManifest": str(config.release_image_manifest),
        "releaseImageManifestSha256": config.release_image_manifest_sha256,
        "releaseMode": config.release_mode,
        "commands": commands,
    }


def process_once(config: DeployerConfig) -> bool:
    local_merge = claim_next_local_merge(config)
    if local_merge is not None:
        try:
            report = deploy_local_merge(config, local_merge)
            complete_local_merge(config, local_merge, report)
        except Exception as error:
            fail_local_merge(config, local_merge, error)
        return True

    run = claim_next_deployment(config)
    if run is None:
        return False
    try:
        report = deploy_run(config, run)
        update_deployment(config, str(run["id"]), "deployed", report)
    except Exception as error:
        update_deployment(
            config,
            str(run["id"]),
            "failed",
            {
                "ok": False,
                "runId": run["id"],
                "clusterId": run.get("cluster_id"),
                "error": str(error),
            },
        )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy verified auto-patch merges from a trusted host.")
    parser.add_argument("--once", action="store_true", help="Process at most one queued deployment and exit.")
    args = parser.parse_args()
    config = config_from_env()
    while True:
        processed = process_once(config)
        if args.once:
            return
        if not processed:
            time.sleep(config.poll_interval_seconds)


if __name__ == "__main__":
    main()
