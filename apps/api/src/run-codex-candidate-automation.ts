import {WorkflowClaim,peekWorkflow,withWorkflowClaim,workflowOutput,outsideWorkflow} from './workflow.js';
import {executeTopoWorkflow} from './topoWorkflow.js';
import {repairFactFeedback} from './factFeedbackRepair.js';
import { chmod, mkdir, mkdtemp, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { z } from "zod";
import { CandidateEntityTypeSchema } from "@topomare/rockingest-core";
import { recordCampaignEvent } from "./campaignEvents.js";
import { pool, closeDb } from "./db.js";
import { lockDocument } from "./documentReview.js";
import { applyCodexAcceptanceCriteriaImport, exportCodexAcceptanceCriteriaContexts } from "./codexAcceptanceCriteria.js";
import {
  CodexCandidateDecisionImportSchema,
  exportCodexCandidateReviewContexts,
  stageCodexCandidateDecisionImport
} from "./codexCandidateDecisions.js";
import {
  assertExactCandidateDecisionCoverage,
  enqueueEligibleCandidateReviewJobs
} from "./codexCandidateReviewQueue.js";
import { automationPauseReason } from "./automationSafety.js";
import {
  MAX_CODEX_OUTPUT_BYTES,
  CANONICAL_CODEX_AUTH_FILE,
  codexReviewExecCommand,
  codexChildProcessOptions,
  copyStorageFileIntoWorkspace,
  createCodexHandoffFile,
  prepareCodexWorkspace,
  readCodexHandoffFile,
  reclaimCodexTree,
  runWithCodexChildBoundary,
  stageCodexHome,
  synchronizeRefreshedCodexAuth,
  validateCodexAuthFile
} from "./codexChildProcess.js";
import {
  type CodexJob,
  claimCodexJob,
  codexRepairTask,
  codexErrorCode,
  deferCodexJobForAuth,
  failCodexJob,
  nextCandidateAutomationJob,
  checkpointCandidateReviewJob,
  rateLimitCodexJob,
  recordCodexHostPressurePause,
  recordCodexReadiness,
  requeueInterruptedCodexJobs,
  succeedCodexJob
} from "./codexJobQueue.js";
import { acquireHeavyJobLease } from "./heavyJobLease.js";
import { loadRuntimeSettings } from "./runtimeSettings.js";
import {candidateCallBudget,candidateWorkerOutcome,remainingCandidateBudget,runCandidateQuantum} from './candidateReviewQuantum.js';

interface ActiveCandidateDocument {
  campaignId: string | null;
  iterationId: string | null;
  sourceDocumentId: string;
  ingestionRunId: string;
  originalFilename: string;
}

interface ActiveCriteriaCampaign {
  campaignId: string;
  iterationId: string;
  campaignName: string;
}

interface CodexCandidateAutomationConfig {
  runOnce: boolean;
  pollIntervalSeconds: number;
  limit: number;
  timeoutSeconds: number;
  deadline?:number;
  lastAttempt?: Record<string,unknown>;
}

function envBool(name: string, fallback = false): boolean {
  const value = process.env[name];
  return value === undefined ? fallback : ["1", "true", "yes", "on"].includes(value.toLowerCase());
}

function envInt(name: string, fallback: number, minimum: number): number {
  const parsed = Number.parseInt(process.env[name] ?? "", 10);
  return Number.isFinite(parsed) && parsed >= minimum ? parsed : fallback;
}

function loadConfig(): CodexCandidateAutomationConfig {
  return {
    runOnce: envBool("CODEX_CANDIDATE_AUTOMATION_RUN_ONCE"),
    pollIntervalSeconds: envInt("CODEX_CANDIDATE_AUTOMATION_POLL_INTERVAL_SECONDS", 20, 1),
    limit: Math.min(envInt("CODEX_CANDIDATE_AUTOMATION_LIMIT", 8, 1), 100),
    timeoutSeconds: envInt("CODEX_CANDIDATE_AUTOMATION_TIMEOUT_SECONDS", 900, 60)
  };
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function clearSupplementaryGroups(): void {
  if (typeof process.setgroups !== "function") {
    throw new Error("Codex candidate automation requires POSIX supplementary-group isolation.");
  }
  process.setgroups([]);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function extractJsonObjectText(text: string): string {
  let stripped = text.trim();
  if (stripped.startsWith("```")) {
    stripped = stripped.replace(/^```[A-Za-z0-9_-]*\s*/, "").replace(/\s*```$/, "").trim();
  }
  const start = stripped.indexOf("{");
  const end = stripped.lastIndexOf("}");
  if (start < 0 || end < start) {
    throw new Error("Codex response did not contain a JSON object.");
  }
  return stripped.slice(start, end + 1);
}

function tailText(text: string, maxChars: number): string {
  return text.length <= maxChars ? text : `[truncated]\n${text.slice(-maxChars)}`;
}

async function candidateDocumentForJob(job: CodexJob): Promise<ActiveCandidateDocument | null> {
  const result = await pool.query<ActiveCandidateDocument>(
    `
      SELECT
        c.id::text AS "campaignId",
        i.id::text AS "iterationId",
        d.id::text AS "sourceDocumentId",
        r.id::text AS "ingestionRunId",
        d.original_filename AS "originalFilename"
      FROM ingestion_runs r
      JOIN source_documents d ON d.id = r.source_document_id
      LEFT JOIN LATERAL (
        SELECT campaign.id, campaign.current_iteration_id
        FROM training_campaign_metrics metric
        JOIN training_campaigns campaign ON campaign.id = metric.campaign_id
        WHERE metric.ingestion_run_id = r.id
        ORDER BY metric.created_at DESC
        LIMIT 1
      ) c ON true
      LEFT JOIN training_campaign_iterations i ON i.id = c.current_iteration_id
      WHERE r.id = CASE
        WHEN $1 = 'ingestion_run' THEN $2::uuid
        WHEN $1 = 'source_page_decision' THEN (SELECT cycle_id FROM source_page_decisions WHERE id=$2::uuid)
        ELSE (SELECT ingestion_run_id FROM candidate_entities WHERE id = $2::uuid)
      END
      LIMIT 1
    `,
    [job.resourceType, job.resourceId]
  );
  return result.rows[0] ?? null;
}

async function activeCriteriaCampaign(campaignId?: string): Promise<ActiveCriteriaCampaign | null> {
  const result = await pool.query<ActiveCriteriaCampaign>(
    `
      SELECT
        c.id::text AS "campaignId",
        i.id::text AS "iterationId",
        c.name AS "campaignName"
      FROM training_campaigns c
      JOIN training_campaign_iterations i ON i.id = c.current_iteration_id
      JOIN training_campaign_metrics m ON m.campaign_id = c.id AND m.iteration_id = i.id
      WHERE c.status = 'running'
        AND ($1::uuid IS NULL OR c.id = $1::uuid)
        AND c.auto_run_enabled = true
        AND i.status IN ('awaiting_codex', 'failed', 'awaiting_parser_patch')
        AND jsonb_array_length(COALESCE(m.metrics_json->'blockers', '[]'::jsonb)) > 0
        AND m.pages_total > 0
        AND m.pages_reviewed >= m.pages_total
        AND COALESCE((m.metrics_json->>'reviewFailures')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'highFindings')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'mediumCriticalFindings')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'unresolvedRuntimeFindingCount')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'runtimeMustReviewCandidateCount')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'qualityFailureCount')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'routeTablePagesWithoutRoutes')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'unreviewedParserClaimCount')::int, 0) = 0
        AND COALESCE((m.metrics_json->>'untrustedParserClaimCount')::int, 0) = 0
        AND NOT EXISTS (
          SELECT 1
          FROM candidate_entities candidate
          WHERE candidate.ingestion_run_id = m.ingestion_run_id
            AND (
              candidate.review_state = 'pending'
              OR (
                candidate.review_state = 'needs_more_context'
                AND candidate.entity_type = 'access_note'
              )
            )
        )
      ORDER BY c.next_action_at ASC, i.iteration_number ASC, m.updated_at ASC
      LIMIT 1
    `,
    [campaignId ?? null]
  );
  return result.rows[0] ?? null;
}

async function enqueueEligibleCriteriaJob(): Promise<void> {
  const campaign = await activeCriteriaCampaign();
  if (!campaign) return;
  await pool.query(
    `
      INSERT INTO codex_jobs (workload, resource_type, resource_id, input_json)
      VALUES ('candidate_review', 'training_campaign', $1, $2)
      ON CONFLICT (workload, resource_type, resource_id)
        WHERE state IN ('queued', 'running', 'rate_limited')
      DO NOTHING
    `,
    [campaign.campaignId, { reviewKind: "acceptance_criteria", iterationId: campaign.iterationId }]
  );
}

function buildPrompt(context: unknown): string {
  return [
    "You are Codex running as the local autonomous candidate verifier for a climbing guide ingestion campaign.",
    "The parser is untrusted. Parser confidence values are non-authoritative and must not be used as truth.",
    "Verify every candidate against source text, citations, rendered table evidence, staged page image paths, and page artifact data in the JSON.",
    "When sourcePage.codexImagePath is present and sourcePage.imageReadableByCodex is true, inspect that staged page image before deciding whether visual source evidence supports or contradicts OCR text/citations.",
    "When OCR text/citation text conflicts with the rendered page image, prefer the rendered page image for visual fidelity and mention that evidence in the rationale.",
    "Return only valid JSON matching schemaVersion codex-candidate-decisions-v1.",
    "Use approved only when the candidate payload already exactly matches the source.",
    "For each route, compare the complete printed PDF row or captured HTML table row with the candidate. Check name, grade, route type, number, description, first ascent, protection, EXPO or other safety text, and every source table column, including blank cells. A cited full row alone does not mean its facts survived in the candidate payload.",
    "Read route kind from the source table's Style/Type cells. Single roped routes are sport_route, Multipitch routes are multipitch_route, and Boulder rows are boulder_problem. If candidate.entityType is wrong, use needs_more_context with the exact source row and parser defect in the rationale; editing rawPayload cannot change the candidate's entityType. Never approve a route with the wrong kind.",
    "For an HTML route table, require rawPayload.tableContext.sourceColumns to preserve the complete ordered array of {columnIndex, header, rawValue} for the cited row. If a printed field or column is missing or altered, use edited with a source-grounded typed payload, or needs_more_context when evidence is insufficient. Do not approve an incomplete payload.",
    "When an HTML route row prints an Opened by value other than '?' or '-', require rawPayload.firstAscent to preserve that exact value. tableContext.sourceColumns is supporting evidence, not the typed first-ascent field. If it is absent, use edited with a source-cited firstAscent field or needs_more_context; do not approve the incomplete candidate.",
    "Check place hierarchy against explicit source headings and lists. A sector can belong directly to an area, represented by rawPayload.areaName, or to a crag, represented by rawPayload.cragName; never invent an intermediate crag. Route rawPayload.sectorName should preserve the printed sector when unambiguous. When the source does not establish a parent, use needs_more_context instead of guessing from a URL slug.",
    "For PDF routes, inspect the staged page image when available and compare the printed description, first ascent, and EXPO marker with the corresponding rawPayload fields. Preserve the source's literal ? and Proj. markers and distinguish repeated numbered rows.",
    "Use edited when you can provide the corrected final candidate payload from source evidence.",
    "For editedPayload, copy that candidate.rawPayload as the typed base, preserving entityType, each field object, raw values, and existing source citations. Change only source-verified field values. Fields such as name, grade, sourceLabel, and sitStart must remain objects with value; never flatten them to strings or booleans. Never invent a citation; if a correction lacks source evidence, use needs_more_context.",
    "For sport_route/boulder/multipitch route rows, approve when sourceLabel, name, grade, and normalizedPayload.protectionCount/rawProtectionText preserve the source protection column; do not edit solely to replace an expanded human-readable protection string such as '7 protection points'.",
    "Use rejected for false positives.",
    "Access notes can be approved when the payload exactly preserves source access text/status and citations are checked.",
    "Use needs_more_context for ambiguous, hazard/topo, unreadable, or insufficiently cited candidates.",
    "Set checkedCitations true only when you actually verified citation/source evidence.",
    "Set riskClass low only for straightforward non-safety climbing entities.",
    "",
    "Context JSON:",
    JSON.stringify(context, null, 2)
  ].join("\n");
}

function buildCriteriaPrompt(context: unknown): string {
  return [
    "You are Codex running as the local autonomous acceptance-criteria reviewer for a climbing guide ingestion campaign.",
    "The goal is to stop the campaign only when the current document is source-trusted, not merely to pass sooner.",
    "Review current metrics, blockers, and safety policy in the context JSON.",
    "Return only valid JSON matching schemaVersion codex-acceptance-criteria-proposals-v1.",
    "Propose changes only when remaining blockers are policy thresholds for source-trusted pass_with_manual_review pages, source-authored placeholders, or non-parser-suspect warnings.",
    "Return an empty proposals array when no safe criteria change is appropriate.",
    "Do not propose changes that allow failed runtime reviews, unresolved runtime findings, must-review candidate references, high findings, medium critical findings, quality failures, duplicate inflation, missing route candidates on route-table pages, or unreviewed pages.",
    "",
    "Context JSON:",
    JSON.stringify(context, null, 2)
  ].join("\n");
}

async function recordCandidateAutomationEvent(
  document: ActiveCandidateDocument,
  input: {
    eventType: string;
    status: string;
    message: string;
    payload?: Record<string, unknown>;
  }
): Promise<void> {
  if (!document.campaignId || !document.iterationId) return;
  await recordCampaignEvent(pool, {
    campaignId: document.campaignId,
    iterationId: document.iterationId,
    sourceDocumentId: document.sourceDocumentId,
    ingestionRunId: document.ingestionRunId,
    eventType: input.eventType,
    phase: "codex_review",
    status: input.status,
    message: input.message,
    payload: input.payload ?? {}
  });
}

async function stageCandidateReviewImages<T extends { candidates?: unknown }>(
  context: T,
  workspace: string
): Promise<T> {
  if (!Array.isArray(context.candidates)) {
    return context;
  }
  const imageDir = path.join(workspace, "rendered-page-images");
  const stagedBySource = new Map<string, string>();
  const stagedCandidates = await Promise.all(context.candidates.map(async (candidate, index) => {
    if (!isRecord(candidate) || !isRecord(candidate.sourcePage)) {
      return candidate;
    }
    const sourcePage = { ...candidate.sourcePage };
    const imageStoragePath = typeof sourcePage.imageStoragePath === "string"
      ? sourcePage.imageStoragePath.trim()
      : "";
    if (!imageStoragePath) {
      return { ...candidate, sourcePage };
    }

    const existingTarget = stagedBySource.get(imageStoragePath);
    if (existingTarget) {
      sourcePage.codexImagePath = existingTarget;
      sourcePage.imageReadableByCodex = true;
      sourcePage.imageAccessInstructions = "Inspect codexImagePath directly; it is a staged copy of imageStoragePath inside the Codex working directory.";
      return { ...candidate, sourcePage };
    }

    try {
      const storageRoot = process.env.STORAGE_DIR?.trim();
      if (!storageRoot) {
        throw new Error("STORAGE_DIR is required to stage Codex evidence.");
      }
      await mkdir(imageDir, { recursive: true });
      const pageNumber = typeof sourcePage.pageNumber === "number" && Number.isFinite(sourcePage.pageNumber)
        ? sourcePage.pageNumber
        : index + 1;
      const suffix = path.extname(imageStoragePath) || ".png";
      const target = path.join(imageDir, `page-${String(pageNumber).padStart(4, "0")}${suffix}`);
      await copyStorageFileIntoWorkspace(storageRoot, imageStoragePath, target);
      stagedBySource.set(imageStoragePath, target);
      sourcePage.codexImagePath = target;
      sourcePage.imageReadableByCodex = true;
      sourcePage.imageAccessInstructions = "Inspect codexImagePath directly; it is a staged copy of imageStoragePath inside the Codex working directory.";
    } catch (error) {
      sourcePage.imageReadableByCodex = false;
      sourcePage.imageAccessError = error instanceof Error ? error.message : String(error);
    }
    return { ...candidate, sourcePage };
  }));
  return { ...context, candidates: stagedCandidates };
}

async function runCodexExec(
  config: CodexCandidateAutomationConfig,
  promptInput: string | ((workspace: string) => Promise<string>),
  attempt: {jobId:string;task:string}
): Promise<string> {
  const workspace = await mkdtemp(path.join(tmpdir(), "agent-candidates-"));
  try {
    delete config.lastAttempt;
    const prompt = typeof promptInput === "string" ? promptInput : await promptInput(workspace);
    await prepareCodexWorkspace(workspace, codexChildProcessOptions(), { writable: false });
    const { readdir } = await import("node:fs/promises");
    const images = (await readdir(workspace)).filter(name => /\.(png|jpe?g|webp)$/iu.test(name))
      .map(name => path.join(workspace, name));
    const timeoutSeconds=config.deadline===undefined?config.timeoutSeconds:remainingCandidateBudget(config.deadline);
    const response = await new Promise<string>((resolve, reject) => {
      const child = spawn("/app/.venv/bin/python", ["-m", "climbing_ingest_worker.agent_runtime"], {
        stdio: ["pipe", "pipe", "pipe"], detached: true,
        env: { ...process.env, PYTHONPATH: "/app/workers/ingestion/src" }
      });
      let output = "";
      let errorCode = "";
      const kill = () => { if(child.pid)try { process.kill(-child.pid, "SIGKILL"); } catch { /* Already reaped. */ } };
      const timeout = setTimeout(() => { kill(); reject(new Error("agent_timeout")); }, (timeoutSeconds+30)*1000);
      child.stdout.on("data", (chunk: Buffer) => {
        output += chunk.toString();
        if(Buffer.byteLength(output)>MAX_CODEX_OUTPUT_BYTES) { kill(); reject(new Error("agent_output_too_large")); }
      });
      child.stderr.on("data", (chunk: Buffer) => { errorCode = (errorCode+chunk.toString()).slice(-200); });
      child.once("error", error => {clearTimeout(timeout);reject(error);});
      child.once("close", code => {clearTimeout(timeout); if(code===0)resolve(output); else reject(new Error(
        /^agent_[a-z_]+$|^subscription_rate_limited$/u.test(errorCode)?errorCode:"agent_execution_failed"));});
      child.stdin.on("error", error=>{if((error as NodeJS.ErrnoException).code!=="EPIPE")reject(error);});
      child.stdin.end(JSON.stringify({task:attempt.task,jobId:attempt.jobId,cwd:workspace,prompt,
        images,timeoutSeconds}));
    });
    const result = z.object({text:z.string(),metadata:z.object({provider:z.string(),accessType:z.string(),
      model:z.string(),connectionId:z.string().uuid(),callId:z.string().uuid(),settingsRevision:z.number()})}).passthrough().parse(JSON.parse(response));
    config.lastAttempt=result.metadata;
    return result.text;
  } finally { await rm(workspace, {recursive:true,force:true}); }
}

async function runCriteriaOnce(
  config: CodexCandidateAutomationConfig,
  selectedCampaign: ActiveCriteriaCampaign | undefined,
  jobId:string
): Promise<Record<string, unknown>> {
  const campaign = selectedCampaign ?? await activeCriteriaCampaign();
  if (!campaign) {
    return { action: "idle" };
  }
  const context = await exportCodexAcceptanceCriteriaContexts(pool, {
    campaignId: campaign.campaignId,
    limit: 1
  });
  await recordCampaignEvent(pool, {
    campaignId: campaign.campaignId,
    iterationId: campaign.iterationId,
    eventType: "codex_acceptance_criteria_context_exported",
    phase: "codex_review",
    status: "completed",
    message: "Exported acceptance-criteria context for Codex review.",
    payload: { campaignId: campaign.campaignId }
  });

  const response = await runCodexExec(config, buildCriteriaPrompt(context),{jobId,task:"acceptance_criteria"});
  const payload = JSON.parse(extractJsonObjectText(response)) as unknown;
  return {action:"criteria_computed",campaign,payload};
}

async function publishCriteria(campaign:NonNullable<Awaited<ReturnType<typeof activeCriteriaCampaign>>>,payload:unknown){
  const result = await applyCodexAcceptanceCriteriaImport(pool, payload);
  await recordCampaignEvent(pool, {
    campaignId: campaign.campaignId,
    iterationId: campaign.iterationId,
    eventType: "codex_acceptance_criteria_imported",
    phase: "codex_review",
    status: "completed",
    message: "Codex acceptance-criteria proposals imported.",
    payload: result as unknown as Record<string, unknown>
  });

  return {
    action: "reviewed_acceptance_criteria",
    campaign,
    result
  };
}

async function runBoundedTopoMatching(ingestionRunId: string, afterArtifactId: unknown, claim:WorkflowClaim): Promise<{
  artifactIds: string[]; more: boolean; afterArtifactId: string | null;
}> {
  const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/iu;
  if (!uuid.test(ingestionRunId) || (afterArtifactId !== undefined && (typeof afterArtifactId !== "string" || !uuid.test(afterArtifactId)))) {
    throw new Error("Topo matching requires exact source and cursor UUIDs.");
  }
  // Trusted application code runs under the existing controller's heavy lease.
  // There is no model service, alternate authentication, shell or source path.
  const args = ["-m", "climbing_ingest_worker.topo_matching", "--ingestion-run-id", ingestionRunId,
    ...(typeof afterArtifactId === "string" ? ["--after-artifact-id", afterArtifactId] : [])];
  const output = await new Promise<string>((resolve, reject) => {
    const child = spawn("/app/.venv/bin/python", args, {
      stdio: ["pipe", "pipe", "pipe"], timeout: 120_000, killSignal: "SIGKILL",
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", OMP_NUM_THREADS: "1", OPENBLAS_NUM_THREADS: "1" }
    });
    child.stdin.end(JSON.stringify({taskId:claim.task.id,token:claim.token}));
    let stdout = "", stderr = "", outputBytes = 0;
    const read = (bytes: Buffer, error: boolean) => {
      outputBytes += bytes.length;
      if (outputBytes > 128 * 1024) { child.kill("SIGKILL"); reject(new Error("Topo matching output limit exceeded.")); return; }
      if (error) stderr += bytes.toString(); else stdout += bytes.toString();
    };
    child.stdout.on("data", bytes => read(bytes as Buffer, false));
    child.stderr.on("data", bytes => read(bytes as Buffer, true));
    child.on("error", reject);
    child.on("close", code => code === 0 ? resolve(stdout) : reject(new Error("Bounded topo matching failed: " + stderr.slice(-2000))));
  });
  const result: unknown = JSON.parse(output);
  if (!isRecord(result) || !Array.isArray(result.artifactIds) || result.artifactIds.length > 25
    || !result.artifactIds.every(id => typeof id === "string" && uuid.test(id))
    || typeof result.more !== "boolean"
    || (result.more ? typeof result.afterArtifactId !== "string" || !uuid.test(result.afterArtifactId) : result.afterArtifactId !== null)) {
    throw new Error("Invalid bounded topo matching result.");
  }
  return { artifactIds: result.artifactIds as string[], more: result.more, afterArtifactId: result.afterArtifactId as string | null };
}

async function runOnce(config: CodexCandidateAutomationConfig): Promise<Record<string, unknown>> {
  const next=await peekWorkflow(pool,'rockingest-candidate-review');
  if(next?.kind==='source.topo_plan'||next?.kind==='topo.finalize'){
    const lease=await acquireHeavyJobLease({database:pool,workload:'candidate_review',runId:next.id});
    if(!lease)return {action:'lease_busy'};
    let claim:WorkflowClaim|null=null;
    try{
      claim=await WorkflowClaim.acquire(pool,'rockingest-candidate-review','background',next.kind,next.id);
      if(!claim){await lease.release('completed');return {action:'idle'};}
      await executeTopoWorkflow(pool,claim);
      await lease.release('completed');
      return {action:'topo_workflow_completed',jobId:next.id};
    }catch(error){
      const code=error instanceof Error&&'code' in error&&typeof error.code==='string'?error.code:'topo_workflow_failed';
      if(claim)await workflowOutput(pool,claim,client=>claim!.defer(client,code,'defective','defective',60));
      await lease.release('failed',code);
      return {action:'failed',jobId:next.id,errorCode:code};
    }finally{await claim?.release();}
  }
  const pending=await nextCandidateAutomationJob(pool);
  if(!pending)return {action:'idle'};
  const {workload,id:pendingId}=pending;

  const settings = await loadRuntimeSettings(pool);
  const pauseReason = automationPauseReason(settings);
  if (pauseReason) {
    await recordCodexHostPressurePause(pool, workload);
    return { action: "paused", errorCode: "host_pressure" };
  }

  const heavyLease = await acquireHeavyJobLease({
    database: pool,
    workload,
    runId: pendingId
  });
  if (!heavyLease) {
    await recordCodexHostPressurePause(pool, workload);
    return { action: "lease_busy" };
  }
  let queueJob:CodexJob|null;
  try{queueJob=await claimCodexJob(pool,workload);}catch(error){await heavyLease.release('failed',codexErrorCode(error));throw error;}
  if(!queueJob){await heavyLease.release('completed');return {action:'idle'};}
  const releaseHeavy=(...args:Parameters<typeof heavyLease.release>)=>outsideWorkflow(()=>heavyLease.release(...args));
  return withWorkflowClaim(queueJob.workflow!,async()=>{
  let stage = 'claim_job';
  let responseLength = 0;
  try {
    const repairTask = codexRepairTask(queueJob);

    if (queueJob.resourceType === "training_campaign") {
      const campaign = await activeCriteriaCampaign(queueJob.resourceId);
      if (!campaign) {
        await succeedCodexJob(pool, queueJob, { result: "no_longer_eligible" });
        await releaseHeavy("completed");
        return { action: "no_longer_eligible", jobId: queueJob.id };
      }
      const computed = await runCriteriaOnce(config,campaign,queueJob.id);
      if(!('payload' in computed))throw new Error('criteria_output_missing');
      const criteria=await workflowOutput(pool,queueJob.workflow!,async()=>{
        const result=await publishCriteria(campaign,computed.payload);
        await succeedCodexJob(pool,queueJob,{reviewKind:'acceptance_criteria'});return result;
      });
      await releaseHeavy("completed");
      return { ...criteria, jobId: queueJob.id };
    }

    if(repairTask==='repair_fact_feedback'){
      const jobId=queueJob.id;let publishedCompletion=false;
      const result=await repairFactFeedback(pool,queueJob.resourceId,async input=>{
        const response=await runCodexExec(config,async workspace=>{
          for(const page of input.pages){
            if(typeof page.image_storage_path==='string'&&process.env.STORAGE_DIR)
              await copyStorageFileIntoWorkspace(process.env.STORAGE_DIR,page.image_storage_path,
                path.join(workspace,`page-${page.page_number}-${page.id}${path.extname(page.image_storage_path)}`));
          }
          return input.prompt;
        },{jobId,task:input.task});
        const attempt=config.lastAttempt as {callId?:string}|undefined;
        if(!attempt?.callId)throw new Error('agent_feedback_receipt_missing');
        return {text:extractJsonObjectText(response),callId:attempt.callId};
      },{publish:operation=>workflowOutput(pool,queueJob.workflow!,operation),checkpoint:async(client,keys,complete)=>{
        await queueJob.workflow!.checkpoint(client,'feedback:'+createHash('sha256').update(JSON.stringify(keys)).digest('hex'),
          {batchId:queueJob.resourceId,keys});
        if(complete){await succeedCodexJob(pool,queueJob,{batchId:queueJob.resourceId});publishedCompletion=true;}
      }});
      if(!publishedCompletion)await succeedCodexJob(pool,queueJob,result);
      await releaseHeavy('completed');
      return {action:'repaired_fact_feedback',jobId,...result};
    }
    if(repairTask==='diagnose_refusal'){
      const adopted=(await pool.query('SELECT id FROM fact_feedback_batches WHERE legacy_decision_id=$1',[queueJob.resourceId])).rows[0];
      if(!adopted)throw new Error('agent_legacy_feedback_adoption_pending');
      await succeedCodexJob(pool,queueJob,{state:'superseded',feedbackId:adopted.id});await releaseHeavy('completed');
      return {action:'adopted_fact_feedback',jobId:queueJob.id};
    }
    const document = await candidateDocumentForJob(queueJob);
    if (!document) throw new Error("Queued candidate-review resource is unavailable.");
    if (repairTask === "match_topo_labels") {
      const result=await runBoundedTopoMatching(document.ingestionRunId,queueJob.input.afterArtifactId,queueJob.workflow!);
      await releaseHeavy("completed");
      return { action: "matched_topo_labels", jobId: queueJob.id, ...result };
    }
    stage = "export_context";
    const context = await exportCodexCandidateReviewContexts(pool, {
      documentId: document.sourceDocumentId,
      ingestionRunId: document.ingestionRunId,
      ...(queueJob.resourceType === "candidate" ? { candidateId: queueJob.resourceId } : {}),
      state: queueJob.workload === "targeted_repair" ? "all" : "active",
      limit: queueJob.resourceType === "candidate" ? 1 : config.limit
    });
    if (!context.candidates.length) {
      await succeedCodexJob(pool, queueJob, { result: "no_eligible_candidates" });
      await releaseHeavy("completed");
      return { action: "no_eligible_candidates", jobId: queueJob.id };
    }
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_context_exported",
      status: "completed",
      message: `Exported ${context.candidates.length} parser claim(s) for Codex review.`,
      payload: {
        codexJobId: queueJob.id,
        candidateCount: context.candidates.length,
        schemaVersion: context.schemaVersion
      }
    });
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_review_started",
      status: "processing",
      message: "Codex candidate review started.",
      payload: {
        codexJobId: queueJob.id,
        candidateCount: context.candidates.length,
        assignment: "processing settings"
      }
    });
    stage = "codex_exec";
    const response = await runCodexExec(config, async (workspace) => {
      const stagedContext = await stageCandidateReviewImages(context, workspace);
      const taskInstructions = repairTask
        ? `\nTargeted task from the durable job input_json: ${repairTask}.\n${repairTask === "match_topo_labels"
          ? "Match observed labels to source-local candidates using label, normalized name, hierarchy, order and neighbouring anchors. Grades never establish identity. Record ambiguities and keep every Catalog target under human choice."
          : "Address this task against the staged source evidence. Retain uncertain readings as unresolved and preserve source citations."}\n`
        : "";
      return buildPrompt(stagedContext) + taskInstructions;
    },{jobId:queueJob.id,task:queueJob.workload=== "targeted_repair"?"targeted_repair":"candidate_review"});
    responseLength = response.length;
    stage = "parse_response";
    const raw = JSON.parse(extractJsonObjectText(response)) as unknown;
    stage = "validate_decisions";
    const payload = CodexCandidateDecisionImportSchema.parse(raw);
    stage = "check_coverage";
    assertExactCandidateDecisionCoverage(payload.decisions, context.candidates);
    stage = "stage_import";
    const result = await workflowOutput(pool,queueJob.workflow!,async()=>{
      const imported=await stageCodexCandidateDecisionImport(pool,payload);
      if(imported.results.some(item=>item.status==='failed'))throw new Error('candidate_import_incomplete');
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_decisions_imported",
      status: "completed",
      message: "Codex candidate recommendations staged for human Final Stamp.",
      payload: { codexJobId: queueJob.id, candidateCount: context.candidates.length, attempt:config.lastAttempt, result:imported }
    });
    await succeedCodexJob(pool, queueJob, { candidateCount: context.candidates.length,attempt:config.lastAttempt, ...(repairTask ? { task: repairTask } : {}) });
      return imported;
    });
    await releaseHeavy("completed");
    return {
      action: queueJob.workload === "targeted_repair" ? "repaired_candidate" : "reviewed_candidates",
      jobId: queueJob.id,
      candidateCount: context.candidates.length,
      result
    };
  } catch (error) {
    if(error instanceof Error&&error.message==='candidate_quantum_exhausted'&&queueJob){
      await checkpointCandidateReviewJob(pool,queueJob);
      await releaseHeavy('completed');
      return {action:'review_quantum_checkpoint',jobId:queueJob.id,more:true};
    }
    const code = codexErrorCode(error);
    const diagnostic = {
      stage,
      errorType: error instanceof Error ? error.constructor.name : typeof error,
      ...(responseLength ? { responseLength } : {}),
      ...(error instanceof z.ZodError ? {
        issuePaths: error.issues.slice(0, 5).map((issue) => issue.path.map(String).join("."))
      } : {})
    };
    let nextRetryAt: string | null = null;
    if (queueJob) {
      if (code === "subscription_rate_limited") {
        nextRetryAt = (await rateLimitCodexJob(pool, queueJob, error)).toISOString();
      } else if (code === "codex_auth_unavailable" || ["agent_auth_invalid","agent_auth_refresh_reused","agent_auth_expired","agent_auth_revoked","agent_account_busy","agent_account_cooldown","agent_auth_unavailable","agent_provider_unavailable","agent_subscription_unavailable","agent_connection_disabled","agent_assignment_unavailable","agent_workspace_paused"].includes(code)) {
        nextRetryAt = (await deferCodexJobForAuth(pool, queueJob, error)).toISOString();
        await outsideWorkflow(()=>recordCodexReadiness(pool,false,code));
      } else {
        await failCodexJob(pool, queueJob, error);
      }
    }
    await releaseHeavy("failed", code);
    return {
      action: code === "subscription_rate_limited"
        ? "rate_limited"
        : code === "codex_auth_unavailable"
        ? "auth_degraded"
        : "failed",
      jobId: queueJob?.id ?? null,
      errorCode: code,
      diagnostic,
      nextRetryAt
    };
  }
  });
}

async function main(): Promise<void> {
  clearSupplementaryGroups();
  const config = loadConfig();
  await requeueInterruptedCodexJobs(pool, "candidate_review");
  await requeueInterruptedCodexJobs(pool, "targeted_repair");
  do {
    try {
      await pool.query("SELECT singleton FROM processing_settings WHERE singleton");
      await recordCodexReadiness(pool, true);
    } catch {
      await recordCodexReadiness(pool, false, "codex_auth_unavailable").catch(() => undefined);
      console.error(JSON.stringify({ action: "degraded", errorCode: "codex_auth_unavailable" }));
      console.log(JSON.stringify({schemaVersion:"topomare.worker-result.v1",outcome:"deferred",reason:"database_unavailable",retryAt:null}));
      if (config.runOnce) break;
      await sleep(config.pollIntervalSeconds * 1000);
      continue;
    }
    try {
      const result = config.runOnce?await runCandidateQuantum(async deadline=>{
        const unit=await runOnce({...config,deadline});
        console.log(JSON.stringify(unit));
        return unit;
      },candidateCallBudget(config.timeoutSeconds,envInt('TOPOMARE_WORK_QUANTUM_SECONDS',780,120))):await runOnce(config);
      console.log(JSON.stringify(result));
      const action=String(result.action);
      const outcome = candidateWorkerOutcome(result);
      console.log(JSON.stringify({schemaVersion:"topomare.worker-result.v1",outcome,
        reason:result.errorCode ?? action,retryAt:result.nextRetryAt ?? null}));
    } catch (error) {
      console.error(JSON.stringify({ action: "error", errorCode: codexErrorCode(error) }));
      console.log(JSON.stringify({schemaVersion:"topomare.worker-result.v1",outcome:"failed",reason:codexErrorCode(error),retryAt:null}));
    }
    if (config.runOnce) {
      break;
    }
    await sleep(config.pollIntervalSeconds * 1000);
  } while (true);
}

main()
  .catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
