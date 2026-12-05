import assert from "node:assert/strict";
import test from "node:test";
import {spawnSync} from "node:child_process";
import {fileURLToPath} from "node:url";

test("native engine backup lineage and incremental restore", () => {
  const script=fileURLToPath(new URL("./engine_backup_lineage_check.py",import.meta.url));
  const result=spawnSync("python3",["-B",script,"-v"],{encoding:"utf8",timeout:90000});
  assert.equal(result.error,undefined);
  assert.equal(result.status,0,result.stderr);
  if(result.stderr.includes("native restic/jq unavailable")) {
    // Host qualification runs the actual native test. Hosted Node-only CI
    // still exercises the deterministic receipt contract.
    process.stdout.write("Native Restic integration skipped where the binaries are unavailable.\n");
  }
});
