#!/usr/bin/env node
// Read-only Chromium audit of an isolated Rockingest evidence export.
// The Viewer mirrors the stored agent decisions from a read-only export. Agent
// proposal quality is checked separately, never inferred from rendered cards.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, mkdir, writeFile } from "node:fs/promises";
import { resolve, extname, join } from "node:path";
import { chromium } from "playwright";

const arg = (flag, fallback) => { const at = process.argv.indexOf(flag); return at < 0 ? fallback : process.argv[at + 1]; };
const qualification = resolve(arg("--qualification", "/home/sidecar/rockingest-qualification-20260926"));
const exportPath = resolve(arg("--export", join(qualification, "baseline-export.json")));
const sourceReportPath = arg("--source-report", null);
const dist = resolve(arg("--dist", "apps/web/dist"));
const output = resolve(arg("--output", join(qualification, "browser-audit")));
const origin = "https://rockingest.topomare.de";
const viewerId = "11111111-1111-4111-8111-111111111111";
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon" };
const hash = value => createHash("sha256").update(JSON.stringify(value)).digest("hex");
const iso = value => new Date(value).toISOString();
const object = value => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const text = value => typeof value === "string" ? value.trim() : "";
const normalized = value => String(value ?? "").normalize("NFKC").replace(/\s+/gu, " ").trim();
const effectivePayload = candidate => {
  const proposal = object(candidate.proposal);
  const edited = proposal.editedPayload ?? object(proposal.decision).editedPayload;
  return object(proposal.decision).decision === "edited" && object(edited) === edited ? edited : candidate.rawPayload;
};
const fieldText = (candidate, key) => {
  const field = object(effectivePayload(candidate))[key];
  return text(typeof field === "string" ? field : object(field).value);
};
const description = candidate => fieldText(candidate, "description");
const firstAscent = candidate => fieldText(candidate, "firstAscent");
const citations = candidate => Array.isArray(candidate.sourceCitations) ? candidate.sourceCitations : [];
const dataRows = table => (Array.isArray(table.rows) ? table.rows : []).filter(row =>
  Array.isArray(row.cells) && row.cells.some(cell => cell.header !== true && text(cell.text)));
const routeTypes = new Set(["sport_route", "boulder_problem", "multipitch_route", "pitch"]);
const decisions = new Set(["approved", "edited", "rejected", "needs_more_context"]);
const proposalStatuses = new Set(["proposed", "applied", "refused", "blocked"]);
const proposalDecision = candidate => object(object(candidate.proposal).decision).decision;
const publishable = candidate => ["approved", "edited"].includes(proposalDecision(candidate));

function auditProposals(evidence) {
  const result = { projection: "read_only_agent_decision_preview", uiVisibility: { candidateCitations: true,
    proposalDecision: false, proposalRationale: false }, counts: {}, findings: [], samples: [] };
  for (const kind of ["pdf", "site"]) {
    const candidates = evidence[kind].pages.flatMap(page => page.candidates.map(candidate => ({ page, candidate })));
    const counts = { candidates: candidates.length, routeCandidates: 0, withProposal: 0,
      routeWithProposal: 0, routeSupported: 0, routeWithheld: 0, exportFieldPresent: 0,
      byDecision: {}, byStatus: {} };
    for (const { page, candidate } of candidates) {
      const route = routeTypes.has(candidate.entityType);
      if (route) counts.routeCandidates++;
      if (!Object.hasOwn(candidate, "proposal")) continue;
      counts.exportFieldPresent++;
      const proposal = candidate.proposal;
      const finding = code => result.findings.push({ source: kind, pageNumber: page.pageNumber,
        candidateId: candidate.id, entityType: candidate.entityType, code });
      if (!proposal) { finding(route ? "route_proposal_missing" : "candidate_proposal_missing"); continue; }
      const findingCountBefore = result.findings.length;
      counts.withProposal++;
      if (route) counts.routeWithProposal++;
      const payload = object(proposal.decision);
      const decision = payload.decision;
      counts.byDecision[decision ?? "missing"] = (counts.byDecision[decision ?? "missing"] ?? 0) + 1;
      counts.byStatus[proposal.status ?? "missing"] = (counts.byStatus[proposal.status ?? "missing"] ?? 0) + 1;
      if (!proposal.id || !proposalStatuses.has(proposal.status) ||
          !decisions.has(proposal.requestedDecision) || !decisions.has(proposal.appliedDecision) ||
          !decisions.has(decision) || payload.candidateId !== candidate.id)
        finding(route ? "route_proposal_decision_unsupported" : "candidate_proposal_invalid");
      if (!text(proposal.rationale) || !text(payload.rationale))
        finding(route ? "route_proposal_rationale_missing" : "candidate_proposal_rationale_missing");
      if (decision === "edited" && !proposal.editedPayload && !payload.editedPayload)
        finding(route ? "route_edited_payload_missing" : "candidate_edited_payload_missing");
      const cited = citations(candidate);
      const citedPage = citation => citation.sourcePageId ?? object(citation.sourceLocator).sourcePageId;
      const sourceBound = cited.length && cited.every(citation => text(citation.sourceText)) &&
        cited.some(citation => citedPage(citation) === page.id);
      if (route && !sourceBound)
        finding("route_proposal_citation_unsupported");
      if (decision === "approved" || decision === "edited") {
        if (proposal.checkedCitations !== true || payload.checkedCitations !== true ||
            (!route && !sourceBound))
          finding(route ? "route_proposal_citation_unsupported" : "candidate_proposal_citation_unsupported");
        if (!["proposed", "applied"].includes(proposal.status) || proposal.appliedDecision !== decision)
          finding(route ? "route_proposal_not_effective" : "candidate_proposal_not_effective");
      } else if (route) counts.routeWithheld++;
      const routeName = text(object(object(candidate.rawPayload).name).value);
      const routeGrade = text(object(object(candidate.rawPayload).grade).value);
      const printedUnknown = [routeName, routeGrade].some(value => value === "?" || value === "??");
      if (route && (["blocked", "refused"].includes(proposal.status) ||
          (decision === "needs_more_context" && !(printedUnknown && payload.requiresHuman === true))))
        finding("route_proposal_unresolved");
      if (route && result.findings.length === findingCountBefore && ["approved", "edited"].includes(decision) &&
          ["proposed", "applied"].includes(proposal.status) && proposal.checkedCitations === true &&
          payload.checkedCitations === true && text(proposal.rationale) && citations(candidate).length)
        counts.routeSupported++;
      if (result.samples.filter(sample => sample.source === kind).length < 3) result.samples.push({
        source: kind, pageNumber: page.pageNumber, candidateId: candidate.id, entityType: candidate.entityType,
        requestedDecision: proposal.requestedDecision, appliedDecision: proposal.appliedDecision,
        decision, status: proposal.status, rationale: text(proposal.rationale).slice(0, 300),
        citation: text(citations(candidate)[0]?.sourceText).slice(0, 300) });
    }
    result.counts[kind] = counts;
    if (counts.exportFieldPresent !== candidates.length)
      result.findings.push({ source: kind, code: "proposal_field_missing_from_export",
        count: candidates.length - counts.exportFieldPresent });
  }
  return result;
}

function sourceDetail(source, kind) {
  const run = source.run;
  assert.ok(run?.id && run?.created_at, `${kind}: ingestion run missing`);
  const sourceId = kind === "pdf" ? source.documentId : source.webSourceId;
  const documentId = kind === "pdf" ? source.documentId : source.snapshot?.document_id;
  assert.ok(sourceId && documentId, `${kind}: source or document ID missing`);
  const cycle = { id: run.id, state: "active", runStatus: run.status, createdAt: iso(run.created_at) };
  const pages = source.pages.map(raw => {
    const candidates = Array.isArray(raw.candidates) ? raw.candidates : [];
    const project = candidate => {
      const proposal = object(candidate.proposal);
      const decision = object(proposal.decision);
      const agentReview = proposal.id && text(decision.decision) ? {
        status: proposal.status ?? "proposed", decision: decision.decision,
        rationale: text(decision.rationale), checkedCitations: decision.checkedCitations === true,
        riskClass: decision.riskClass ?? "medium", requiresHuman: decision.requiresHuman === true,
      } : null;
      const edited = proposal.editedPayload ?? decision.editedPayload;
      return { id: candidate.id, entityType: candidate.entityType,
        displayName: candidate.displayName ?? null,
        payload: decision.decision === "edited" && object(edited) === edited ? edited : candidate.rawPayload,
        citations: citations(candidate), proposalStatus: proposal.status ?? "raw_export_candidate",
        agentReview };
    };
    const facts = candidates.filter(publishable).map(candidate => ({ ...project(candidate), requiredParentFactIds: [] }));
    const unresolvedFacts = candidates.filter(candidate => !publishable(candidate)).map(project);
    return { id: raw.id, pageNumber: raw.pageNumber, sourceUrl: raw.sourceUrl ?? null, text: raw.text ?? "",
      imageUrl: kind === "pdf" ? `/api/workspace/v1/source-pages/${raw.id}/image` : null,
      sourceTables: Array.isArray(raw.artifact?.tables) ? raw.artifact.tables : [],
      evidenceSha256: hash([raw.id, raw.artifact, raw.text]), proposedOutputSha256: hash(facts),
      decision: "pending", feedbackPrompt: null, decisionActorId: null, facts, unresolvedFacts };
  });
  const snapshot = kind === "site" ? [{ id: source.snapshot.id, documentId, capturedAt: iso(source.snapshot.captured_at),
    archiveSha256: source.snapshot.manifest_sha256 ?? null, status: source.snapshotStatus, purgeReason: null }] : [];
  return { source: { kind: kind === "pdf" ? "file" : "web", id: sourceId, documentId, currentDocumentId: documentId,
    monitorState: kind === "site" ? "active" : null, snapshotStatus: kind === "site" ? source.snapshotStatus : null,
    latestCheckStatus: null, latestCheckError: null }, cycle, cycles: [cycle], currentCycleId: run.id,
    copyReady: true, workflowBlockers: ["Read-only evidence export; source QA is required before review"],
    issues: [], coverageIssues: [], revision: hash([sourceId, run.id]), pages, timeline: [], snapshots: snapshot,
    snapshotTotal: snapshot.length, batches: [], grouping: null,
    readiness: { ready: false, processing: false, blockers: ["Source QA pending"], publishableCount: 0 },
    purgeReceipt: null, retired: null };
}

async function main() {
  await mkdir(output, { recursive: true });
  const [exportBytes, pdfInventory, siteInventory, sourceReport] = await Promise.all([
    readFile(exportPath),
    readFile(join(qualification, "baia_inventory.json"), "utf8").then(JSON.parse),
    readFile(join(qualification, "site_inventory.json"), "utf8").then(JSON.parse),
    sourceReportPath ? readFile(sourceReportPath, "utf8").then(JSON.parse) : null,
  ]);
  const evidence = JSON.parse(exportBytes.toString("utf8"));
  assert.equal(evidence.schemaVersion, 1);
  assert.equal(evidence.pdf.sourceSha256, pdfInventory.pdfSha256, "Baía PDF identity differs from inventory");
  assert.equal(evidence.site.pages.length, siteInventory.pages.length, "Cabo capture is incomplete");
  assert.equal(evidence.pdf.pages.length, 5, "Baía source does not have all five pages");
  const details = { pdf: sourceDetail(evidence.pdf, "pdf"), site: sourceDetail(evidence.site, "site") };
  const siteInventoryByUrl = new Map(siteInventory.pages.map(item => [new URL(item.url).href, item]));
  const byId = new Map(Object.entries(details).map(([kind, detail]) => [detail.source.id, { kind, detail }]));
  const queue = { items: Object.entries(details).map(([kind, detail]) => ({ sourceId: detail.source.id,
    sourceKind: detail.source.kind, displayName: kind === "pdf" ? evidence.pdf.filename : evidence.site.startUrl,
    sourceUrl: kind === "site" ? evidence.site.startUrl : null, documentId: detail.source.documentId,
    cycleId: detail.cycle.id, cycleState: "active", monitorState: detail.source.monitorState,
    status: "needs_attention", snapshotCount: detail.snapshotTotal, createdAt: detail.cycle.createdAt })),
    total: 2, pollAfterMs: 30000 };
  const imageByPage = new Map(details.pdf.pages.map(page => [page.id, join(qualification, `baia-page-${page.pageNumber}.png`)]));
  const report = { schemaVersion: 1, exportPath, runIds: { pdf: evidence.pdf.run.id, site: evidence.site.run.id },
    sourceQaStatus: sourceReport ? (sourceReport.passed ? "passed" : "failed") : "pending",
    sourceReportPath, proposalReady: false, pages: { pdf: [], site: [] }, issues: [],
    browserErrors: [], apiErrors: [], mutationRequests: [], proposalAudit: auditProposals(evidence) };
  if (report.proposalAudit.findings.length) report.issues.push({ code: "agent_proposal_quality_findings",
    count: report.proposalAudit.findings.length });
  if (sourceReport && sourceReport.appExportSha256 !== createHash("sha256").update(exportBytes).digest("hex"))
    report.issues.push({ code: "source_report_export_mismatch" });
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/usr/bin/chromium-browser",
    headless: true, args: ["--disable-dev-shm-usage", "--disable-gpu"] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, serviceWorkers: "block" });
  const page = await context.newPage();
  page.on("pageerror", error => report.browserErrors.push(String(error)));
  page.on("response", response => { if (response.url().includes("/api/") && response.status() >= 400)
    report.apiErrors.push({ url: response.url(), status: response.status() }); });
  await context.route("**/*", async route => {
    const request = route.request(); const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (request.method() !== "GET") { report.mutationRequests.push(`${request.method()} ${url.pathname}`); return route.abort(); }
    const json = body => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    if (url.pathname === "/api/v1/auth/session") return json({ authenticated: true, user: { id: viewerId, displayName: "Isolated Evidence Viewer" } });
    if (url.pathname.endsWith("/view-authorization")) return json({ schemaVersion: 1, authorized: true,
      applicationKey: "climbing-ingest", permissionKey: "climbing_ingest.view", topomareUserId: viewerId, accountStatus: "ACTIVE" });
    if (url.pathname.endsWith("-authorization")) return route.fulfill({ status: 403, contentType: "application/json", body: "{}" });
    if (url.pathname === "/api/workspace/v1/source-queue") return json(queue);
    const match = /^\/api\/workspace\/v1\/sources\/([^/]+)\/detail$/u.exec(url.pathname);
    if (match && byId.has(match[1])) return json(byId.get(match[1]).detail);
    const image = /^\/api\/workspace\/v1\/source-pages\/([^/]+)\/image$/u.exec(url.pathname);
    if (image && imageByPage.has(image[1])) return route.fulfill({ status: 200, contentType: "image/png", body: await readFile(imageByPage.get(image[1])) });
    if (url.pathname.startsWith("/api/")) throw Error(`Unexpected API GET ${url.pathname}`);
    const file = resolve(dist, url.pathname === "/" ? "index.html" : url.pathname.slice(1));
    assert.ok(file.startsWith(`${dist}/`), "Static asset escaped web build");
    return route.fulfill({ status: 200, contentType: mime[extname(file)] ?? "application/octet-stream", body: await readFile(file) });
  });
  try {
    await page.goto(origin);
    await page.getByRole("heading", { name: "Source queue" }).waitFor();
    for (const kind of ["pdf", "site"]) {
      const detail = details[kind];
      const queueIndex = kind === "pdf" ? 0 : 1;
      await page.getByRole("button", { name: "Open source" }).nth(queueIndex).click();
      await Promise.race([
        page.getByText("Page review", { exact: true }).waitFor(),
        page.getByText("Source detail is unavailable", { exact: true }).waitFor().then(async () => {
          throw Error(`Source detail rejected: ${JSON.stringify(await page.locator(".ant-message-notice").allTextContents())}`);
        }),
      ]);
      const rawPages = evidence[kind].pages;
      for (let index = 0; index < rawPages.length; index++) {
        const raw = rawPages[index];
        await page.locator(".source-page-selector button").nth(index).click();
        await page.getByRole("heading", { name: `Source page ${raw.pageNumber}` }).waitFor();
        const evidencePane = page.locator(".source-page-evidence");
        const sourceTables = Array.isArray(raw.artifact?.tables) ? raw.artifact.tables : [];
        const tableRows = sourceTables.reduce((sum, table) => sum + dataRows(table).length, 0);
        const visibleCandidates = raw.candidates.filter(publishable);
        const row = { pageNumber: raw.pageNumber, sourcePageId: raw.id, candidateCount: raw.candidates.length,
          proposedCount: visibleCandidates.length, withheldCount: raw.candidates.length - visibleCandidates.length,
          citationCount: raw.candidates.reduce((sum, candidate) => sum + citations(candidate).length, 0),
          descriptionCount: raw.candidates.filter(candidate => description(candidate)).length,
          firstAscentCount: raw.candidates.filter(candidate => firstAscent(candidate)).length,
          proposedCitationCount: visibleCandidates.reduce((sum, candidate) => sum + citations(candidate).length, 0),
          proposedDescriptionCount: visibleCandidates.filter(candidate => description(candidate)).length,
          proposedFirstAscentCount: visibleCandidates.filter(candidate => firstAscent(candidate)).length,
          tableRows, textLength: text(raw.text).length, image: kind === "pdf", issues: [] };
        if (kind === "pdf") {
          const img = evidencePane.getByRole("img", { name: `Source page ${raw.pageNumber}` });
          await img.waitFor();
          const loaded = await img.evaluate(element => new Promise(resolve => {
            if (element.complete) return resolve(element.naturalWidth > 0 && element.naturalHeight > 0);
            const timeout = setTimeout(() => resolve(false), 5000);
            element.addEventListener("load", () => { clearTimeout(timeout); resolve(element.naturalWidth > 0 && element.naturalHeight > 0); }, { once: true });
            element.addEventListener("error", () => { clearTimeout(timeout); resolve(false); }, { once: true });
          }));
          if (!loaded) row.issues.push("source_image_blank_or_failed");
        } else if (!text(raw.text) && !tableRows) row.issues.push("source_page_blank");
        if (kind === "site") {
          const inventoryPage = siteInventoryByUrl.get(new URL(raw.sourceUrl).href);
          if (!inventoryPage) row.issues.push("captured_url_missing_from_inventory");
          else {
            const expectedRows = inventoryPage.tables.flatMap(table => table.rows);
            const actualRows = sourceTables.flatMap(dataRows);
            if (expectedRows.length !== actualRows.length || expectedRows.some((expected, rowIndex) =>
              Object.values(expected.fields).some((value, columnIndex) =>
                normalized(value) !== normalized(actualRows[rowIndex]?.cells?.[columnIndex]?.text))))
              row.issues.push("captured_table_rows_differ_from_source_inventory");
          }
        }
        if (sourceTables.length) {
          const renderedRows = await evidencePane.locator(".ant-table-tbody tr").evaluateAll(elements =>
            elements.map(element => [...element.querySelectorAll("td")].map(cell => cell.innerText)));
          const expectedRows = sourceTables.flatMap(dataRows);
          if (renderedRows.length < expectedRows.length) row.issues.push(`table_rows_missing:${renderedRows.length}/${expectedRows.length}`);
          else if (expectedRows.some(expected => !renderedRows.some(rendered =>
            expected.cells.every(cell => normalized(cell.text) === normalized(rendered[cell.columnIndex])))))
            row.issues.push("source_table_row_not_visible");
        }
        const renderedFacts = await page.locator(".source-fact").evaluateAll(elements => elements.map(element => ({
          text: element.innerText,
          citations: [...element.querySelectorAll(".source-citation")].map(citation => citation.innerText) })));
        if (renderedFacts.length !== visibleCandidates.length)
          row.issues.push(`proposal_cards_missing:${renderedFacts.length}/${visibleCandidates.length}`);
        else if (visibleCandidates.some((candidate, candidateIndex) =>
          citations(candidate).some((citation, citationIndex) => {
            const expected = text(citation.sourceText) || text(citation.sourceUrl);
            return !expected || !renderedFacts[candidateIndex].citations[citationIndex]?.includes(expected);
          }))) row.issues.push("candidate_citation_not_visible");
        const cited = raw.candidates.find(candidate => citations(candidate).some(citation => text(citation.sourceText)));
        if (!cited && raw.candidates.length) row.issues.push("candidate_citation_absent");
        const described = raw.candidates.find(candidate => description(candidate));
        if (renderedFacts.length === visibleCandidates.length && visibleCandidates.some((candidate, candidateIndex) =>
          description(candidate) && !renderedFacts[candidateIndex].text.includes(description(candidate))))
          row.issues.push("candidate_description_not_visible");
        if (renderedFacts.length === visibleCandidates.length && visibleCandidates.some((candidate, candidateIndex) =>
          firstAscent(candidate) && !renderedFacts[candidateIndex].text.includes(firstAscent(candidate))))
          row.issues.push("candidate_first_ascent_not_visible");
        if (renderedFacts.length === visibleCandidates.length && visibleCandidates.some((candidate, candidateIndex) => {
          const decision = object(object(candidate.proposal).decision);
          return text(decision.decision) && (!renderedFacts[candidateIndex].text.includes("Agent:") ||
            !renderedFacts[candidateIndex].text.includes(text(decision.rationale)));
        })) row.issues.push("agent_decision_or_rationale_not_visible");
        const factsPaneText = await page.locator(".source-page-facts").innerText();
        if (raw.candidates.some(candidate => !publishable(candidate) &&
          text(object(object(candidate.proposal).decision).rationale) &&
          !factsPaneText.includes(text(object(object(candidate.proposal).decision).rationale))))
          row.issues.push("withheld_agent_rationale_not_visible");
        if (kind === "pdf" && pdfInventory.routes.some(route => route.pageNumber === raw.pageNumber)) {
          if (!described) row.issues.push("route_description_candidate_absent");
          if (!cited) row.issues.push("route_citation_candidate_absent");
          if (!visibleCandidates.some(candidate => routeTypes.has(candidate.entityType)))
            row.issues.push("route_proposal_absent");
        }
        if (kind === "site" && tableRows && !visibleCandidates.some(candidate => routeTypes.has(candidate.entityType)))
          row.issues.push("route_proposal_absent");
        if ([0, Math.floor(rawPages.length / 2), rawPages.length - 1].includes(index))
          await page.screenshot({ path: join(output, `${kind}-page-${raw.pageNumber}.png`), fullPage: true });
        report.pages[kind].push(row);
        report.issues.push(...row.issues.map(code => ({ source: kind, pageNumber: raw.pageNumber, code })));
      }
      await page.getByRole("main").getByRole("button", { name: "Source queue", exact: true }).click();
      await page.getByRole("heading", { name: "Source queue" }).waitFor();
    }
    if (!report.pages.pdf.some(row => row.proposedDescriptionCount && row.proposedCitationCount))
      report.issues.push({ source: "pdf", code: "no_described_cited_proposal" });
    if (!report.pages.site.some(row => row.proposedDescriptionCount && row.proposedCitationCount))
      report.issues.push({ source: "site", code: "no_described_cited_proposal" });
    if (!report.pages.site.some(row => row.tableRows)) report.issues.push({ source: "site", code: "no_source_table_rows" });
    report.proposalAudit.uiVisibility.candidateCitations =
      ["pdf", "site"].some(kind => report.pages[kind].some(row => row.proposedCitationCount > 0)) &&
      !report.issues.some(issue => issue.code === "candidate_citation_not_visible");
    const proposalCardsVisible = !report.issues.some(issue =>
      ["agent_decision_or_rationale_not_visible", "withheld_agent_rationale_not_visible"].includes(issue.code));
    const hasProposal = ["pdf", "site"].some(kind => report.proposalAudit.counts[kind].withProposal > 0);
    report.proposalAudit.uiVisibility.proposalDecision = hasProposal && proposalCardsVisible;
    report.proposalAudit.uiVisibility.proposalRationale = hasProposal && proposalCardsVisible;
    if (report.browserErrors.length) report.issues.push({ code: "browser_errors" });
    if (report.mutationRequests.length) report.issues.push({ code: "mutation_requests" });
  } catch (error) {
    report.issues.push({ code: "browser_audit_exception", message: String(error) });
    await page.screenshot({ path: join(output, "failure.png"), fullPage: true }).catch(() => {});
  } finally {
    await browser.close();
  }
  report.browserPass = report.issues.length === 0;
  report.proposalReady = report.browserPass && report.sourceQaStatus === "passed";
  await writeFile(join(output, "report.json"), JSON.stringify(report, null, 2) + "\n");
  process.stdout.write(JSON.stringify({ browserPass: report.browserPass, proposalReady: report.proposalReady,
    pages: { pdf: report.pages.pdf.length, site: report.pages.site.length }, issues: report.issues.length,
    report: join(output, "report.json") }) + "\n");
  if (!report.browserPass || (sourceReportPath && !report.proposalReady)) process.exitCode = 1;
}

await main();
