#!/usr/bin/env node
// Synthetic Viewer authorization regression against the built React workspace.
// This fixture does not stand in for a real source or Rockingest agent E2E.
import assert from "node:assert/strict";
import { readFile, mkdir } from "node:fs/promises";
import { resolve, extname, join } from "node:path";
import { chromium } from "playwright";

const dist = resolve(process.env.ROCKINGEST_WEB_DIST ?? "apps/web/dist");
const output = resolve(process.env.ROCKINGEST_VIEWER_OUTPUT ?? "artifacts/viewer-browser");
const origin = "https://rockingest.topomare.de";
const userId = "11111111-1111-4111-8111-111111111111";
const sourceId = "22222222-2222-4222-8222-222222222222";
const documentId = "33333333-3333-4333-8333-333333333333";
const cycleId = "44444444-4444-4444-8444-444444444444";
const pageIds = ["55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552"];
const factIds = ["66666666-6666-4666-8666-666666666661", "66666666-6666-4666-8666-666666666662"];
const timestamp = "2026-09-26T00:00:00Z";
const digest = "a".repeat(64);
const sourceImage = (wall, route) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="640" height="440"><rect width="640" height="440" fill="white"/><text x="42" y="90" font-size="30">Synthetic source page</text><text x="42" y="175" font-size="23">${wall}</text><text x="42" y="220" font-size="22">${route}</text></svg>`)}`;
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon" };

const queue = { items: [{
  sourceId, sourceKind: "file", displayName: "Synthetic guide.pdf", sourceUrl: null,
  documentId, cycleId, cycleState: "active", monitorState: null, status: "review",
  snapshotCount: 0, createdAt: timestamp,
}], total: 1, pollAfterMs: 30000 };
const detail = {
  source: { kind: "file", id: sourceId, documentId, currentDocumentId: documentId, monitorState: null,
    snapshotStatus: null, latestCheckStatus: null, latestCheckError: null },
  cycle: { id: cycleId, state: "active", runStatus: "completed", createdAt: timestamp },
  cycles: [{ id: cycleId, state: "active", runStatus: "completed", createdAt: timestamp }],
  currentCycleId: cycleId, copyReady: true, workflowBlockers: [], issues: [], coverageIssues: [], revision: digest,
  pages: [
    { id: pageIds[0], pageNumber: 1, sourceUrl: null, text: "North Wall. Blue Route 6a, 7 bolts.", imageUrl: sourceImage("North Wall", "Blue Route 6a 7 bolts"), sourceTables: [],
      evidenceSha256: digest, proposedOutputSha256: digest, decision: "pending", feedbackPrompt: null, decisionActorId: null,
      facts: [{ id: factIds[0], entityType: "sport_route", displayName: "Blue Route", payload: { name: "Blue Route", grade: "6a", protectionCount: 7 },
        citations: [{ sourceText: "Blue Route 6a 7 bolts", pageNumber: 1 }], proposalStatus: "pending", requiredParentFactIds: [] }], unresolvedFacts: [] },
    { id: pageIds[1], pageNumber: 2, sourceUrl: null, text: "South Wall. Red Route 6b, 8 bolts.", imageUrl: null,
      sourceTables: [{tableKey:"source-routes",headers:["Name","Grade","Protection"],rows:[{rowIndex:0,
        cells:[{columnIndex:0,text:"Red Route"},{columnIndex:1,text:"6b"},{columnIndex:2,text:"8 bolts"}]}]}],
      evidenceSha256: digest, proposedOutputSha256: digest, decision: "pending", feedbackPrompt: null, decisionActorId: null,
      facts: [{ id: factIds[1], entityType: "sport_route", displayName: "Red Route", payload: { name: "Red Route", grade: "6b", protectionCount: 8 },
        citations: [{ sourceText: "Red Route 6b 8 bolts", pageNumber: 2 }], proposalStatus: "pending", requiredParentFactIds: [] }], unresolvedFacts: [] },
  ],
  timeline: [], snapshots: [], snapshotTotal: 0, batches: [], purgeReceipt: null, retired: null,
};

async function run() {
  await mkdir(output, { recursive: true });
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/usr/bin/chromium-browser",
    headless: true, args: ["--disable-dev-shm-usage", "--disable-gpu"],
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, serviceWorkers: "block" });
  const page = await context.newPage();
  const browserErrors = [];
  const mutations = [];
  let viewGranted = true;
  page.on("pageerror", error => browserErrors.push(String(error)));
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (request.method() !== "GET") {
      mutations.push(`${request.method()} ${url.pathname}`);
      return route.fulfill({ status: 403, contentType: "application/json", body: '{"error":"viewer_mutation_forbidden"}' });
    }
    const json = (status, body) => route.fulfill({ status, contentType: "application/json", headers: { "cache-control": "no-store" }, body: JSON.stringify(body) });
    if (url.pathname === "/api/v1/auth/session") return json(200, { authenticated: true, user: { id: userId, displayName: "Synthetic Viewer" } });
    if (url.pathname.endsWith("/view-authorization")) return json(viewGranted ? 200 : 403,
      viewGranted ? { schemaVersion: 1, authorized: true, applicationKey: "climbing-ingest", permissionKey: "climbing_ingest.view", topomareUserId: userId, accountStatus: "ACTIVE" } : { error: "climbing_ingest_view_authorization_denied" });
    if (url.pathname.endsWith("-authorization")) return json(403, { error: "viewer_mutation_grant_denied" });
    if (url.pathname === "/api/workspace/v1/source-queue") return json(200, queue);
    if (url.pathname === `/api/workspace/v1/sources/${sourceId}/detail`) return json(200, detail);
    if (url.pathname.startsWith("/api/")) throw new Error(`Unexpected API read ${url.pathname}`);
    const filename = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
    const path = resolve(dist, filename);
    assert.ok(path.startsWith(`${dist}/`), "Static asset escaped dist");
    const data = await readFile(path);
    return route.fulfill({ status: 200, contentType: mime[extname(path)] ?? "application/octet-stream", body: data });
  });
  try {
    await page.goto(origin);
    await page.getByRole("heading", { name: "Source queue" }).waitFor();
    await page.getByText("Synthetic Viewer").waitFor();
    assert.equal(await page.getByText("Add sources").count(), 0);
    assert.equal(await page.getByRole("button", { name: "Settings" }).count(), 0);
    await page.getByRole("button", { name: "Open source" }).click();
    await page.getByText("Page review", { exact: true }).waitFor();
    await page.getByRole("heading", { name: "Proposed facts" }).waitFor();
    await page.getByText("Blue Route", { exact: true }).waitFor();
    await page.getByText("“Blue Route 6a 7 bolts”", { exact: true }).waitFor();
    await page.getByRole("img", { name: "Source page 1" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Approve page" }).count(), 0);
    assert.equal(await page.getByRole("button", { name: "Save groups and submit when ready" }).count(), 0);
    await page.getByRole("button", { name: /Page 2/ }).click();
    await page.getByRole("table").getByRole("cell", { name: "Red Route" }).waitFor();
    await page.getByRole("table").getByRole("cell", { name: "8 bolts" }).waitFor();
    assert.equal(await page.getByRole("img", { name: "Source page 2" }).count(), 0);
    await page.screenshot({ path: join(output, "viewer-source.png"), fullPage: true });
    assert.deepEqual(mutations, []);
    await page.goto(`${origin}/?view=settings`);
    await page.getByRole("heading", { name: "Source queue" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Settings" }).count(), 0);
    viewGranted = false;
    await page.reload();
    await page.getByText("This account has no Rockingest view grant.").waitFor();
    assert.equal(await page.getByText("Page review", { exact: true }).count(), 0);
    assert.deepEqual(mutations, []);
    assert.deepEqual(browserErrors, []);
  } catch (error) {
    await page.screenshot({ path: join(output, "viewer-failure.png"), fullPage: true }).catch(() => {});
    process.stderr.write(`Viewer fixture failed: ${String(error)}\nBrowser errors: ${JSON.stringify(browserErrors)}\nPage text: ${(await page.locator("body").innerText().catch(() => "" )).slice(0, 2500)}\n`);
    throw error;
  } finally {
    await browser.close();
  }
  process.stdout.write(`Synthetic Viewer browser regression passed; screenshot: ${join(output, "viewer-source.png")}\n`);
}

await run();
