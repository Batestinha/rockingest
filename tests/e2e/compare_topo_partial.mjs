/** Read-only, early verifier for completed pages of a sealed QA topo job. */
import pg from "pg";
import { currentTopoSource } from "./apps/api/dist/topoRecordStore.js";
import { enumerateTopoUnits, extractTopoRecords } from "./apps/api/dist/topoRecords.js";
import { compareTopoPasses, planTopoDiscrepancyRetry } from "./apps/api/dist/topoSourceVerifier.js";

const jobId = process.env.QA_TOPO_JOB_ID;
if (!/^[0-9a-f]{8}-[0-9a-f-]{27}$/u.test(jobId ?? "")) {
  throw new Error("Set QA_TOPO_JOB_ID to the exact QA job UUID");
}
const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
const client = await pool.connect();
try {
  const job = (await client.query("SELECT * FROM topo_record_jobs WHERE id=$1", [jobId])).rows[0];
  if (!job) throw new Error("Unknown QA topo job");
  const current = await currentTopoSource(client, String(job.source_document_id),
    { verifySourceArchive: false,includeRawHtmlForTextComparison:true });
  const passes = (await client.query("SELECT * FROM topo_model_passes WHERE job_id=$1", [jobId])).rows;
  const pages = current.pages.filter(page => ["extraction", "source_census"].every(kind =>
    passes.some(pass => pass.source_page_id === page.id && pass.pass_kind === kind)));
  const complete = new Set(pages.map(page => page.id));
  const units = enumerateTopoUnits(pages);
  const comparison = compareTopoPasses({ units, records: extractTopoRecords(units, pages), pages,
    passes: passes.filter(pass => complete.has(pass.source_page_id)),
    sourceEvidenceSha256: current.sourceEvidenceSha256,
    inventorySha256: job.inventory_sha256, sourceSha256: current.source.sha256,
    runSha256: current.runEvidenceSha256, imageSha256ByPage: current.imageSha256ByPage });
  const issueCounts = Object.fromEntries([...new Set(comparison.issues.map(issue => issue.code))]
    .sort().map(code => [code, comparison.issues.filter(issue => issue.code === code).length]));
  const retryPlan = planTopoDiscrepancyRetry(comparison.issues, units);
  const issuePages = [...new Set(comparison.issues.map(issue => pages.find(page =>
    page.id === issue.pageId)?.pageNumber))].filter(Boolean).sort((a, b) => a - b);
  const imageIssueRegions = new Set(comparison.issues.filter(issue =>
    ["image_unresolved", "uncited_image_label", "image_assessment_contradiction", "image_region_unassessed",
      "image_pass_disagreement", "model_image_region_mismatch"]
      .includes(issue.code)).map(issue => `${issue.pageId}:${issue.field ?? ""}`));
  if (process.env.QA_TOPO_IMAGE_METADATA === "1" ||
      process.env.QA_TOPO_IMAGE_ALL_METADATA === "1") {
    const all = process.env.QA_TOPO_IMAGE_ALL_METADATA === "1";
    const start = Number(process.env.QA_TOPO_IMAGE_PAGE_START ?? 1);
    const end = Number(process.env.QA_TOPO_IMAGE_PAGE_END ?? 121);
    for (const page of pages.filter(item => item.pageNumber >= start && item.pageNumber <= end)) {
      const regions = page.artifact?.imageRegions ?? [];
      for (const [index, region] of regions.entries()) {
        const hasIssue = imageIssueRegions.has(`${page.id}:${index}`);
        if (!all && !hasIssue) continue;
        const assessment = comparison.assessments.find(item =>
          item.pageId === page.id && item.regionKey === String(index));
        console.log(JSON.stringify({pageNumber:page.pageNumber,regionKey:index,
          sha256:region.sha256,hasIssue,decision:assessment?.decision,labels:assessment?.labels ?? []}));
      }
    }
    process.exit(0);
  }
  const issueDetails=process.env.QA_TOPO_DETAILS==="1"?comparison.issues.filter(issue=>
    !["image_unresolved","uncited_image_label","image_pass_disagreement"].includes(issue.code)).map(issue=>({
      pageNumber:pages.find(page=>page.id===issue.pageId)?.pageNumber,code:issue.code,
      sourceUnitKey:issue.sourceUnitKey,field:issue.field,message:issue.message})) : undefined;
  console.log(JSON.stringify({ jobId, completedPages: pages.length, routeRows: units.filter(unit =>
    unit.kind === "route_row").length, issueCounts, issuePages,
  retryAssignments: retryPlan.length,
  retryPages: [...new Set(retryPlan.map(item => pages.find(page => page.id === item.pageId)?.pageNumber))]
    .filter(Boolean).sort((a, b) => a - b),
  unresolvedImages: comparison.assessments.filter(item => item.decision === "unresolved").length,
  imageIssueRegions: imageIssueRegions.size,
  ...(issueDetails?{issueDetails}: {}) }));
} finally {
  client.release();
  await pool.end();
}
