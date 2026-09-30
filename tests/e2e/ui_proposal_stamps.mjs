/** Finalize one synthetic proposal through the UI in the isolated QA stack. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { lookup } from "node:dns/promises";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

assert.equal(process.env.QA_ISOLATED_STACK, "1");
assert.equal(process.env.QA_DIRECT_BROWSER, "1");
const require = createRequire(process.env.QA_TEST_PACKAGE_JSON);
const { chromium } = require("@playwright/test");
const origin = "https://rockingest.topomare.de";
const output = process.env.QA_UI_OUTPUT_DIR ?? "/results/proposal-stamps";
await mkdir(output, { recursive: true });
const qaGateway = (await lookup("browser-tls")).address;
const browser = await chromium.launch({ headless: true,
  executablePath: process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium", args: ["--disable-quic",
    `--host-resolver-rules=MAP rockingest.topomare.de ${qaGateway}`,
    ...(process.env.QA_TLS_SPKI ? [`--ignore-certificate-errors-spki-list=${process.env.QA_TLS_SPKI}`] : [])] });
const errors = [], writes = [];
let page;
async function api(path) {
  return page.evaluate(async address => {
    const response = await fetch(address, { credentials: "same-origin" });
    return { status: response.status, body: await response.json() };
  }, path);
}
async function until(label, inspect, accept) {
  const deadline = Date.now() + 180000;
  let last;
  do {
    last = await inspect();
    if (accept(last)) return last;
    await new Promise(resolve => setTimeout(resolve, 2000));
  } while (Date.now() < deadline);
  throw new Error(`${label}: ${JSON.stringify(last)?.slice(0, 400)}`);
}
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: !process.env.QA_TLS_SPKI, viewport: { width: 1440, height: 900 } });
  assert.equal((await context.request.get(`${origin}/api/workspace/v1/source-queue/v2?limit=1&offset=0`,
    { ignoreHTTPSErrors: true })).status(), 401);
  await context.addCookies([
    { name: "__Host-topomare-session", value: "rockingest-e2e-session", domain: "rockingest.topomare.de", path: "/", secure: true, httpOnly: true },
    { name: "__Host-topomare-csrf", value: "rockingest-e2e-csrf", domain: "rockingest.topomare.de", path: "/", secure: true },
  ]);
  page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) writes.push({ method: request.method(), path: new URL(request.url()).pathname });
  });
  await page.goto(origin);
  await page.getByRole("heading", { name: "Source queue" }).waitFor();
  const initial = await api("/api/workspace/v1/source-queue/v2?limit=30&offset=0");
  assert.equal(initial.status, 200);
  const existing = new Set(initial.body.items.map(item => item.sourceId));
  await page.locator('input[type="file"]').setInputFiles({ name: "proposal-guide.pdf",
    mimeType: "application/pdf", buffer: await readFile("/real-fixtures/proposal-guide.pdf") });
  await page.getByRole("button", { name: "Begin ingestion" }).click();
  await page.getByText(/Queued capture/u).last().waitFor({ timeout: 120000 });
  const queue = await until("synthetic proposal source", () => api("/api/workspace/v1/source-queue/v2?limit=30&offset=0"),
    response => response.status === 200 && response.body.items.some(item => item.displayName === "proposal-guide.pdf" && item.documentId && !existing.has(item.sourceId)));
  const source = queue.body.items.find(item => item.displayName === "proposal-guide.pdf" && item.documentId && !existing.has(item.sourceId));
  assert.ok(source, "Only the named synthetic guide can receive this QA stamp");
  const topo = await api(`/api/workspace/v1/documents/${source.documentId}/topo-records`);
  assert.equal(topo.body.sourceSha256, createHash("sha256").update(await readFile("/real-fixtures/proposal-guide.pdf")).digest("hex"));
  const path = `/api/workspace/v1/review/proposals?status=all&limit=20&offset=0&sourceDocumentId=${source.documentId}`;
  const before = await until("two synthetic proposals", () => api(path), result => result.status === 200 && result.body.proposals?.length === 2);
  assert.ok(before.body.proposals.every(item => item.status === "proposed" && ["Moonlit Arete", "Sunlit Slab"].includes(item.candidate.displayName)));
  await page.goto(`${origin}/?view=source&source=${source.sourceId}`);
  await page.getByRole("button", { name: "Review proposals", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Review source-bound RockDB proposal" });
  await dialog.waitFor();
  await dialog.getByRole("checkbox", { name: "I compared this decision and its citations with the source." }).check();
  await dialog.getByRole("button", { name: "Record Final Stamp for this proposal", exact: true }).click();
  await dialog.getByText("Final Stamp recorded for this proposal only.", { exact: true }).waitFor();
  const after = await until("one proposal stamped", () => api(path), result => result.body.proposals?.filter(item => item.status === "applied").length === 1);
  const applied = after.body.proposals.find(item => item.status === "applied");
  const pending = after.body.proposals.find(item => item.status === "proposed");
  assert.ok(applied && pending);
  assert.deepEqual(after.body.proposals.map(item => item.id).sort(), before.body.proposals.map(item => item.id).sort());
  assert.equal(pending.finalizedAt, null);
  const stamps = writes.filter(item => item.path.endsWith("/final-stamp"));
  assert.deepEqual(stamps, [{ method: "POST", path: `/api/workspace/v1/review/proposals/${applied.id}/final-stamp` }]);
  assert.ok(writes.every(item => item.path.startsWith("/api/workspace/v1/uploads") || stamps.includes(item)),
    "Only synthetic intake and the selected proposal stamp may write");
  assert.deepEqual(errors, []);
  await page.screenshot({ path: join(output, "one-proposal-stamped.png"), fullPage: true });
  await writeFile(join(output, "proposal-stamps-receipt.json"), JSON.stringify({
    schemaVersion: "rockingest.ui-proposal-stamps-e2e.v1", checkedAt: new Date().toISOString(),
    sourceCommit: process.env.QA_UI_SOURCE_COMMIT, qaOnly: true, syntheticModel: true,
    sourceId: source.sourceId, documentId: source.documentId, appliedProposalId: applied.id,
    pendingProposalId: pending.id, writes, browserErrors: errors,
  }, null, 2) + "\n", { flag: "wx", mode: 0o600 });
  console.log(JSON.stringify({ status: "passed", applied: 1, pending: 1, stampWrites: stamps.length }));
} catch (error) {
  await page?.screenshot({ path: join(output, "proposal-stamps-failure.png"), fullPage: true }).catch(() => {});
  await writeFile(join(output, "proposal-stamps-failure.json"), JSON.stringify({ status: "failed",
    error: error instanceof Error ? error.message : String(error), writes, browserErrors: errors }, null, 2) + "\n", { flag: "wx", mode: 0o600 }).catch(() => {});
  throw error;
} finally { await browser.close(); }
