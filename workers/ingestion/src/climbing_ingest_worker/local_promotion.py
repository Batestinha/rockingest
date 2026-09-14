"""Export immutable parser candidates. Only the host release authority can merge."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import UUID


def retain_trigger_fixtures(work_dir: Path, run_id: str, fixtures: list[Path]) -> None:
    if str(UUID(run_id)) != run_id or not fixtures:
        raise ValueError("Local promotion requires triggering regression fixtures")
    destination = work_dir / "promotions" / run_id / "fixtures"
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    for index, fixture in enumerate(fixtures):
        contents = fixture.read_bytes()
        if not contents or len(contents) > 8 * 1024 * 1024:
            raise ValueError("Triggering fixture exceeds its size limit")
        json.loads(contents)
        target = destination / f"fixture-{index}.json"
        if target.exists() and target.read_bytes() != contents:
            raise ValueError("Retained triggering evidence changed")
        if not target.exists():
            with target.open("xb") as output:
                output.write(contents)
            os.chmod(target, 0o400)


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, timeout=120).strip()


def export_candidate(worktree: Path, work_dir: Path, run_id: str, candidate_commit: str) -> dict:
    if str(UUID(run_id)) != run_id or not re.fullmatch(r"[a-f0-9]{40}", candidate_commit):
        raise ValueError("Invalid local promotion identity")
    if git(worktree, "rev-parse", "HEAD") != candidate_commit:
        raise ValueError("Candidate differs from the verified worktree")
    if git(worktree, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Candidate has uncommitted tracked changes")
    parents = git(worktree, "rev-list", "--parents", "-n", "1", candidate_commit).split()
    if len(parents) != 2:
        raise ValueError("Parser promotion requires one exact parent")
    destination = work_dir / "promotions" / run_id
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    reference = f"refs/heads/local-promotion/{run_id}"
    git(worktree, "update-ref", reference, candidate_commit)
    bundle = destination / "candidate.bundle"
    pending = destination / f".candidate-{os.getpid()}.bundle"
    try:
        git(worktree, "bundle", "create", str(pending), reference, f"^{parents[1]}")
        contents = pending.read_bytes()
        if not contents or len(contents) > 32 * 1024 * 1024:
            raise ValueError("Promotion bundle exceeds its size limit")
        if bundle.exists():
            if hashlib.sha256(bundle.read_bytes()).digest() != hashlib.sha256(contents).digest():
                raise ValueError("Existing promotion bundle differs; candidate identity is immutable")
        else:
            os.chmod(pending, 0o400)
            os.link(pending, bundle)
        receipt = {
            "schemaVersion": "rockingest.parser-promotion.v1", "runId": run_id,
            "baseCommit": parents[1], "candidateCommit": candidate_commit,
            "candidateTree": git(worktree, "rev-parse", f"{candidate_commit}^{{tree}}"),
            "bundleSha256": hashlib.sha256(contents).hexdigest(), "bundleBytes": len(contents),
            "fixtures": [
                {"name": f.name, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "bytes": f.stat().st_size}
                for f in sorted((destination / "fixtures").glob("fixture-*.json"))
            ],
        }
        if not receipt["fixtures"]:
            raise ValueError("Local promotion has no protected triggering fixtures")
        manifest = destination / "request.json"
        encoded = (json.dumps(receipt, sort_keys=True) + "\n").encode()
        if manifest.exists():
            if manifest.read_bytes() != encoded:
                raise ValueError("Existing promotion request differs")
        else:
            with manifest.open("xb") as output:
                output.write(encoded)
            os.chmod(manifest, 0o400)
        return receipt
    finally:
        pending.unlink(missing_ok=True)


def resolve_local_base(repo: Path, base: str) -> tuple[str, str]:
    if base == "main":
        reference = "refs/heads/main"
    elif re.fullmatch(r"[a-f0-9]{40}", base):
        reference = base
    else:
        raise ValueError("Parser worktrees require main or an exact local commit")
    commit = git(repo, "rev-parse", "--verify", f"{reference}^{{commit}}")
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or (base != "main" and commit != base):
        raise ValueError("Local parser base did not resolve exactly")
    return reference, commit
