/** Mutating operator journey. Run only in the fresh, disposable QA Compose project. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { lookup } from "node:dns/promises";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

assert.equal(process.env.QA_ISOLATED_STACK, "1", "This test needs the isolated QA Compose service");
assert.equal(process.env.QA_DIRECT_BROWSER, "1", "The browser must resolve the QA-only gateway alias");
const require = createRequire(process.env.QA_TEST_PACKAGE_JSON);
const { chromium } = require("@playwright/test");
const origin = "https://rockingest.topomare.de";
const output = process.env.QA_UI_OUTPUT_DIR ?? "/results";
const guide = "/fixtures/guide.pdf";
const checks = [];
const browserErrors = [];
const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");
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

async function until(label, timeoutMs, inspect, accepted) {
  const deadline = Date.now() + timeoutMs;
  let latest;
  do {
    latest = await inspect();
    if (accepted(latest)) return latest;
    await new Promise(resolve => setTimeout(resolve, 3000));
  } while (Date.now() < deadline);
  throw new Error(`${label} did not reach its expected state: ${JSON.stringify(latest)?.slice(0, 500)}`);
}

async function queue(page) {
  const response = await api(page, "/api/workspace/v1/source-queue/v2?limit=30&offset=0");
  assert.equal(response.status, 200);
  return response.body.items;
}

async function startPdf(page) {
  await page.locator('input[type="file"]').setInputFiles(guide);
  await page.getByText("guide.pdf", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Begin ingestion" }).click();
  await page.getByText(/Queued capture/u).waitFor({ timeout: 120000 });
  const source = await until("PDF source creation", 120000, () => queue(page),
    items => items.some(item => item.displayName === "guide.pdf" && item.documentId));
  return source.find(item => item.displayName === "guide.pdf" && item.documentId);
}

async function verifyPdf(page, source) {
  const detailPath = `/api/workspace/v1/sources/${source.sourceId}/detail`;
  const ready = await until("PDF page preparation", 180000, () => api(page, detailPath),
    response => response.status === 200 && response.body.pages?.length === 1
      && response.body.pages[0].imageUrl && response.body.source.documentId);
  const documentId = ready.body.source.documentId;
  const topo = await api(page, `/api/workspace/v1/documents/${documentId}/topo-records`);
  assert.equal(topo.status, 200);
  assert.equal(topo.body.sourceSha256, sha256(await readFile(guide)));
  const exportResponse = await api(page, `/api/workspace/v1/documents/${documentId}/topo-export`);
  assert.equal(exportResponse.status, 409);
  assert.equal(exportResponse.body.code, "topo_export_blocked");
  checks.push({ name: "pdf_original_and_unapproved_export", sourceId: source.sourceId,
    documentId, sha256: topo.body.sourceSha256 });
  await page.goto(`${origin}/?view=source&source=${source.sourceId}`);
  await page.getByRole("heading", { name: "Source page 1" }).waitFor();
  await page.getByRole("region", { name: "Original source page" }).waitFor();
  await page.getByRole("region", { name: "Page records and review" }).waitFor();
  await page.getByRole("region", { name: "Extracted source" }).waitFor();
  const image = page.getByRole("img", { name: "Source page 1" });
  await image.waitFor();
  assert.ok(await imageDecoded(image));

  const failure = await until("deliberate first AI Extraction Review failure", 180000,
    () => api(page, detailPath), response => {
      const review = response.body.pages?.[0]?.runtimeReview;
      return review?.state === "failed" && review.automaticRetryPending ||
        review?.state === "queued" && review.automaticRetry;
    });
  assert.equal(failure.body.pages[0].runtimeReview.errorCode, "codex_run_failed");
  await page.getByText(/AI Extraction Review retry (pending|scheduled)/u).waitFor({ timeout: 30000 });
  await page.getByText(/Rockingest (will queue another attempt automatically|is retrying this page automatically)/u).waitFor();
  checks.push({ name: "failed_review_is_visible_and_auto_retry_pending" });

  const recovered = await until("automatic AI Extraction Review retry", 480000,
    () => api(page, detailPath), response => response.body.pages?.[0]?.runtimeReview?.state === "succeeded");
  assert.equal(recovered.body.pages[0].runtimeReview.automaticRetryPending, false);
  await page.getByLabel("Page 1 activity").getByText("AI Extraction Review: Succeeded").waitFor({ timeout: 30000 });
  assert.equal(await page.getByRole("button", { name: "Retry automated page review" }).count(), 0);
  const history = recovered.body.timeline.filter(event =>
    event.kind === "codex_interpretation" || event.kind === "diagnosis");
  checks.push({ name: "review_recovered_without_operator_action", retainedTimelineEvents: history.length });
  await page.screenshot({ path: join(output, "synthetic-pdf-recovered.png"), fullPage: true });
}

async function startUrl(page) {
  await page.goto(origin);
  await page.getByRole("heading", { name: "Source queue" }).waitFor();
  assert.equal(Number(await page.getByLabel("New URL capture interval in days").inputValue()), 30);
  await page.getByLabel("URLs to monitor").fill("http://fixture.rockingest.test/guide");
  await page.getByRole("button", { name: "Add URLs" }).click();
  await page.getByRole("button", { name: "Begin ingestion" }).click();
  const source = (await until("URL source creation", 120000, () => queue(page),
    items => items.some(item => item.sourceUrl === "http://fixture.rockingest.test/guide")))
    .find(item => item.sourceUrl === "http://fixture.rockingest.test/guide");
  const settings = await api(page, `/api/workspace/v1/web-sources/${source.sourceId}`);
  assert.equal(settings.status, 200);
  assert.equal(settings.body.webSource.checkIntervalMinutes, 43200);
  assert.equal(settings.body.webSource.crawlConfig.maxPages, 500);
  const ready = await until("URL capture and page preparation", 180000,
    () => api(page, `/api/workspace/v1/sources/${source.sourceId}/detail`),
    response => response.status === 200 && response.body.source.snapshotStatus === "completed"
      && response.body.pages?.length >= 1);
  await page.goto(`${origin}/?view=source&source=${source.sourceId}`);
  await page.getByRole("heading", { name: "Source page 1" }).waitFor();
  await page.getByRole("button", { name: "Capture now" }).waitFor();
  checks.push({ name: "monthly_url_capture_and_manual_control", sourceId: source.sourceId,
    documentId: ready.body.source.documentId, pages: ready.body.pages.length });
}

const browser = await chromium.launch({ headless: true,
  executablePath: process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium",
  args: ["--disable-quic", `--host-resolver-rules=MAP rockingest.topomare.de ${(await lookup("browser-tls")).address}`,
    ...(process.env.QA_TLS_SPKI ? [`--ignore-certificate-errors-spki-list=${process.env.QA_TLS_SPKI}`] : [])] });
let activePage;
try {
  // Chromium's local-certificate handling fails after closing the first
  // context or enabling service-worker interception. Use a fresh single
  // context, check 401 before adding QA cookies, and verify no worker exists.
  const context = await browser.newContext({ ignoreHTTPSErrors: !process.env.QA_TLS_SPKI,
    viewport: { width: 1440, height: 900 } });
  assert.deepEqual(await context.cookies(), []);
  // APIRequestContext uses Node TLS, independently of Chromium's SPKI pin.
  const denied = await context.request.get(`${origin}/api/workspace/v1/source-queue/v2?limit=1&offset=0`, { ignoreHTTPSErrors: true });
  assert.equal(denied.status(), 401);
  checks.push({ name: "missing_platform_session_rejected" });
  await context.addCookies([
    { name: "__Host-topomare-session", value: "rockingest-e2e-session",
      domain: "rockingest.topomare.de", path: "/", secure: true, httpOnly: true },
    { name: "__Host-topomare-csrf", value: "rockingest-e2e-csrf",
      domain: "rockingest.topomare.de", path: "/", secure: true },
  ]);
  const page = await context.newPage();
  activePage = page;
  page.setDefaultTimeout(30000);
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.goto(origin);
  await page.getByRole("heading", { name: "Source queue" }).waitFor();
  await page.getByText("E2E Operator", { exact: true }).waitFor();
  assert.equal(await page.evaluate(async()=> (await navigator.serviceWorker.getRegistrations()).length),0);
  assert.deepEqual(await queue(page), [], "This test requires a fresh empty QA database");
  const source = await startPdf(page);
  await verifyPdf(page, source);
  await startUrl(page);
  assert.deepEqual(browserErrors, []);
  await context.close();
  const receipt = { schemaVersion: "rockingest.ui-intake-recovery-e2e.v1",
    checkedAt: new Date().toISOString(), sourceCommit: process.env.QA_UI_SOURCE_COMMIT,
    qaOnly: true, syntheticModel: true, checks, browserErrors };
  await writeFile(join(output, "intake-recovery-receipt.json"), JSON.stringify(receipt, null, 2) + "\n",
    { flag: "wx", mode: 0o600 });
  console.log(JSON.stringify({ status: "passed", checks: checks.map(item => item.name) }));
} catch (error) {
  await activePage?.screenshot({ path: join(output, "intake-recovery-failure.png"), fullPage: true }).catch(() => {});
  await writeFile(join(output, "intake-recovery-failure.json"), JSON.stringify({
    status: "failed", checkedAt: new Date().toISOString(),
    error: error instanceof Error ? error.message : String(error), checks, browserErrors,
  }, null, 2) + "\n", { flag: "wx", mode: 0o600 }).catch(() => {});
  throw error;
} finally {
  await browser.close();
}
