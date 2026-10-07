/** Browser-to-gateway/API/DB audit of the retained, isolated topo QA sources. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const require = createRequire(process.env.QA_TEST_PACKAGE_JSON ?? new URL("../../package.json", import.meta.url));
const { chromium, firefox } = require("@playwright/test");
const origin = "https://rockingest.topomare.de";
const host = "rockingest.topomare.de";
const port = Number(process.env.QA_BROWSER_PORT ?? "4443");
const caboDocumentId = process.env.QA_UI_CABO_DOCUMENT_ID;
const baiaDocumentId = process.env.QA_UI_BAIA_DOCUMENT_ID;
const output = process.env.QA_UI_OUTPUT_DIR ?? await mkdtemp(join(tmpdir(), "rockingest-ui-e2e-"));
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/u;
assert.ok(Number.isInteger(port) && port > 0 && port < 65536);
assert.match(caboDocumentId ?? "", uuid, "Set the Cabo document ID from this isolated QA stack");
assert.match(baiaDocumentId ?? "", uuid, "Set the Baía document ID from this isolated QA stack");
await mkdir(output, { recursive: true, mode: 0o700 });

const checks = [];
const errors = [];
const requestFailures = [];
const expectedDownloadUrls = new Set();
const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");
const expectedSources = [
  { label: "Cabo", documentId: caboDocumentId, pages: 121, rows: 862 },
  { label: "Baía", documentId: baiaDocumentId, pages: 5, rows: 76 },
];

async function routeQa(context) {
  await context.addCookies([
    { name: "__Host-topomare-session", value: "rockingest-e2e-session", domain: host,
      path: "/", secure: true, httpOnly: true },
    { name: "__Host-topomare-csrf", value: "rockingest-e2e-csrf", domain: host,
      path: "/", secure: true },
  ]);
  if (process.env.QA_DIRECT_BROWSER === "1") {
    await context.route("**/*", async route => {
      assert.equal(route.request().method(), "GET", "The retained-source audit must not write");
      await route.continue();
    });
    return;
  }
  await context.route("**/*", async route => {
    const request = route.request();
    const address = new URL(request.url());
    assert.equal(request.method(), "GET", "The retained-source browser audit must not write");
    if (address.protocol !== "https:" || address.hostname !== host || address.port) {
      await route.abort("blockedbyclient");
      return;
    }
    const response = await route.fetch({
      url: `https://127.0.0.1:${port}${address.pathname}${address.search}`,
      headers: { ...request.headers(), host }, maxRedirects: 0, timeout: 180000,
    });
    await route.fulfill({ response });
  });
}

async function api(page, path) {
  return page.evaluate(async url => {
    const response = await fetch(url, { credentials: "same-origin" });
    return { status: response.status, body: await response.json() };
  }, path);
}

async function sourceQueue(page) {
  const items = [];
  for (let offset = 0; ; offset += 30) {
    const response = await api(page, `/api/workspace/v1/source-queue/v2?limit=30&offset=${offset}`);
    assert.equal(response.status, 200, "The QA Platform browser session must be accepted");
    assert.ok(Array.isArray(response.body.items));
    items.push(...response.body.items);
    if (items.length >= response.body.total) return items;
    assert.ok(response.body.items.length, "Source queue pagination must advance");
  }
}

async function decodedImage(locator) {
  return locator.evaluate(image => new Promise(resolve => {
    if (image.complete) return resolve(image.naturalWidth > 0 && image.naturalHeight > 0);
    const timeout = setTimeout(() => resolve(false), 15000);
    image.addEventListener("load", () => { clearTimeout(timeout); resolve(image.naturalWidth > 0 && image.naturalHeight > 0); }, { once: true });
    image.addEventListener("error", () => { clearTimeout(timeout); resolve(false); }, { once: true });
  }));
}

async function independentScroll(page) {
  const selectors = [".source-page-evidence", ".source-page-facts", ".source-page-extraction"];
  const result = await page.evaluate(selectors => {
    const panes = selectors.map(selector => document.querySelector(selector));
    if (panes.some(pane => !pane)) throw new Error("Source, AI feedback, or extracted table pane is missing");
    const before = panes.map(pane => pane.scrollTop);
    const styles = panes.map(pane => getComputedStyle(pane).overflowY);
    const scrollable = panes.map(pane => pane.scrollHeight > pane.clientHeight + 8);
    for (let index = 0; index < panes.length; index++) {
      if (!scrollable[index]) continue;
      panes[index].scrollTop = Math.min(80, panes[index].scrollHeight - panes[index].clientHeight);
      if (panes[index].scrollTop <= before[index]) throw new Error(`Pane ${index} did not scroll`);
      for (let other = 0; other < panes.length; other++) {
        if (other !== index && panes[other].scrollTop !== before[other])
          throw new Error(`Scrolling pane ${index} moved pane ${other}`);
      }
      panes[index].scrollTop = before[index];
    }
    const boxes = panes.map(pane => pane.getBoundingClientRect().toJSON());
    return { styles, scrollable, boxes, horizontalOverflow:
      document.documentElement.scrollWidth > document.documentElement.clientWidth + 2 };
  }, selectors);
  assert.deepEqual(result.styles, ["auto", "auto", "auto"]);
  assert.ok(result.scrollable[0], "Cabo original should have its own scroll range");
  // Short tables can fit in the enlarged pane; scroll only when content overflows.
  assert.ok(result.boxes[2].width >= result.boxes[0].width + result.boxes[1].width - 35,
    "The extracted table should span the width below source and AI feedback");
  assert.equal(result.horizontalOverflow, false);
  return result;
}

async function downloadCurrent(page, source) {
  const endpoint = `/api/workspace/v1/documents/${source.documentId}/topo-export`;
  const response = await api(page, endpoint);
  if (!source.topo?.reviewStatus || source.topo.reviewStatus !== "approved") {
    assert.equal(response.status, 409);
    assert.equal(response.body.code, "topo_export_blocked");
    assert.equal(await page.getByRole("link", { name: "Download approved records" }).count(), 0);
    return { status: 409 };
  }
  assert.equal(response.status, 200);
  assert.equal(response.body.schemaVersion, "rockingest.topo-export.v2");
  assert.equal(response.body.review.status, "approved");
  assert.equal(response.body.verification.counts.routeRows, source.rows);
  const link = page.getByRole("link", { name: "Download approved records" });
  await link.waitFor();
  expectedDownloadUrls.add(new URL(endpoint, origin).href);
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  const bytes = await readFile(await download.path());
  assert.deepEqual(JSON.parse(bytes.toString("utf8")), response.body);
  return { status: 200, sha256: sha256(bytes), rows: source.rows };
}

async function retainedV1(page, documentId) {
  const response = await api(page, `/api/workspace/v1/documents/${documentId}/topo-records`);
  assert.equal(response.status, 200);
  for (const revision of response.body.approvedRevisions ?? []) {
    const path = `/api/workspace/v1/documents/${documentId}/topo-export/${revision.revisionId}`;
    const exportResponse = await api(page, path);
    if (exportResponse.status !== 200 || exportResponse.body.schemaVersion !== "rockingest.topo-export.v1") continue;
    const link = page.locator(`a[href="${path}"]`);
    await link.waitFor();
    expectedDownloadUrls.add(new URL(path, origin).href);
    const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
    assert.deepEqual(JSON.parse((await readFile(await download.path())).toString("utf8")), exportResponse.body);
    return revision.revisionId;
  }
  return null;
}

async function run() {
  let sources = [];
  const browser = await chromium.launch({ headless: true,
    executablePath: process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium" });
  try {
    const context = await browser.newContext({ ignoreHTTPSErrors: true, acceptDownloads: true,
      serviceWorkers: "block", viewport: { width: 1440, height: 900 } });
    await routeQa(context);
    const page = await context.newPage();
    page.setDefaultTimeout(120000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("requestfailed", request => {
      const reason = request.failure()?.errorText ?? "unknown";
      // Chromium reports an aborted navigation when it hands an attachment to
      // its download manager; the downloaded bytes are verified separately.
      if (reason === "net::ERR_ABORTED" && expectedDownloadUrls.has(request.url())) return;
      requestFailures.push({ url: request.url(), reason });
    });
    await page.goto(origin, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Source queue" }).waitFor();
    assert.equal(Number(await page.getByLabel("New URL capture interval in days").inputValue()), 30);
    checks.push({ name: "queue_and_monthly_default", passed: true });
    const queue = await sourceQueue(page);
    sources = expectedSources.map(expected => {
      const item = queue.find(candidate => candidate.documentId === expected.documentId);
      assert.ok(item, `${expected.label} document is missing from the isolated QA source queue`);
      return { ...expected, ...item };
    });
    for (const source of sources) {
      await page.goto(`${origin}/?view=source&source=${source.sourceId}`,
        { waitUntil: "domcontentloaded" });
      await page.getByRole("button", { name: "Review topo records", exact: true }).waitFor();
      const detail = await api(page, `/api/workspace/v1/sources/${source.sourceId}/detail`);
      assert.equal(detail.status, 200);
      assert.equal(detail.body.pages.length, source.pages);
      const selector = page.getByRole("group", { name: "Pages to review" }).getByRole("button");
      assert.equal(await selector.count(), source.pages);
      const samplePages = new Set(source.label === "Cabo" ? [1, 69, 99, 121] : [1, 5]);
      const inspectedPages = process.env.QA_UI_PAGE_MODE === "sample" ? [...samplePages] :
        Array.from({ length: source.pages }, (_, index) => index + 1);
      for (const number of inspectedPages) {
        const button = selector.filter({ hasText: new RegExp(`^Page ${number}(?:\\s|$)`, "u") });
        await button.click();
        await page.getByRole("heading", { name: `Source page ${number}`, exact: true }).waitFor();
        assert.ok(await page.getByRole("region", { name: "Original source page" }).count());
        assert.ok(await page.getByRole("region", { name: "Page records and review" }).count());
        assert.ok(await page.getByRole("region", { name: "Extracted source" }).count());
        const image = page.getByRole("img", { name: `Source page ${number}`, exact: true });
        if (await image.count()) assert.ok(await decodedImage(image), `${source.label} page ${number} image failed`);
        else assert.fail(`${source.label} page ${number} has no displayed original image`);
        if (samplePages.has(number)) {
          const expectedPage = detail.body.pages.find(item => item.pageNumber === number);
          assert.ok(expectedPage);
          const expectedRows = expectedPage.sourceTables.reduce((sum, table) => sum + table.rows.length, 0);
          const renderedRows = await page.locator(".source-page-extraction .ant-table-tbody tr:not(.ant-table-placeholder):not(.ant-table-measure-row)").count();
          assert.equal(renderedRows, expectedRows);
          if (source.label === "Cabo" && number === 69) checks.push({ name: "independent_scroll", passed: true,
            detail: await independentScroll(page) });
          if (source.label === "Cabo" && number === 99 && expectedPage.runtimeReview) {
            const state = expectedPage.runtimeReview.automaticRetryPending ? "Retry pending" :
              expectedPage.runtimeReview.state === "queued" && expectedPage.runtimeReview.automaticRetry ? "Retry scheduled" :
                expectedPage.runtimeReview.state.replaceAll("_", " ").replace(/^./u, letter => letter.toUpperCase());
            await page.getByLabel("Page 99 activity").getByText(`AI Extraction Review: ${state}`).waitFor();
          }
          await page.screenshot({ path: join(output, `${source.label.toLowerCase()}-page-${number}.png`), fullPage: true });
        }
      }
      checks.push({ name: `${source.label.toLowerCase()}_page_sweep`, passed: true,
        pages: inspectedPages.length, totalPages: source.pages, inspectedPages });
      const proposalButton = page.getByRole("button", { name: "Review proposals", exact: true });
      if (await proposalButton.isEnabled()) {
      await proposalButton.click();
      const proposalDialog = page.getByRole("dialog", { name: "Review source-bound RockDB proposal" });
      await proposalDialog.waitFor();
      const proposalResponse = await api(page, `/api/workspace/v1/review/proposals?status=all&limit=20&offset=0&sourceDocumentId=${source.documentId}`);
      assert.equal(proposalResponse.status, 200);
      if (proposalResponse.body.proposals.length) await proposalDialog.getByLabel("RockDB proposal", { exact: true }).waitFor();
      else await proposalDialog.getByText("No proposals on this page match the selected source cycle", { exact: true }).waitFor();
      const proposed = await proposalDialog.getByRole("button", { name: "Record Final Stamp for this proposal", exact: true }).count();
      assert.equal(await proposalDialog.getByRole("button", { name: "Record Final Stamp", exact: true }).count(), 0);
      assert.equal(await proposalDialog.getByText(/whole revision/u).count(), 0);
      checks.push({ name: `${source.label.toLowerCase()}_individual_proposal_review`, passed: true, proposed: Boolean(proposed) });
      await proposalDialog.getByRole("button", { name: "Close review", exact: true }).click();
      } else {
        await page.getByText("This source has no RockDB candidate identities. Topo export review remains available in its workspace.", { exact: true }).first().waitFor();
        checks.push({ name: `${source.label.toLowerCase()}_no_proposals_has_no_stamp`, passed: true });
      }
      await page.getByRole("button", { name: "Review topo records", exact: true }).click();
      await page.getByRole("heading", { name: "Structured topo records" }).waitFor();
      const topo = await api(page, `/api/workspace/v1/documents/${source.documentId}/topo-records`);
      assert.equal(topo.status, 200);
      assert.equal(topo.body.pages.length, source.pages);
      const topoImage = page.getByRole("img", { name: "Immutable source page 1" });
      if (await topoImage.count()) assert.ok(await decodedImage(topoImage));
      const download = await downloadCurrent(page, source);
      checks.push({ name: `${source.label.toLowerCase()}_topo_export`, passed: true, ...download });
    }
    const oldRevision = await retainedV1(page, baiaDocumentId);
    assert.ok(oldRevision, "The isolated QA fixture must retain one approved v1 revision");
    checks.push({ name: "retained_v1_download", passed: true, revisionId: oldRevision });
    const blocked = queue.find(item => item.documentId && !expectedSources.some(source => source.documentId === item.documentId)
      && item.topo?.reviewStatus !== "approved");
    if (blocked) {
      const blockedResponse = await api(page, `/api/workspace/v1/documents/${blocked.documentId}/topo-export`);
      assert.equal(blockedResponse.status, 409);
      assert.equal(blockedResponse.body.code, "topo_export_blocked");
      checks.push({ name: "unresolved_export_is_409", passed: true });
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${origin}/?view=source&source=${sources[0].sourceId}`,
      { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Source page 1" }).waitFor();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2);
    assert.equal(overflow, false, "Narrow source review must not overflow horizontally");
    checks.push({ name: "narrow_layout", passed: true });
    assert.deepEqual(errors, []);
    assert.deepEqual(requestFailures, []);
    await context.close();
  } finally {
    await browser.close();
  }
  if (process.env.QA_REQUIRE_FIREFOX === "1") {
    const browser = await firefox.launch({ headless: true,
      ...(process.env.QA_FIREFOX_PATH ? { executablePath: process.env.QA_FIREFOX_PATH } : {}) });
    try {
      const context = await browser.newContext({ ignoreHTTPSErrors: true,
        viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
      await routeQa(context);
      const page = await context.newPage();
      await page.goto(`${origin}/?view=source&source=${sources[0].sourceId}`);
      await page.getByRole("heading", { name: "Source page 1" }).waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2), false);
      checks.push({ name: "firefox_desktop_layout", passed: true });
    } finally { await browser.close(); }
  }
}

try {
  await run();
  const receipt = { schemaVersion: "rockingest.ui-operator-e2e.v1", checkedAt: new Date().toISOString(),
    sourceCommit: process.env.QA_UI_SOURCE_COMMIT ?? null, qaOnly: true, writes: 0, checks,
    browserErrors: errors, requestFailures };
  await writeFile(join(output, "receipt.json"), JSON.stringify(receipt, null, 2) + "\n", { flag: "wx", mode: 0o600 });
  console.log(JSON.stringify({ status: "passed", output, checks: checks.map(item => item.name) }));
} catch (error) {
  await writeFile(join(output, "failure.json"), JSON.stringify({
    status: "failed", checkedAt: new Date().toISOString(),
    error: error.message, checks, browserErrors: errors, requestFailures,
  }, null, 2) + "\n", { flag: "wx", mode: 0o600 }).catch(() => {});
  console.error(JSON.stringify({ status: "failed", output, error: error.message,
    checks: checks.map(item => item.name), browserErrors: errors, requestFailures }));
  process.exitCode = 1;
}
