import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../../ops/direct-release/deploy.py", import.meta.url), "utf8");
const unit = await readFile(new URL("../../ops/direct-release/direct.conf", import.meta.url), "utf8");
const backup = await readFile(new URL("../../ops/production/rockingest-container-launcher", import.meta.url), "utf8");
const sandbox = await readFile(new URL("../../ops/production/compose.agent-sandbox.yaml", import.meta.url), "utf8");

const directTree = "/opt/topomare/rockingest/direct-current";
const directEnv = "/etc/topomare/rockingest/direct-releases/current.env";

test("direct release keeps source and image links outside coordinated release-set links", () => {
  assert.match(source, /CURRENT = BASE \/ "direct-current"/u);
  assert.match(source, /ENV_STORE = Path\("\/etc\/topomare\/rockingest\/direct-releases\/current.env"\)/u);
  assert.match(source, /AGENT_SANDBOX_COMPOSE = CURRENT \/ "ops\/production\/compose\.agent-sandbox\.yaml"/u);
  assert.match(source, /"--file", str\(SECURITY_COMPOSE\),\s*"--file", str\(AGENT_SANDBOX_COMPOSE\)/u);
  assert.doesNotMatch(source, /\/etc\/topomare\/rockingest\/release.env/u);
  assert.match(source, /add_argument\("--builder", default="default"/u);
  assert.match(source, /"--builder", builder, "--load"/u);
});

test("service lifecycle and backup use the isolated direct release", () => {
  assert.match(unit, new RegExp(`WorkingDirectory=${directTree.replaceAll("/", "\\/")}`, "u"));
  assert.match(unit, /ExecStart=\nExecStart=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecReload=\nExecReload=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecStop=\nExecStop=\/usr\/bin\/docker compose/u);
  assert.match(unit, /ExecStopPost=\nExecStopPost=-\/usr\/bin\/docker compose/u);
  assert.equal((unit.match(/--env-file \/etc\/topomare\/rockingest\/direct-releases\/current.env/gu) ?? []).length, 4);
  assert.equal((unit.match(/--file ops\/production\/compose\.agent-sandbox\.yaml/gu) ?? []).length, 4);
  assert.ok(unit.indexOf("--file /etc/topomare/rockingest/compose.security.yaml") < unit.indexOf("--file ops/production/compose.agent-sandbox.yaml"));
  assert.doesNotMatch(unit, /--env-file \/etc\/topomare\/rockingest\/release.env/u);
  assert.ok(backup.includes(`cd ${directTree}`));
  assert.ok(backup.includes(`--env-file ${directEnv}`));
  assert.ok(backup.includes("--file ops/production/compose.agent-sandbox.yaml"));
});

test("provider controllers restore their nested sandbox settings after the host profile", () => {
  for (const service of ["agent-broker", "agent-connection-check", "auto-patch", "codex-runtime-review", "codex-topo-records", "codex-candidate-review"]) {
    assert.match(sandbox, new RegExp(`^  ${service}:`, "mu"));
  }
  assert.equal((sandbox.match(/security_opt: !override/gu) ?? []).length, 6);
  assert.equal((sandbox.match(/apparmor=unconfined/gu) ?? []).length, 6);
  assert.equal((sandbox.match(/seccomp=unconfined/gu) ?? []).length, 6);
});
