#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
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


def config_from_env() -> DeployerConfig:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required.")
    services = shlex.split(os.environ.get("AUTO_PATCH_DEPLOY_SERVICES", "worker auto_patch"))
    return DeployerConfig(
        database_url=database_url,
        repo_root=Path(os.environ.get("AUTO_PATCH_DEPLOY_REPO_ROOT", Path.cwd())).resolve(),
        compose_profile=os.environ.get("AUTO_PATCH_DEPLOY_PROFILE", "auto-patch"),
        services=services or ["worker", "auto_patch"],
        poll_interval_seconds=float(os.environ.get("AUTO_PATCH_DEPLOY_POLL_INTERVAL_SECONDS", "60")),
    )


def connect(database_url: str):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(database_url, row_factory=dict_row)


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
                  AND risk_level = 'low'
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
    compose = run_command(
        ["docker", "compose", "--profile", config.compose_profile, "up", "-d", "--build", *config.services],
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
        "commands": commands,
    }


def process_once(config: DeployerConfig) -> bool:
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
