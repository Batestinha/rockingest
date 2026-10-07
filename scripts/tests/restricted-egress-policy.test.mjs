import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmod, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const firewallUrl = new URL("../../ops/production/restricted-egress-firewall", import.meta.url);
const firewallPath = fileURLToPath(firewallUrl);
const gitBash = join(
  process.env.ProgramFiles ?? "C:\\Program Files", "Git", "bin", "bash.exe"
);
const firewall = await readFile(firewallUrl, "utf8");
const manifest = JSON.parse(await readFile(
  new URL("../../ops/integration/platform-egress-policy.rockingest.json", import.meta.url),
  "utf8"
));

function msysPath(value) {
  const absolute = resolve(value);
  if (process.platform !== "win32") return absolute;
  return absolute.replace(/^([A-Za-z]):/u,
    (_match, drive) => `/${drive.toLowerCase()}`).replaceAll("\\", "/");
}

test("provider-neutral workers use public HTTPS and the optional local boundary cannot reach host services",async()=>{
  const agent=manifest.networks.find(network=>network.class==='agent');
  assert.equal(agent.destinationPolicy,'public-https-for-explicitly-configured-providers');
  assert.ok(agent.exclusiveServices.includes('agent-broker'));
  assert.match(firewall,/iifname "rockingest-agt0"[^\n]+ip daddr != @non_public_ipv4 tcp dport 443[^\n]+accept/u);
  assert.match(firewall,/iifname "rockingest-agt0" counter drop/u);
  assert.match(firewall,/iifname "rockingest-lcl0"[^\n]+ip daddr 10\.252\.1\.192\/28 tcp dport 8000[^\n]+accept/u);
  assert.match(firewall,/iifname "rockingest-lcl0" counter drop/u);
  const local=await readFile(new URL('../../ops/production/compose.local-model.yaml',import.meta.url),'utf8');
  assert.match(local,/internal: true/u);assert.match(local,/enable_ipv6: false/u);
  assert.match(firewall,/chain deny_host_input[\s\S]+rockingest-lcl0[\s\S]+counter drop/u);
});

test("restricted egress reload atomically replaces its owned table without destroy", () => {
  assert.match(firewall,
    /add table \$\{firewall_family\} \$\{firewall_table\}[\s\S]*delete table \$\{firewall_family\} \$\{firewall_table\}[\s\S]*table \$\{firewall_family\} \$\{firewall_table\}/u);
  assert.doesNotMatch(firewall, /destroy table/u);
});

test("Codex subscription egress implements the reviewed positive hostname boundary", () => {
  const codex = manifest.networks.find((network) => network.class === "codex-subscription");
  assert.deepEqual(codex?.allowedTlsDestinations, ["auth.openai.com:443", "chatgpt.com:443"]);
  assert.match(firewall, /resolve_public_ipv4 auth\.openai\.com/u);
  assert.match(firewall, /resolve_public_ipv4 chatgpt\.com/u);
  assert.match(firewall, /rockingest-codex-subscription-egress-v1\|codex-subscription\|10\.252\.1\.128\/28/u);
  assert.match(firewall, /iifname "rockingest-cdx0"[^\n]+@codex_subscription_ipv4 tcp dport 443[^\n]+accept/u);
  for (const label of [
    "topomare.allowed-tls-hosts=auth.openai.com,chatgpt.com",
    "topomare.default-action=deny",
    "topomare.telemetry=deny",
    "topomare.updates=deny"
  ]) assert.ok(firewall.includes(label));
});

test("Codex subscription egress rejects API overlap and every non-allowlisted destination", () => {
  const codex = manifest.networks.find((network) => network.class === "codex-subscription");
  assert.deepEqual(codex?.deniedTlsDestinations, ["api.openai.com:443"]);
  assert.match(firewall, /resolve_public_ipv4 api\.openai\.com/u);
  assert.match(firewall, /comm -12/u);
  assert.match(firewall, /allowed ChatGPT and denied API IPv4 sets overlap/u);
  assert.match(firewall, /iifname "rockingest-cdx0"[^\n]+@api_openai_ipv4 counter drop/u);
  assert.match(firewall, /iifname "rockingest-cdx0" counter drop/u);
  assert.match(firewall, /iifname "rockingest-mod0" counter drop/u);
  assert.doesNotMatch(
    firewall,
    /iifname "rockingest-cdx0" ip saddr 10\.252\.1\.128\/28 tcp dport 443[^\n]+accept/u
  );
});

test("automation egress allows ChatGPT without a GitHub dependency", () => {
  const automation = manifest.networks.find((network) => network.class === "automation");
  assert.deepEqual(automation?.exclusiveServices, ["auto-patch"]);
  assert.deepEqual(automation?.allowedTlsDestinations, [
    "auth.openai.com:443", "chatgpt.com:443"
  ]);
  assert.match(firewall, /rockingest-automation-egress-v1\|automation\|10\.252\.1\.144\/28/u);
  assert.match(firewall, /iifname "rockingest-aut0"[^\n]+@codex_subscription_ipv4 tcp dport 443[^\n]+accept/u);
  assert.doesNotMatch(firewall, /@github_(web|ssh)_ipv4|resolve_public_ipv4 (api\.)?github\.com/u);
  assert.match(firewall, /topomare\.allowed-tls-hosts=auth\.openai\.com,chatgpt\.com/u);
});

test("automation egress denies OpenAI API and arbitrary destinations", () => {
  const automation = manifest.networks.find((network) => network.class === "automation");
  assert.deepEqual(automation?.deniedTlsDestinations, ["api.openai.com:443"]);
  assert.equal(automation?.arbitraryInternet, "deny");
  assert.match(firewall, /iifname "rockingest-aut0"[^\n]+@api_openai_ipv4 counter drop/u);
  assert.match(firewall, /iifname "rockingest-aut0" counter drop/u);
  assert.doesNotMatch(
    firewall,
    /iifname "rockingest-aut0" ip saddr 10\.252\.1\.144\/28 tcp dport 443[^\n]+accept/u
  );
});

async function reviewDnsWith(records) {
  const directory = await mkdtemp(join(tmpdir(), "rockingest-egress-test-"));
  const getent = join(directory, "getent");
  const cases = Object.entries(records).map(([hostname, addresses]) => (
    `  ${hostname}) printf '%s\\n' ${addresses.map((address) => `'${address} STREAM'`).join(" ")} ;;`
  )).join("\n");
  await writeFile(getent, `#!/usr/bin/env bash\ncase \${2:-} in\n${cases}\n  *) exit 2 ;;\nesac\n`, {
    mode: 0o700
  });
  await chmod(getent, 0o700);
  try {
    if (process.platform !== "win32") {
      return spawnSync("bash", [firewallPath, "review-dns"], {
        encoding: "utf8",
        env: { ...process.env, PATH: `${directory}:${process.env.PATH}` }
      });
    }
    return spawnSync(gitBash, [
      "-lc",
      'export PATH="$1:$PATH"; exec "$2" review-dns',
      "restricted-egress-test",
      msysPath(directory),
      msysPath(firewallPath)
    ], { encoding: "utf8", timeout: 10_000 });
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

test("DNS gate accepts only bounded, disjoint public sets", async () => {
  const result = await reviewDnsWith({
    "auth.openai.com": ["104.18.41.241", "172.64.146.15"],
    "chatgpt.com": ["104.18.32.47", "172.64.155.209"],
    "api.openai.com": ["162.159.140.245", "172.66.0.243"]
  });
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /public, bounded, and disjoint/u);
});

test("DNS gate fails closed on an allowed/denied address overlap", async () => {
  const result = await reviewDnsWith({
    "auth.openai.com": ["104.18.41.241"],
    "chatgpt.com": ["104.18.32.47"],
    "api.openai.com": ["104.18.41.241"]
  });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /allowed ChatGPT and denied API IPv4 sets overlap/u);
});

test("DNS gate fails closed on a private answer", async () => {
  const result = await reviewDnsWith({
    "auth.openai.com": ["10.0.0.8"],
    "chatgpt.com": ["104.18.32.47"],
    "api.openai.com": ["162.159.140.245"]
  });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /resolved outside the public IPv4 boundary/u);
});
