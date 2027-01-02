import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmod, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const guardUrl = new URL("../../ops/production/provision-router-egress.sh", import.meta.url);
const guardPath = fileURLToPath(guardUrl);
const guard = await readFile(guardUrl, "utf8");
const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");
const manifest = JSON.parse(await read("ops/integration/platform-egress-policy.rockingest.json"));
const router = manifest.networks.find((network) => network.class === "ai-router");
const registry = JSON.parse(await read("packages/core/src/providerRegistry.json"));
const skip = process.platform === "win32";
const signInHosts = ["auth.openai.com", "chatgpt.com", "platform.claude.com", "api.anthropic.com"];
const apiHosts = guard.match(/readonly -a api_hosts=\(([^)]*)\)/u)[1].trim().split(/\s+/u);

async function run(mode, records) {
  const directory = await mkdtemp(join(tmpdir(), "router-egress-test-"));
  const getent = join(directory, "getent");
  const cases = Object.entries(records).map(([hostname, addresses]) => (
    `  ${hostname}) printf '%s\\n' ${addresses.map((address) => `'${address} STREAM'`).join(" ")} ;;`
  )).join("\n");
  await writeFile(getent, `#!/usr/bin/env bash\ncase \${2:-} in\n${cases}\n  *) exit 2 ;;\nesac\n`, { mode: 0o700 });
  await chmod(getent, 0o700);
  try {
    return spawnSync("bash", [guardPath, mode], {
      encoding: "utf8",
      env: { ...process.env, PATH: `${directory}:${process.env.PATH}` }
    });
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}
const answers = {
  "auth.openai.com": ["104.18.41.241", "172.64.146.15"],
  "chatgpt.com": ["104.18.32.47", "172.64.155.209"],
  "platform.claude.com": ["160.79.104.10"],
  "api.anthropic.com": ["160.79.104.10"]
};

test("the router has a network of its own and never a worker network", async () => {
  assert.deepEqual(router?.exclusiveServices, ["ai-router"]);
  assert.equal(router.name, "topomare-rocksuite-ai-egress-v1");
  assert.equal(router.arbitraryInternet, "deny");
  for (const network of manifest.networks)
    if (network !== router) assert.ok(!network.exclusiveServices.includes("ai-router"));
  assert.match(guard, /readonly network=topomare-rocksuite-ai-egress-v1\n/u);
  assert.match(await read("services/ai-router/runtime.env.example"),
    /^ROCKSUITE_EGRESS=topomare-rocksuite-ai-egress-v1$/mu);
  const firewall = await read("ops/production/restricted-egress-firewall");
  assert.doesNotMatch(firewall, /rocksuite-ai0|anthropic|claude/u);
});

test("the guard allows exactly the reviewed sign-in and provider hosts", () => {
  assert.deepEqual(router.allowedTlsDestinations, [...signInHosts, ...apiHosts].map((host) => `${host}:443`));
  assert.match(guard, /readonly -a openai_hosts=\(auth\.openai\.com chatgpt\.com\)\n/u);
  assert.match(guard, /readonly -a anthropic_hosts=\(platform\.claude\.com api\.anthropic\.com\)\n/u);
  // Docker cannot change a network label, so the label does not list the hosts.
  assert.ok(guard.includes("readonly hosts_label=ai-provider-endpoints\n"));
  assert.equal(manifest.aiRouterRequiredLabels["topomare.allowed-tls-hosts"], "ai-provider-endpoints");
  const listed = spawnSync("bash", [guardPath, "--hosts"], { encoding: "utf8" });
  assert.equal(listed.status, 0, listed.stderr);
  assert.deepEqual(listed.stdout.trim().split("\n"), [...signInHosts, ...apiHosts]);
});

test("every built-in provider endpoint is an allowed host on port 443", async () => {
  // The same built-ins as endpoints() in services/ai-router/providers.mjs.
  const urls = Object.values(registry.providers).map((provider) => provider.endpoint).filter(Boolean);
  const providers = await read("services/ai-router/providers.mjs");
  urls.push(providers.match(/provider: 'openrouter',\s+kind: 'api',\s+url: '([^']+)'/u)[1]);
  const hosts = new Set();
  for (const value of urls) {
    const url = new URL(value);
    assert.equal(url.protocol, "https:");
    assert.equal(url.port, "");
    hosts.add(url.hostname);
  }
  assert.ok(hosts.delete("api.anthropic.com"));
  assert.deepEqual([...hosts].sort(), [...apiHosts].sort());
  assert.equal(new Set(apiHosts).size, apiHosts.length);
});

test("the router unit applies the guard before every start", async () => {
  const unit = await read("services/ai-router/rocksuite-ai.service");
  const pre = unit.indexOf("ExecStartPre=/usr/local/libexec/topomare-rocksuite-ai-egress --apply\n");
  assert.ok(pre > 0 && pre < unit.indexOf("ExecStart=/usr/bin/docker compose"));
  // The second Compose file holds the address pins that the guard writes.
  assert.match(guard, /readonly pins_file=\/run\/topomare-rocksuite-ai-egress\.compose\.yaml\n/u);
  assert.match(unit, /^ExecStart=\/usr\/bin\/docker compose -p rocksuite-ai -f compose\.yaml -f \/run\/topomare-rocksuite-ai-egress\.compose\.yaml up /mu);
  assert.match(guard, /== \*" -f \$pins_file "\* \]\] \|\|\n    die 'the router unit does not load the address pins'/u);
  assert.match(guard, /readonly installed_path=\/usr\/local\/libexec\/topomare-rocksuite-ai-egress\n/u);
  // Docker requires the shared firewall unit. A lookup failure here must not stop Docker.
  assert.doesNotMatch(guard, /topomare-rockingest-egress-firewall/u);
});

test("the check refuses a router container that is attached to another network", () => {
  assert.match(guard, /readonly router_container=rocksuite-ai-ai-router-1\n/u);
  assert.match(guard, /\[\[ \$attached == "\$network " \]\] \|\|\n    die "the router container is attached to/u);
  assert.match(guard, /validate\(\) \{[^}]+validate_network\n  validate_attachment\n/u);
  assert.match(guard, /die 'the router container pins other addresses than its firewall allows: restart the router unit'/u);
});

test("the rendered policy accepts only port 443 to the three provider sets", { skip }, async () => {
  const result = await run("--render", {
    ...answers, "api.openai.com": ["162.159.140.245", "172.66.0.243"], "openrouter.ai": ["104.18.2.115"]
  });
  assert.equal(result.status, 0, result.stderr);
  const policy = result.stdout;
  assert.match(policy, /set provider_api_ipv4 \{\n    type ipv4_addr\n    elements = \{ 104\.18\.2\.115,162\.159\.140\.245,172\.66\.0\.243 \}/u);
  assert.match(policy, /add table inet topomare_rocksuite_ai_egress\ndelete table inet topomare_rocksuite_ai_egress\n/u);
  assert.doesNotMatch(policy, /destroy table/u);
  assert.match(policy, /set openai_subscription_ipv4 \{\n    type ipv4_addr\n    elements = \{ 104\.18\.32\.47,104\.18\.41\.241,172\.64\.146\.15,172\.64\.155\.209 \}/u);
  assert.match(policy, /set anthropic_ipv4 \{\n    type ipv4_addr\n    flags interval\n    elements = \{ 153\.61\.224\.0\/22,160\.79\.104\.0\/23 \}/u);
  const accepts = policy.split("\n").filter((line) => /\baccept$/u.test(line) && line.includes("rocksuite-ai0"));
  assert.deepEqual(accepts.map((line) => line.trim()), [
    'iifname "rocksuite-ai0" ip saddr 10.252.1.160/28 ip daddr @openai_subscription_ipv4 tcp dport 443 ct state new,established counter accept',
    'iifname "rocksuite-ai0" ip saddr 10.252.1.160/28 ip daddr @anthropic_ipv4 tcp dport 443 ct state new,established counter accept',
    'iifname "rocksuite-ai0" ip saddr 10.252.1.160/28 ip daddr @provider_api_ipv4 tcp dport 443 ct state new,established counter accept',
    'iifname "rocksuite-ai0" ct direction reply ct state established,related counter accept'
  ]);
  assert.equal(policy.match(/iifname "rocksuite-ai0" counter drop/gu)?.length, 2);
});

test("an Anthropic answer outside the published ranges is added by address", { skip }, async () => {
  const result = await run("--render", { ...answers, "platform.claude.com": ["198.41.200.7"] });
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /elements = \{ 153\.61\.224\.0\/22,160\.79\.104\.0\/23,198\.41\.200\.7 \}/u);
});

test("the DNS gate fails closed on a private or missing answer", { skip }, async () => {
  const privateAnswer = await run("--review-dns", { ...answers, "api.anthropic.com": ["10.0.0.8"] });
  assert.notEqual(privateAnswer.status, 0);
  assert.match(privateAnswer.stderr, /api\.anthropic\.com resolved outside the public IPv4 boundary/u);
  const { "platform.claude.com": _missing, ...rest } = answers;
  const missing = await run("--render", rest);
  assert.notEqual(missing.status, 0);
  assert.equal(missing.stdout, "");
  assert.match(missing.stderr, /platform\.claude\.com has no bounded public IPv4 answer set/u);
});

test("an API host without a usable answer is left blocked and does not stop the start", { skip }, async () => {
  const result = await run("--render", { ...answers, "api.openai.com": ["162.159.140.245"], "api.x.ai": ["192.168.1.9"] });
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /set provider_api_ipv4 \{\n    type ipv4_addr\n    elements = \{ 162\.159\.140\.245 \}/u);
  assert.doesNotMatch(result.stdout, /192\.168\.1\.9/u);
  assert.match(result.stderr, /warning: api\.x\.ai has no usable public IPv4 answer and stays blocked until the next start/u);
  assert.match(result.stderr, /warning: openrouter\.ai has no usable/u);
  const none = await run("--render", answers);
  assert.equal(none.status, 0, none.stderr);
  assert.match(none.stdout, /set provider_api_ipv4 \{\n    type ipv4_addr\n    \n  \}/u);
});

test("the address pins name exactly the addresses the sets allow", { skip }, async () => {
  const records = { ...answers, "api.openai.com": ["162.159.140.245", "172.66.0.243"], "api.x.ai": ["10.1.2.3"] };
  const pins = await run("--render-pins", records);
  assert.equal(pins.status, 0, pins.stderr);
  const lines = pins.stdout.split("\n").filter((line) => line && !line.startsWith("#"));
  assert.deepEqual(lines.slice(0, 3), ["services:", "  ai-router:", "    extra_hosts:"]);
  const entries = lines.slice(3).map((line) => line.match(/^      - "([a-z0-9.-]+):([0-9.]+)"$/u).slice(1));
  assert.deepEqual(entries, [
    ["auth.openai.com", "104.18.41.241"], ["auth.openai.com", "172.64.146.15"],
    ["chatgpt.com", "104.18.32.47"], ["chatgpt.com", "172.64.155.209"],
    ["api.openai.com", "162.159.140.245"], ["api.openai.com", "172.66.0.243"]
  ]);
  // Anthropic's ranges are allowed whole, so its names follow DNS.
  assert.doesNotMatch(pins.stdout, /claude|anthropic/u);
  const policy = (await run("--render", records)).stdout;
  const allowed = new Set([...policy.matchAll(/elements = \{ ([^}]+) \}/gu)].flatMap((match) => match[1].split(",")));
  for (const [, address] of entries) assert.ok(allowed.has(address), address);
});
