#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
automation_image=${CLIMBING_INGEST_AUTOMATION_IMAGE:?Set CLIMBING_INGEST_AUTOMATION_IMAGE to the exact built automation image}
automation_image_id=$(docker image inspect --format '{{.Id}}' "${automation_image}")
[[ ${automation_image_id} =~ ^sha256:[0-9a-f]{64}$ ]] || {
  printf 'Automation image did not resolve to one immutable local image ID.\n' >&2
  exit 64
}

boundary_root=$(mktemp -d /tmp/climbing-ingest-codex-boundary.XXXXXX)
source_home=${boundary_root}/source
runtime_root=${boundary_root}/runtime
mkdir -m 0755 -- "${source_home}"
printf '{"testOnly":"not-a-real-credential"}\n' >"${source_home}/auth.json"
chmod 0400 "${source_home}/auth.json"

cleanup() {
  local status=$?
  if [[ ${boundary_root} == /tmp/climbing-ingest-codex-boundary.* && -d ${boundary_root} ]]; then
    docker run --rm --user 0:0 --network none --cap-drop ALL \
      --cap-add CHOWN --cap-add DAC_OVERRIDE \
      --security-opt no-new-privileges \
      -v "${boundary_root}:/boundary:z" \
      "${automation_image_id}" \
      sh -euc 'find /boundary -mindepth 1 -delete' >/dev/null 2>&1 || true
    rmdir -- "${boundary_root}" >/dev/null 2>&1 || true
  fi
  return "${status}"
}
trap cleanup EXIT

# Exercise the exact operator staging helper without exposing a real Codex
# credential. Only the persistent controller copy exists; per-invocation child
# staging is exercised by the controller check below.
docker run --rm --user 0:0 --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=16m,mode=1777 \
  -v "${boundary_root}:/boundary:z" \
  -v "${repo_root}/ops/codex/prepare-runtime-auth.sh:/test/prepare-runtime-auth.sh:ro,z" \
  "${automation_image_id}" \
  bash /test/prepare-runtime-auth.sh /boundary/source /boundary/runtime

docker run --rm --user 0:0 --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  -v "${runtime_root}:/runtime:ro,z" \
  "${automation_image_id}" \
  sh -euc '
    test "$(stat -c "%u:%g:%a" /runtime/codex-controller/auth.json)" = 0:0:400
    test -z "$(find /runtime -mindepth 1 -type l -print -quit)"
  '

# Run the controller with the exact production identity/capability shape. The
# child sees the staged auth needed by the Codex control plane, but neither its
# environment nor /proc can disclose controller-only DB/GitHub/runtime secrets.
docker run --rm --init --user 0:0 --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add KILL --cap-add SETGID --cap-add SETUID \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=64m,mode=1777 \
  -e CODEX_HOME=/root/.codex \
  -e CODEX_CHILD_UID=10002 \
  -e CODEX_CHILD_GID=10002 \
  -e DATABASE_URL=postgres://must-not-cross \
  -e GH_TOKEN=ghp_must_not_cross \
  -e POSTGRES_BOOTSTRAP_PASSWORD=must-not-cross \
  -e PLATFORM_API_ORIGIN=https://must-not-cross.invalid \
  -e ROCKDB_API_ORIGIN=https://must-not-cross.invalid \
  -v "${runtime_root}/codex-controller:/root/.codex:ro,z" \
  -i "${automation_image_id}" /app/.venv/bin/python - <<'PY'
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from climbing_ingest_worker.codex_environment import (
    codex_child_process_config,
    codex_popen_kwargs,
    disposable_codex_directory,
    prepare_codex_workspace,
    require_child_uid_reaped,
    stage_codex_home,
)

forbidden = (
    "DATABASE_URL",
    "GH_TOKEN",
    "POSTGRES_BOOTSTRAP_PASSWORD",
    "PLATFORM_API_ORIGIN",
    "ROCKDB_API_ORIGIN",
)
child_program = r'''
import json
import os
import sys
from pathlib import Path

forbidden = json.loads(sys.argv[1])
present = [name for name in forbidden if name in os.environ]
if present:
    raise SystemExit(f"controller secrets crossed into the child environment: {present}")
if json.loads((Path(os.environ["CODEX_HOME"]) / "auth.json").read_text()) != {
    "testOnly": "not-a-real-credential"
}:
    raise SystemExit("staged child auth was not readable or exact")
try:
    Path("/root/.codex/auth.json").read_bytes()
except PermissionError:
    pass
else:
    raise SystemExit("child could read the controller credential source")
try:
    Path(f"/proc/{os.getppid()}/environ").read_bytes()
except PermissionError:
    pass
else:
    raise SystemExit("child could read the controller process environment")
'''

config = codex_child_process_config()
with disposable_codex_directory(prefix="codex-boundary-") as raw_root:
    raw_root.chmod(0o711)
    child_root = raw_root / "child"
    child_environment = stage_codex_home(config, child_root)
    prepare_codex_workspace(child_root, config, writable=False)
    result = subprocess.run(
        [sys.executable, "-c", child_program, json.dumps(forbidden)],
        check=False,
        capture_output=True,
        text=True,
        env=child_environment,
        user=config.uid,
        group=config.gid,
        extra_groups=(),
        umask=0o077,
    )
    if result.returncode != 0:
        raise SystemExit(result.stderr or result.stdout or "child boundary check failed")

survivor = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    start_new_session=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    **codex_popen_kwargs(config),
)
time.sleep(0.1)
require_child_uid_reaped(config)
survivor.wait(timeout=3)
if survivor.returncode != -9:
    raise SystemExit(f"dedicated-UID survivor was not killed: {survivor.returncode}")
PY

# Exercise the Node controller's identical mode-before-owner handoff under the
# production cap set (notably without DAC_OVERRIDE, DAC_READ_SEARCH, or FOWNER).
docker run --rm --user 0:0 --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add KILL --cap-add SETGID --cap-add SETUID \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=16m,mode=1777 \
  -i "${automation_image_id}" node --input-type=module - <<'JS'
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import {
  prepareCodexWorkspace,
  reclaimCodexTree
} from "/app/apps/api/dist/codexChildProcess.js";

const root = await mkdtemp("/tmp/codex-node-boundary-");
const workspace = path.join(root, "workspace");
const nested = path.join(workspace, "nested");
const evidence = path.join(nested, "evidence.txt");
try {
  await mkdir(nested, { recursive: true });
  await writeFile(evidence, "evidence", { mode: 0o600 });
  await prepareCodexWorkspace(workspace, { uid: 10002, gid: 10002 }, { writable: false });
  const workspaceStat = await stat(workspace);
  assert.deepEqual(
    [workspaceStat.uid, workspaceStat.gid, workspaceStat.mode & 0o777],
    [10002, 10002, 0o500]
  );
} finally {
  await reclaimCodexTree(root);
  await rm(root, { recursive: true, force: true });
}
JS

# The generated-code verifier must still execute ordinary Node subprocesses,
# while socket creation and process-session escape fail with EPERM.
docker run --rm --user 10002:10002 --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=32m,uid=10002,gid=10002,mode=1777 \
  "${automation_image_id}" \
  /app/.venv/bin/python /app/workers/ingestion/src/climbing_ingest_worker/verification_exec.py -- \
  node -e 'const {spawnSync}=require("node:child_process"); const r=spawnSync(process.execPath,["-e","process.exit(0)"],{stdio:"pipe"}); if(r.status!==0) process.exit(1)'

docker run --rm --user 10002:10002 --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=32m,uid=10002,gid=10002,mode=1777 \
  "${automation_image_id}" \
  /app/.venv/bin/python /app/workers/ingestion/src/climbing_ingest_worker/verification_exec.py -- \
  /app/.venv/bin/python -c 'import errno,socket; left,right=socket.socketpair(); left.close(); right.close();
try:
 socket.socket()
except OSError as error:
 assert error.errno == errno.EPERM, error
else:
 raise SystemExit("generated-code verifier unexpectedly allowed network socket creation")'

printf 'Codex automation image %s passed credential, UID-reaping, and verifier isolation.\n' "${automation_image_id}"
