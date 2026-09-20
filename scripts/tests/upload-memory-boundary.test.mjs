import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { mkdtempSync, writeFileSync, readFileSync, rmSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const script = fileURLToPath(new URL("./upload-memory-smoke.sh", import.meta.url));
function accepts(operation, ...values) {
  return spawnSync("bash", ["-c", 'source "$1"; shift; "$@"', "check", script, operation, ...values], { encoding: "utf8" }).status === 0;
}
test("upload qualification accepts only exact local API images and private release scratch paths", () => {
  assert.ok(accepts("valid_upload_image", `169.254.74.1:5055/topomare/rockingest-api@sha256:${"a".repeat(64)}`));
  assert.ok(accepts("valid_upload_parent", `/srv/topomare-data/release-authority/artifacts/release-${"b".repeat(40)}/logs`));
  assert.ok(accepts("valid_upload_parent", "/srv/topomare-data/release-authority/artifacts/release-11111111-1111-4111-8111-111111111111/logs"));
});

test("upload allocation preserves the configured disk reserve", () => {
  const gib = 1024 ** 3;
  assert.ok(accepts("has_upload_capacity", String(42 * gib), "30", "12"));
  assert.equal(accepts("has_upload_capacity", String(42 * gib - 1), "30", "12"), false);
  assert.equal(accepts("has_upload_capacity", String(42 * gib), "31", "12"), false);
  assert.ok(accepts("has_upload_capacity", String(31 * gib), "31", "0"));
  for (const reserve of ["0", "29", "030", "4097", "30; true", "NaN"]) {
    assert.equal(accepts("has_upload_capacity", String(100 * gib), reserve, "12"), false);
  }
});

for (const scenario of ["absent", "owned", "daemon-failure", "foreign", "remove-failure"]) {
  test(`upload cleanup confirms container termination: ${scenario}`, () => {
    const root = mkdtempSync(path.join(tmpdir(), "upload-cleanup-test-"));
    try {
      const events = path.join(root, "events");
      writeFileSync(path.join(root, "docker"), `#!/usr/bin/env bash
set -eu
case "$1" in
  container)
    [[ $SCENARIO != daemon-failure ]] || exit 1
    [[ $SCENARIO != absent ]] || exit 0
    echo abcdef123456 ;;
  inspect)
    if [[ $SCENARIO == foreign ]]; then echo different-owner; else echo expected-owner; fi ;;
  rm)
    printf '%s\\n' "$*" >> "$EVENTS"
    [[ $SCENARIO != remove-failure ]] ;;
  *) exit 99 ;;
esac
`, { mode: 0o700 });
      const result = spawnSync("bash", ["-c", 'source "$1"; remove_upload_container test-container expected-owner', "check", script], {
        encoding: "utf8", env: { ...process.env, PATH: `${root}:${process.env.PATH}`, SCENARIO: scenario, EVENTS: events }
      });
      assert.equal(result.status === 0, ["absent", "owned"].includes(scenario), result.stderr);
      assert.equal(existsSync(events), ["owned", "remove-failure"].includes(scenario));
      if (existsSync(events)) assert.equal(readFileSync(events, "utf8"), "rm -f abcdef123456\n");
    } finally { rmSync(root, { recursive: true, force: true }); }
  });
}
test("upload qualification rejects mutable images and paths outside the release attempt", () => {
  for (const image of ["rockingest-api:latest", `foreign.example/api@sha256:${"a".repeat(64)}`, `169.254.74.1:5055/topomare/rockingest-database@sha256:${"a".repeat(64)}`]) {
    assert.equal(accepts("valid_upload_image", image), false);
  }
  for (const parent of ["/", "/tmp", "/srv/topomare-data/apps/rockingest/evidence", "/srv/topomare-data/release-authority/artifacts/release-main/logs",
    `/srv/topomare-data/release-authority/artifacts/release-${"b".repeat(40)}/logs/..`]) {
    assert.equal(accepts("valid_upload_parent", parent), false);
  }
});
