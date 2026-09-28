/** Read-only binding audit for the recorded Cabo visual observations. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import pg from "pg";
import { currentTopoSource, topoWorkspaceProjection } from "../../apps/api/dist/topoRecordStore.js";
import { pageRecordsSha256, verifyTopoRecords } from "../../apps/api/dist/topoRecords.js";

const root = process.env.QA_TOPO_REVIEW_ROOT;
const output = process.env.QA_TOPO_REVIEW_OUTPUT;
const jobId = "78d9a673-c55d-4fcf-8dd5-3736e3e3c7d9";
const documentId = "64825894-477e-4ebf-b84f-9f7a596b8446";
assert.ok(root && output, "Set QA_TOPO_REVIEW_ROOT and QA_TOPO_REVIEW_OUTPUT");
const read = async name => JSON.parse(await readFile(`${root}/${name}`, "utf8"));
const [draft, master, independent] = await Promise.all([
  read("cabo-page-visual-review-draft-20260927.json"),
  read("cabo-asset-review-working-20260927.json"),
  read("cabo-independent-inventory-20260927.json"),
]);
const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
const imageCodes = new Set(["image_unresolved", "uncited_image_label", "image_pass_disagreement",
  "image_assessment_contradiction", "image_region_unassessed", "model_image_region_mismatch"]);
const display = value => String(value ?? "").replace(/[\s\u200b]+/gu, " ").trim();
try {
  const job = (await pool.query("SELECT * FROM topo_record_jobs WHERE id=$1", [jobId])).rows[0];
  assert.equal(job?.state, "succeeded");
  assert.equal(job.source_document_id, documentId);
  assert.equal(job.discrepancy_retry_count, 1);
  const counts = (await pool.query(`SELECT pass_kind,count(*)::int AS n FROM topo_model_passes
    WHERE job_id=$1 GROUP BY pass_kind`, [jobId])).rows;
  assert.deepEqual(Object.fromEntries(counts.map(item => [item.pass_kind,item.n])),
    {extraction:121,source_census:121,discrepancy_retry:31});
  const current = await currentTopoSource(pool, documentId);
  assert.equal(current.captureComplete, true);
  assert.equal(current.sourceReadable, true);
  const workspace = await topoWorkspaceProjection(pool, documentId);
  assert.equal(workspace.job.id, jobId);
  assert.equal(workspace.reviewStatus, "pending");
  assert.equal(workspace.sourceSha256,
    "c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3");
  assert.ok(workspace.revisionId && workspace.sourceEvidenceSha256);
  const revision = (await pool.query("SELECT independent_receipt FROM topo_record_revisions WHERE id=$1",
    [workspace.revisionId])).rows[0];
  const independentReceipt = revision.independent_receipt;
  const receipt = verifyTopoRecords(workspace.units,workspace.records,{
    expectedPageCount:current.expectedPageCount,actualPageCount:current.pages.length,
    captureComplete:current.captureComplete,sourceReadable:current.sourceReadable,pages:current.pages,
    independentSourceCheckPassed:independentReceipt.issues.length === 0,
    externalIssues:independentReceipt.issues,
    confirmedEmptyPageIds:independentReceipt.confirmedEmptyPageIds ?? [],
    assessedPageImages:workspace.imageAssessments.filter(item => item.decision !== "unresolved")
      .map(item => item.pageId),
  });
  const sourceIssues = receipt.issues.filter(issue =>
    !imageCodes.has(issue.code) && !["visual_verification_required", "independent_source_check_required"]
      .includes(issue.code));
  assert.deepEqual(sourceIssues, [], "Final source or citation issue remains");
  assert.equal(workspace.pages.length, 121);
  assert.equal(draft.pageReviews.length, 121);
  assert.equal(independent.pages.length, 121);
  const assets = new Map(master.assets.map(item => [item.sourceAssetSha256,item]));
  assert.equal(assets.size, master.assets.length);
  const entries = [], pageReviews = [];
  let rows = 0, regions = 0;
  for (const page of current.pages) {
    const printed = independent.pages[page.pageNumber - 1];
    const visual = draft.pageReviews.find(item => item.pageNumber === page.pageNumber);
    const native = workspace.pages.find(item => item.id === page.id);
    assert.equal(page.rawSha256, printed.sha256);
    assert.equal(page.sourceUrl, printed.finalUrl);
    assert.equal(visual.sourceUrl, page.sourceUrl);
    const units = workspace.units.filter(item => item.pageId === page.id);
    const routeUnits = units.filter(item => item.kind === "route_row");
    const headings = units.filter(item => item.kind === "place_heading").map(item => display(item.rawText));
    assert.deepEqual(headings, printed.headings.map(display));
    assert.deepEqual(headings, visual.headings.map(display));
    const sourceRows = printed.tables.flatMap(table => table.rows.map(row => ({
      tableIndex:table.tableIndex,rowIndex:row.rowIndex + 1,
      columns:table.headers.map((header,index) => [index,display(header),display(row.fields[header])]),
    })));
    assert.equal(routeUnits.length, sourceRows.length);
    assert.equal(routeUnits.length, visual.printedRows);
    for (const [index,unit] of routeUnits.entries()) {
      const expected = sourceRows[index];
      assert.equal(Number(/:table:(\d+)$/u.exec(unit.locator.tableKey)?.[1]), expected.tableIndex);
      assert.equal(unit.locator.rowIndex, expected.rowIndex);
      const record = workspace.records.find(item => item.sourceUnitKey === unit.key);
      assert.ok(record && ["sport_route","multipitch_route","boulder_problem"].includes(record.kind));
      assert.deepEqual(record.fields.sourceColumns.map(column =>
        [column.columnIndex,display(column.header),display(column.rawValue)]), expected.columns);
    }
    rows += routeUnits.length;
    assert.equal(native.imageRegions.length, visual.imageRegions);
    regions += native.imageRegions.length;
    const imageSha256 = current.imageSha256ByPage[page.id];
    assert.match(imageSha256, /^[a-f0-9]{64}$/u);
    pageReviews.push({...visual,sourcePageId:page.id,sourceImageSha256:imageSha256,
      rawHtmlSha256:page.rawSha256,
      pageRecordsSha256:pageRecordsSha256(workspace.units,workspace.records,page.id),
      reviewed:false,note:`Page ${page.pageNumber} (${visual.title}): sealed visual sheet ${imageSha256}; ` +
        `${routeUnits.length} ordered printed rows and ${headings.length} headings match the independent original HTML inventory. ` +
        `Recorded source-image observations bind ${native.imageRegions.length} gallery regions by full original asset SHA. ` +
        "Reused diagram numbers remain separate from printed row citations; access and safety notes retain source wording."});
    for (const region of native.imageRegions) {
      const sourceRegion = page.artifact.imageRegions[Number(region.regionKey)];
      assert.equal(region.sourceAssetSha256, sourceRegion.sha256);
      assert.ok(region.assetIds.length > 0, `Unpromoted asset at ${page.pageNumber}:${region.regionKey}`);
      const assessment = workspace.imageAssessments.find(item =>
        item.pageId === page.id && item.regionKey === region.regionKey);
      assert.ok(assessment);
      const hasIssue = workspace.issues.some(issue => imageCodes.has(issue.code) &&
        issue.pageId === page.id && issue.field === region.regionKey);
      const observed = assets.get(region.sourceAssetSha256);
      const challenge = assessment.decision === "no_route_labels" && observed?.decision === "unlinked_labels";
      if (!hasIssue && !challenge) continue;
      assert.ok(observed, `Original asset needs visual review: ${region.sourceAssetSha256}`);
      assert.equal(observed.reviewStatus, "source-viewed-provisional");
      entries.push({pageNumber:page.pageNumber,regionKey:region.regionKey,
        sourceAssetSha256:region.sourceAssetSha256,modelDecision:assessment.decision,
        humanProvisionalDecision:observed.decision,labels:observed.labels,
        observation:observed.observation,pageBindingReviewed:false});
    }
  }
  assert.equal(rows, 862);
  assert.equal(regions, 2049);
  const logBytes = await readFile(`${root}/cabo-visual-review-working-20260927.md`);
  const manifest = {schemaVersion:"rockingest.cabo-page-image-review-plan.v1",documentId,
    sourceArchiveSha256:workspace.sourceSha256,sourceEvidenceSha256:workspace.sourceEvidenceSha256,
    basisRevisionId:workspace.revisionId,basisJobId:jobId,basis:"complete-directed-cycle",
    visualObservationLogSha256:createHash("sha256").update(logBytes).digest("hex"),
    status:"page-binding-pending",entries,pageReviews};
  await writeFile(output,JSON.stringify(manifest,null,2)+"\n");
  console.log(JSON.stringify({jobId,revisionId:workspace.revisionId,sourceIssues:0,
    pages:pageReviews.length,printedRows:rows,imageRegions:regions,reviewEntries:entries.length,
    status:manifest.status}));
} finally { await pool.end(); }
