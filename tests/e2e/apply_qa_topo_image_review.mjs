/** Apply a completed, source-bound image review through isolated QA's normal API. */
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { appendFile, readFile } from "node:fs/promises";
import { chromium } from "@playwright/test";
import { pageRecordsSha256 } from "../../apps/api/dist/topoRecords.js";

const documentId = process.env.QA_TOPO_DOCUMENT_ID;
const manifestPath = process.env.QA_TOPO_REVIEW_MANIFEST;
const checkpointPath = process.env.QA_TOPO_REVIEW_CHECKPOINT;
const browserPort = Number(process.env.QA_BROWSER_PORT ?? "4443");
const apply = process.env.QA_TOPO_APPLY_REVIEW === "1";
const directBrowser = process.env.QA_TOPO_DIRECT_BROWSER === "1";
const imageIssueCodes = new Set(["image_unresolved", "image_assessment_contradiction",
  "uncited_image_label", "image_region_unassessed", "image_pass_disagreement",
  "model_image_region_mismatch"]);
if (!/^[0-9a-f-]{36}$/u.test(documentId ?? "") || !manifestPath ||
    !Number.isInteger(browserPort) || browserPort < 1 || browserPort > 65535 ||
    (apply && !checkpointPath)) {
  throw new Error("Set exact QA_TOPO_DOCUMENT_ID, QA_TOPO_REVIEW_MANIFEST and QA_BROWSER_PORT; apply also needs QA_TOPO_REVIEW_CHECKPOINT");
}
const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
assert.equal(manifest.schemaVersion, "rockingest.cabo-page-image-review-plan.v1");
assert.equal(manifest.documentId, documentId);
assert.equal(manifest.status, "page-binding-reviewed");
assert.equal(manifest.sourceArchiveSha256,
  "c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3");
assert.ok(/^[a-f0-9]{64}$/u.test(manifest.sourceEvidenceSha256 ?? ""));
assert.ok(Array.isArray(manifest.entries) && manifest.entries.length > 0);
assert.ok(Array.isArray(manifest.pageReviews) && manifest.pageReviews.length > 0);
const entries = new Map();
const reviewedAssets = new Map();
for (const entry of manifest.entries) {
  assert.ok(Number.isInteger(entry.pageNumber) && entry.pageNumber >= 1 && entry.pageNumber <= 121);
  assert.ok(typeof entry.regionKey === "string" && entry.regionKey.length > 0);
  assert.ok(/^[a-f0-9]{64}$/u.test(entry.sourceAssetSha256 ?? ""));
  assert.equal(entry.pageBindingReviewed, true);
  assert.ok(["cited_labels", "no_route_labels", "unlinked_labels"].includes(entry.humanProvisionalDecision));
  assert.ok(Array.isArray(entry.labels));
  assert.equal(entry.humanProvisionalDecision === "no_route_labels", entry.labels.length === 0);
  assert.ok(typeof entry.observation === "string" && entry.observation.trim().length > 12);
  const key = `${entry.pageNumber}:${entry.regionKey}`;
  assert.ok(!entries.has(key), `Duplicate image decision ${key}`);
  entries.set(key, entry);
  const assetDecision = JSON.stringify([entry.humanProvisionalDecision,entry.labels]);
  if (reviewedAssets.has(entry.sourceAssetSha256))
    assert.equal(assetDecision,reviewedAssets.get(entry.sourceAssetSha256),
      `Reused original asset has conflicting decisions at ${key}`);
  else reviewedAssets.set(entry.sourceAssetSha256,assetDecision);
}
const pageReviews = new Map();
for (const review of manifest.pageReviews) {
  assert.ok(Number.isInteger(review.pageNumber) && review.pageNumber >= 1 && review.pageNumber <= 121);
  assert.equal(review.reviewed, true);
  assert.ok(/^[a-f0-9]{64}$/u.test(review.pageRecordsSha256 ?? ""));
  assert.ok(typeof review.note === "string" && review.note.trim().length > 12);
  assert.ok(!pageReviews.has(review.pageNumber), `Duplicate page review ${review.pageNumber}`);
  pageReviews.set(review.pageNumber, review);
}
for (const entry of entries.values())
  assert.ok(pageReviews.has(entry.pageNumber), `Missing page review ${entry.pageNumber}`);

const browser = await chromium.launch({headless:true,
  executablePath:process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium"});
try {
  const context = await browser.newContext({ignoreHTTPSErrors:true});
  await context.addCookies([
    {name:"__Host-topomare-session",value:"rockingest-e2e-session",domain:"rockingest.topomare.de",
      path:"/",secure:true,httpOnly:true},
    {name:"__Host-topomare-csrf",value:"rockingest-e2e-csrf",domain:"rockingest.topomare.de",
      path:"/",secure:true}
  ]);
  if (!directBrowser) await context.route("**/*", async route => {
    const address = new URL(route.request().url());
    if (address.protocol !== "https:" || address.hostname !== "rockingest.topomare.de" || address.port) {
      await route.abort(); return;
    }
    if (apply && address.pathname === "/" && route.request().isNavigationRequest()) {
      // Keep a same-origin browser driver without the inbox's periodic reads.
      // Every review request still crosses the real QA gateway and IAM boundary.
      await route.fulfill({status:200,contentType:"text/html",
        body:"<!doctype html><title>Isolated QA review driver</title>"});
      return;
    }
    const response = await route.fetch({
      url:`https://127.0.0.1:${browserPort}${address.pathname}${address.search}`,
      headers:{...route.request().headers(),host:"rockingest.topomare.de"},
      maxRedirects:0, timeout:120000
    });
    await route.fulfill({response});
  });
  const page = await context.newPage();
  page.setDefaultTimeout(120000);
  const navigation = await page.goto(`https://rockingest.topomare.de${directBrowser && apply ?
    "/api/v1/auth/session" : "/"}`, {waitUntil:"domcontentloaded",timeout:120000});
  assert.equal(navigation.status(),200);
  assert.equal(new URL(page.url()).origin,"https://rockingest.topomare.de");
  if (directBrowser && apply) assert.equal((await navigation.json()).authenticated,true);
  const prefix = `/api/workspace/v1/documents/${documentId}/topo-records`;
  async function api(path, method="GET", body) {
    const result = await page.evaluate(async ({path,method,body}) => {
      const response = await fetch(path,{method,credentials:"same-origin",cache:"no-store",
        headers:method === "POST" ? {"content-type":"application/json",
          "x-topomare-csrf":"rockingest-e2e-csrf"} : {},
        ...(body === undefined ? {} : {body:JSON.stringify(body)})});
      return {status:response.status,body:await response.json()};
    },{path,method,body});
    if (result.status < 200 || result.status >= 300)
      throw new Error(`${method} ${path}: ${result.status} ${result.body?.code ?? "unknown"}`);
    return result.body;
  }
  const workspace = await api(prefix);
  assert.equal(workspace.sourceKind, "web_snapshot");
  assert.equal(workspace.sourceSha256, manifest.sourceArchiveSha256);
  assert.equal(workspace.sourceEvidenceSha256, manifest.sourceEvidenceSha256);
  assert.equal(workspace.reviewStatus, "pending");
  assert.ok(workspace.revisionId && workspace.sourceEvidenceSha256);
  const pages = new Map(workspace.pages.map(item => [item.pageNumber,item]));
  assert.equal(pages.size, 121);
  const imageIssues = new Map();
  for (const issue of workspace.issues.filter(item => imageIssueCodes.has(item.code))) {
    const sourcePage = workspace.pages.find(item => item.id === issue.pageId);
    assert.ok(sourcePage && issue.field);
    const key = `${sourcePage.pageNumber}:${issue.field}`;
    if (!imageIssues.has(key)) imageIssues.set(key, issue);
  }
  for (const key of imageIssues.keys()) assert.ok(entries.has(key), `Unreviewed image issue ${key}`);
  for (const issue of workspace.issues.filter(item => item.code === "visual_verification_required")) {
    const sourcePage = workspace.pages.find(item => item.id === issue.pageId);
    assert.ok(sourcePage && pageReviews.has(sourcePage.pageNumber),
      `Missing visual review for source page ${sourcePage?.pageNumber ?? issue.pageId}`);
  }
  for (const [key, entry] of entries) {
    const sourcePage = pages.get(entry.pageNumber);
    assert.ok(sourcePage, `Missing source page ${entry.pageNumber}`);
    const region = sourcePage.imageRegions.find(item => item.regionKey === entry.regionKey);
    assert.equal(region?.sourceAssetSha256, entry.sourceAssetSha256, `Source asset changed at ${key}`);
    const assessment = workspace.imageAssessments.find(item => item.pageId === sourcePage.id &&
      item.regionKey === entry.regionKey);
    assert.ok(imageIssues.has(key) || assessment?.humanCorrectionId ||
      assessment?.decision === "no_route_labels" && entry.humanProvisionalDecision === "unlinked_labels",
    `No reviewable image discrepancy at ${key}`);
  }
  console.log(JSON.stringify({phase:"validated",imageIssueRegions:imageIssues.size,
    reviewedEntries:entries.size,pageReviews:pageReviews.size,apply,directBrowser}));
  if (apply) {
  let revisionId = workspace.revisionId;
  const donePageChecks = new Map();
  try {
    for (const line of (await readFile(checkpointPath,"utf8")).split("\n")) {
      if (!line.trim()) continue;
      const item = JSON.parse(line);
      if (item.kind === "page_check" && item.sourceEvidenceSha256 === workspace.sourceEvidenceSha256)
        donePageChecks.set(item.pageNumber,item.pageRecordsSha256);
    }
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  for (const review of [...pageReviews.values()].sort((a,b) => a.pageNumber-b.pageNumber)) {
    const sourcePage = pages.get(review.pageNumber);
    assert.ok(sourcePage,`Page review is outside the captured source: ${review.pageNumber}`);
    const recordsSha256 = pageRecordsSha256(workspace.units,workspace.records,sourcePage.id);
    assert.equal(recordsSha256,review.pageRecordsSha256,
      `Final reviewed records changed on page ${review.pageNumber}`);
    if (donePageChecks.get(review.pageNumber) === recordsSha256 && !workspace.issues.some(issue =>
      issue.code === "visual_verification_required" && issue.pageId === sourcePage.id)) continue;
    const result = await api(`${prefix}/pages/${sourcePage.id}/visual-check`,"POST",{
      requestId:randomUUID(),revisionId,sourceEvidenceSha256:workspace.sourceEvidenceSha256,
      decision:"verified",note:review.note.trim()});
    revisionId = result.revision.id;
    assert.equal(result.check.pageRecordsSha256,recordsSha256,
      `Page records changed while checking page ${review.pageNumber}`);
    await appendFile(checkpointPath,JSON.stringify({kind:"page_check",pageNumber:review.pageNumber,
      sourceEvidenceSha256:workspace.sourceEvidenceSha256,pageRecordsSha256:recordsSha256,revisionId})+"\n");
  }
  for (const [key, entry] of [...entries].sort((a,b) => {
    const [ap,ar]=a[0].split(":").map(Number),[bp,br]=b[0].split(":").map(Number);
    return ap-bp || ar-br;
  })) {
    const sourcePage = pages.get(entry.pageNumber);
    const assessment = workspace.imageAssessments.find(item => item.pageId === sourcePage.id &&
      item.regionKey === entry.regionKey);
    if (assessment?.humanCorrectionId) {
      assert.equal(assessment.decision,entry.humanProvisionalDecision,
        `Existing human decision differs at ${key}`);
      assert.deepEqual(assessment.labels,entry.labels,`Existing human labels differ at ${key}`);
      continue;
    }
    const issue = imageIssues.get(key);
    const issueSha256 = issue?.sha256 ?? assessment?.sha256;
    assert.ok(issueSha256,`Missing issue hash at ${key}`);
    const result = await api(`${prefix}/images/resolve`,"POST",{
      requestId:randomUUID(),revisionId,sourceEvidenceSha256:workspace.sourceEvidenceSha256,
      issueSha256,pageId:sourcePage.id,regionKey:entry.regionKey,
      decision:entry.humanProvisionalDecision,labels:entry.labels,
      ...(entry.humanProvisionalDecision === "unlinked_labels" ?
        {sourceAssetSha256:entry.sourceAssetSha256} : {}),
      reason:entry.observation.trim()});
    revisionId = result.revisionId;
    await appendFile(checkpointPath,JSON.stringify({kind:"image_decision",pageNumber:entry.pageNumber,
      regionKey:entry.regionKey,sourceAssetSha256:entry.sourceAssetSha256,
      sourceEvidenceSha256:workspace.sourceEvidenceSha256,revisionId})+"\n");
  }
  const final = await api(prefix);
  const remaining = final.issues.filter(item => imageIssueCodes.has(item.code));
  assert.equal(remaining.length,0,`Remaining image issues: ${remaining.length}`);
  assert.equal(final.imageAssessments.filter(item => item.decision === "unresolved").length,0,
    "A model image assessment remains unresolved");
  assert.equal(final.issues.filter(item => item.code === "image_labels_unexamined").length,0,
    "A source page still lacks an image label assessment");
  console.log(JSON.stringify({phase:"applied",revisionId:final.revisionId,
    imageIssueRegionsResolved:imageIssues.size,remainingImageIssues:remaining.length}));
  if (process.env.QA_TOPO_APPROVE === "1") {
    assert.equal(final.ready,true,`Final verification still blocked: ${final.blockers.join("; ")}`);
    assert.deepEqual(final.issues,[]);
    const approval = await api(`${prefix}/approve`,"POST",{requestId:randomUUID(),
      revisionId:final.revisionId,reviewSetSha256:final.reviewSetSha256});
    await appendFile(checkpointPath,JSON.stringify({kind:"approval",revisionId:approval.revisionId,
      approvalId:approval.id,artifactSha256:approval.artifactSha256})+"\n");
    console.log(JSON.stringify({phase:"approved",...approval}));
  }
  }
} finally {
  await browser.close();
}
