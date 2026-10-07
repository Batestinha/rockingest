import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { access, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const source = await readFile(new URL("../../ops/backup/run-backup.sh", import.meta.url), "utf8");
const cleanup = source.slice(source.indexOf("cleanup() {"), source.indexOf("trap cleanup EXIT"));

async function exercise({ exitCode = 0, unsafe = false } = {}) {
  const scratch = await mkdtemp(join(tmpdir(), "backup-cleanup-"));
  const work = join(scratch, unsafe ? "protected" : "run-11111111-1111-1111-1111-111111111111");
  await mkdir(work);
  await writeFile(join(work, "evidence.txt"), "synthetic evidence");
  try {
    const result = spawnSync("bash", ["-s"], {
      input: `set -euo pipefail
scratch_root='${scratch}'
work_dir='${work}'
heavy_lease_id=731058197222968115
${cleanup}
trap cleanup EXIT
coproc SNAPSHOT_KEEPER { cat >/dev/null; }
snapshot_keeper_pid=$SNAPSHOT_KEEPER_PID
snapshot_keeper_input_fd=\${SNAPSHOT_KEEPER[1]}
snapshot_keeper_output_fd=\${SNAPSHOT_KEEPER[0]}
rm() { printf 'scratch cleanup diagnostic\\n' >&2; command rm "$@"; }
exit ${exitCode}
`,
      encoding: "utf8", timeout: 5000,
    });
    assert.equal(result.error, undefined);
    assert.equal(result.status, exitCode);
    const retained = await access(work).then(() => true, () => false);
    return { ...result, retained };
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
}

test("successful backup cleanup closes snapshot descriptors without losing stderr", async () => {
  const result = await exercise();
  assert.equal(result.retained, false);
  assert.equal(result.stderr, "scratch cleanup diagnostic\n");
});

test("failed backup preserves its exit status and cleanup diagnostics", async () => {
  const result = await exercise({ exitCode: 23 });
  assert.equal(result.retained, false);
  assert.equal(result.stderr, "scratch cleanup diagnostic\n");
});

test("cleanup reports and preserves an unrecognized scratch directory", async () => {
  const result = await exercise({ unsafe: true });
  assert.equal(result.retained, true);
  assert.equal(result.stderr, "refused unsafe backup scratch cleanup target\n");
});
