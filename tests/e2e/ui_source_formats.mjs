/** Real PDF intake and page-image audit after the synthetic reviewer has stopped. */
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
const output = process.env.QA_UI_OUTPUT_DIR ?? "/results";
const fixtures = [
  { path: "/real-fixtures/baia-2007.pdf", name: "Baía do Mexilhoeiro 2007.pdf", pages: 5 },
  { path: "/real-fixtures/baia-2020.pdf", name: "Baia do Mexilhoeiro 2020.pdf", pages: 20 },
  { path: "/real-fixtures/mito-ocr.pdf", name: "mito-alentejano-croqui-ocr.pdf", pages: 1 },
];
const checks = [];
const errors = [];
await mkdir(output, { recursive: true });

async function imageDecoded(locator) {
  return locator.evaluate(node => new Promise(resolve => {
    if (node.complete) return resolve(node.naturalWidth > 0);
    const timeout = setTimeout(() => resolve(false), 15000);
    node.addEventListener("load", () => { clearTimeout(timeout); resolve(node.naturalWidth > 0); }, { once: true });
    node.addEventListener("error", () => { clearTimeout(timeout); resolve(false); }, { once: true });
  }));
}

async function api(page, path) {
  return page.evaluate(async address => {
    const response = await fetch(address, { credentials: "same-origin" });
    return { status: response.status, body: await response.json() };
  }, path);
}

async function waitFor(label, timeoutMs, inspect, accept) {
  const deadline = Date.now() + timeoutMs;
  let last;
  do {
    last = await inspect();
    if (accept(last)) return last;
    await new Promise(resolve => setTimeout(resolve, 4000));
  } while (Date.now() < deadline);
  throw new Error(`${label}: last state ${JSON.stringify(last)?.slice(0, 350)}`);
}

const browser = await chromium.launch({ headless: true,
  executablePath: process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium",
  args: ["--disable-quic", `--host-resolver-rules=MAP rockingest.topomare.de ${(await lookup("browser-tls")).address}`,
    ...(process.env.QA_TLS_SPKI ? [`--ignore-certificate-errors-spki-list=${process.env.QA_TLS_SPKI}`] : [])] });
let activePage;
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: !process.env.QA_TLS_SPKI,
    viewport: { width: 1440, height: 900 } });
  assert.equal((await context.request.get(`${origin}/api/workspace/v1/source-queue/v2?limit=1&offset=0`,
    { ignoreHTTPSErrors: true })).status(), 401);
  await context.addCookies([
    { name: "__Host-topomare-session", value: "rockingest-e2e-session",
      domain: "rockingest.topomare.de", path: "/", secure: true, httpOnly: true },
    { name: "__Host-topomare-csrf", value: "rockingest-e2e-csrf",
      domain: "rockingest.topomare.de", path: "/", secure: true },
  ]);
  const page = await context.newPage();
  activePage = page;
  page.setDefaultTimeout(30000);
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin);
  await page.getByRole("heading", { name: "Source queue" }).waitFor();
  await page.getByText("E2E Operator", { exact: true }).waitFor();
  assert.equal(await page.evaluate(async()=> (await navigator.serviceWorker.getRegistrations()).length),0);

  for (const fixture of fixtures) {
    const bytes = await readFile(fixture.path);
    const digest = createHash("sha256").update(bytes).digest("hex");
    await page.locator('input[type="file"]').setInputFiles({
      name: fixture.name, mimeType: "application/pdf", buffer: bytes });
    await page.getByRole("button", { name: "Begin ingestion" }).click();
    await page.getByText(/Queued capture/u).last().waitFor({ timeout: 180000 });
    const result = await waitFor(`${fixture.name} source`, 180000,
      () => api(page, "/api/workspace/v1/source-queue/v2?limit=30&offset=0"),
      response => response.status === 200 && response.body.items.some(item => item.displayName === fixture.name && item.documentId));
    const source = result.body.items.find(item => item.displayName === fixture.name && item.documentId);
    const detailPath = `/api/workspace/v1/sources/${source.sourceId}/detail`;
    const detail = await waitFor(`${fixture.name} ingestion`, 900000,
      () => api(page, detailPath), response => response.status === 200
        && response.body.pages?.length === fixture.pages
        && response.body.cycle?.runStatus === "completed");
    const documentId = detail.body.source.documentId;
    assert.ok(documentId);
    const topo = await api(page, `/api/workspace/v1/documents/${documentId}/topo-records`);
    assert.equal(topo.status, 200);
    assert.equal(topo.body.sourceSha256, digest);
    const blocked = await api(page, `/api/workspace/v1/documents/${documentId}/topo-export`);
    assert.equal(blocked.status, 409);
    assert.equal(blocked.body.code, "topo_export_blocked");
    await page.goto(`${origin}/?view=source&source=${source.sourceId}`);
    await page.getByRole("heading", { name: fixture.name, exact: true }).waitFor();
    const selector = page.getByRole("group", { name: "Pages to review" }).getByRole("button");
    assert.equal(await selector.count(), fixture.pages);
    for (let number = 1; number <= fixture.pages; number++) {
      await selector.filter({ hasText: new RegExp(`^Page ${number}(?:\\s|$)`, "u") }).click();
      const image = page.getByRole("img", { name: `Source page ${number}`, exact: true });
      await image.waitFor();
      assert.ok(await imageDecoded(image),
        `${fixture.name} page ${number} image did not decode`);
    }
    await page.getByRole("button", { name: "Compare source editions" }).click();
    await page.getByText("Confirm editions from the guidebook").waitFor();
    checks.push({ name: fixture.name, pages: fixture.pages, originalSha256: digest,
      documentId, sourceId: source.sourceId, exportStatus: blocked.status,
      editionsView: "opened_without_assertion" });
    await page.goto(origin);
    await page.getByRole("heading", { name: "Source queue" }).waitFor();
  }
  assert.deepEqual(errors, []);
  await writeFile(join(output, "source-formats-receipt.json"), JSON.stringify({
    schemaVersion: "rockingest.ui-source-formats-e2e.v1", checkedAt: new Date().toISOString(),
    sourceCommit: process.env.QA_UI_SOURCE_COMMIT,
    qaOnly: true, aiReviewerStopped: true, checks, browserErrors: errors,
  }, null, 2) + "\n", { flag: "wx", mode: 0o600 });
  console.log(JSON.stringify({ status: "passed", checks: checks.map(item => item.name) }));
  await context.close();
} catch (error) {
  await activePage?.screenshot({ path: join(output, "source-formats-failure.png"), fullPage: true }).catch(() => {});
  await writeFile(join(output, "source-formats-failure.json"), JSON.stringify({
    status: "failed", checkedAt: new Date().toISOString(),
    error: error instanceof Error ? error.message : String(error), checks, browserErrors: errors,
  }, null, 2) + "\n", { flag: "wx", mode: 0o600 }).catch(() => {});
  throw error;
} finally {
  await browser.close();
}
