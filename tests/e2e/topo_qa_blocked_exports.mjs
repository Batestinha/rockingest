/** Read-only export checks and rejected stale writes through the isolated QA gateway. */
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { chromium } from "@playwright/test";

const cases = JSON.parse(await readFile(process.env.QA_TOPO_FORMAT_MANIFEST, "utf8"));
assert.deepEqual(cases.map(item => item.format).sort(), ["DOCX", "ZIP", "image", "PDF"].sort());
for (const item of cases) assert.match(item.documentId, /^[a-f0-9-]{36}$/u);
const baiaId = process.env.QA_TOPO_APPROVED_DOCUMENT_ID;
assert.match(baiaId, /^[a-f0-9-]{36}$/u);
const port = Number(process.env.QA_BROWSER_PORT ?? "4443");
assert.ok(Number.isSafeInteger(port) && port > 0 && port < 65536);
const origin = "https://rockingest.topomare.de";
const browser = await chromium.launch({ headless: true,
  executablePath: process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium" });
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  await context.addCookies([
    { name: "__Host-topomare-session", value: "rockingest-e2e-session",
      domain: "rockingest.topomare.de", path: "/", secure: true, httpOnly: true },
    { name: "__Host-topomare-csrf", value: "rockingest-e2e-csrf",
      domain: "rockingest.topomare.de", path: "/", secure: true }
  ]);
  await context.route("**/*", async route => {
    const request = route.request(), url = new URL(request.url());
    assert.equal(url.origin, origin);
    if (url.pathname === "/" && request.isNavigationRequest()) {
      await route.fulfill({ status: 200, contentType: "text/html", body: "<title>QA export checks</title>" });
      return;
    }
    const response = await route.fetch({
      url: `https://127.0.0.1:${port}${url.pathname}${url.search}`,
      headers: { ...request.headers(), host: "rockingest.topomare.de" }, maxRedirects: 0
    });
    await route.fulfill({ response });
  });
  const page = await context.newPage();
  await page.goto(origin);
  const request = (path, payload) => page.evaluate(async ({ path, payload }) => {
    const response = await fetch(path, { credentials: "same-origin",
      ...(payload ? { method: "POST", headers: { "content-type": "application/json",
        "x-topomare-csrf": "rockingest-e2e-csrf" }, body: JSON.stringify(payload) } : {}) });
    return { status: response.status, body: await response.json() };
  }, { path, payload });
  const write = async (path, payload) => {
    const deadline = Date.now() + 60000;
    while (true) {
      const response = await request(path, payload);
      if (response.status !== 409 || response.body.error !== "concurrent_review_change") return response;
      assert.ok(Date.now() < deadline, "Concurrent QA review did not release its lock within one minute");
      await page.waitForTimeout(1000);
    }
  };
  const results = [];
  for (const item of cases) {
    const base = `/api/workspace/v1/documents/${item.documentId}`;
    const pages = await request(`${base}/pages?limit=30&offset=0`);
    assert.equal(pages.status, 200);
    assert.equal(pages.body.ingestionRun.status, "completed");
    assert.equal(pages.body.pages.length, 1);
    const exported = await request(`${base}/topo-export`);
    assert.equal(exported.status, 409);
    assert.equal(exported.body.code, "topo_export_blocked");
    assert.ok(exported.body.blockers.includes("Source inventory and records have not been built"));
    assert.ok(exported.body.blockers.includes("Human export approval is required"));
    results.push({ format: item.format, documentId: item.documentId, ingestion: "completed",
      pages: 1, exportStatus: exported.status, blockers: exported.body.blockers });
  }
  const base = `/api/workspace/v1/documents/${baiaId}`;
  const before = await request(`${base}/topo-records`);
  assert.equal(before.status, 200);
  assert.equal(before.body.exportReady, true);
  const artifactBefore = await request(`${base}/topo-export`);
  assert.equal(artifactBefore.status, 200);
  const rejectedApproval = await write(`${base}/topo-records/approve`, {
    requestId: randomUUID(), revisionId: randomUUID(), reviewSetSha256: before.body.reviewSetSha256 });
  assert.equal(rejectedApproval.status, 409, JSON.stringify(rejectedApproval.body));
  assert.equal(rejectedApproval.body.error, "stale_topo_review");
  const rejectedPage = await write(`${base}/topo-records/pages/${before.body.pages[0].id}/visual-check`, {
    requestId: randomUUID(), revisionId: before.body.revisionId,
    sourceEvidenceSha256: "0".repeat(64), decision: "verified", note: "Synthetic stale review gate check" });
  assert.equal(rejectedPage.status, 409, JSON.stringify(rejectedPage.body));
  assert.equal(rejectedPage.body.error, "stale_topo_review");
  const after = await request(`${base}/topo-records`);
  assert.deepEqual(after, before);
  assert.deepEqual(await request(`${base}/topo-export`), artifactBefore);
  console.log(JSON.stringify({ formats: results, staleApproval: "rejected",
    stalePageCheck: "rejected", approvedRevisionPreserved: before.body.revisionId }));
} finally {
  await browser.close();
}
