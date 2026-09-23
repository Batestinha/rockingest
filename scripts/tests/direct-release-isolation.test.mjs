import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../../ops/direct-release/deploy.py", import.meta.url), "utf8");
const unit = await readFile(new URL("../../ops/direct-release/direct.conf", import.meta.url), "utf8");
const backup = await readFile(new URL("../../ops/production/rockingest-container-launcher", import.meta.url), "utf8");

const directTree = "/opt/topomare/rockingest/direct-current";
const directEnv = "/etc/topomare/rockingest/direct-releases/current.env";

test("direct release keeps source and image links outside coordinated release-set links", () => {
  assert.match(source, /CURRENT = BASE \/ "direct-current"/u);
  assert.match(source, /ENV_STORE = Path\("\/etc\/topomare\/rockingest\/direct-releases\/current.env"\)/u);
  assert.doesNotMatch(source, /\/etc\/topomare\/rockingest\/release.env/u);
  assert.match(source, /"--builder", "default"/u);
  assert.doesNotMatch(source, /"--load"/u);
});

test("service lifecycle and backup use the isolated direct release", () => {
  assert.match(unit, new RegExp(`WorkingDirectory=${directTree.replaceAll("/", "\\/")}`, "u"));
  assert.match(unit, /ExecStart=\nExecStart=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecReload=\nExecReload=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecStop=\nExecStop=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecStopPost=\nExecStopPost=-\/usr\/bin\/docker compose/u);
  assert.equal((unit.match(/--env-file \/etc\/topomare\/rockingest\/direct-releases\/current.env/gu) ?? []).length, 4);
  assert.doesNotMatch(unit, /--env-file \/etc\/topomare\/rockingest\/release.env/u);
  assert.ok(backup.includes(`cd ${directTree}`));
  assert.ok(backup.includes(`--env-file ${directEnv}`));
});
