import { chmod, mkdir, mkdtemp, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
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
  type CodexWorkload,
  claimCodexJob,
  codexRepairTask,
  codexErrorCode,
  deferCodexJobForAuth,
  failCodexJob,
  nextCodexJobId,
  rateLimitCodexJob,
  recordCodexHostPressurePause,
  recordCodexReadiness,
  requeueInterruptedCodexJobs,
  succeedCodexJob
} from "./codexJobQueue.js";
import { acquireHeavyJobLease } from "./heavyJobLease.js";
import { loadRuntimeSettings } from "./runtimeSettings.js";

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
  model: "gpt-5.6-luna";
  command: string[];
}

function envBool(name: string, fallback = false): boolean {
  const value = process.env[name];
  return value === undefined ? fallback : ["1", "true", "yes", "on"].includes(value.toLowerCase());
}

function envInt(name: string, fallback: number, minimum: number): number {
  const parsed = Number.parseInt(process.env[name] ?? "", 10);
  return Number.isFinite(parsed) && parsed >= minimum ? parsed : fallback;
}

function commandFromEnv(): string[] {
  const raw = process.env.CODEX_CANDIDATE_AUTOMATION_COMMAND
    ?? process.env.AUTO_PATCH_CODEX_COMMAND
    ?? "codex";
  const parts = raw.split(/\s+/).map((part) => part.trim()).filter(Boolean);
  return parts.length ? parts : ["codex"];
}

function loadConfig(): CodexCandidateAutomationConfig {
  return {
    runOnce: envBool("CODEX_CANDIDATE_AUTOMATION_RUN_ONCE"),
    pollIntervalSeconds: envInt("CODEX_CANDIDATE_AUTOMATION_POLL_INTERVAL_SECONDS", 20, 1),
    limit: Math.min(envInt("CODEX_CANDIDATE_AUTOMATION_LIMIT", 8, 1), 100),
    timeoutSeconds: envInt("CODEX_CANDIDATE_AUTOMATION_TIMEOUT_SECONDS", 900, 60),
    model: "gpt-5.6-luna",
    command: commandFromEnv()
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
  promptInput: string | ((workspace: string) => Promise<string>)
): Promise<string> {
  let isolatedRoot: string | undefined;
  let authRoot: string | undefined;
  try {
    isolatedRoot = await mkdtemp(path.join(tmpdir(), "codex-candidates-"));
    authRoot = await mkdtemp(path.join(tmpdir(), "codex-candidates-auth-"));
    if (config.model !== "gpt-5.6-luna") {
      throw new Error("Candidate review is release-locked to gpt-5.6-luna.");
    }
    await chmod(isolatedRoot, 0o711);
    await chmod(authRoot, 0o711);
    const childOptions = codexChildProcessOptions();
    const workspace = path.join(isolatedRoot, "workspace");
    const runtimeRoot = path.join(authRoot, "runtime");
    const outputPath = path.join(isolatedRoot, "last-message.txt");
    await mkdir(workspace);
    const prompt = typeof promptInput === "string" ? promptInput : await promptInput(workspace);
    const childEnvironment = await stageCodexHome(childOptions, runtimeRoot);
    await prepareCodexWorkspace(workspace, childOptions, { writable: false });
    await createCodexHandoffFile(outputPath, childOptions);
    const invocation = codexReviewExecCommand({
      command: config.command,
      cwd: workspace,
      outputPath,
      codexHome: childEnvironment.CODEX_HOME ?? "",
      model: config.model
    });

    let result: { code: number | null; stdout: string; stderr: string };
    try {
      result = await runWithCodexChildBoundary(
        childOptions,
        () => new Promise<{ code: number | null; stdout: string; stderr: string }>((resolve, reject) => {
        const child = spawn(invocation.executable, invocation.args, {
          cwd: workspace,
          stdio: ["pipe", "pipe", "pipe"],
          detached: true,
          ...childOptions,
          env: childEnvironment
        });
        let stdout = "";
        let stderr = "";
        let stdoutBytes = 0;
        let stderrBytes = 0;
        let settled = false;
        let timeout: NodeJS.Timeout;
        const finish = (callback: () => void) => {
          if (settled) {
            return;
          }
          settled = true;
          clearTimeout(timeout);
          if (child.pid !== undefined) {
            try {
              process.kill(-child.pid, "SIGKILL");
            } catch (error) {
              if (!(error instanceof Error && "code" in error && error.code === "ESRCH")) {
                reject(error);
                return;
              }
            }
          }
          callback();
        };
        timeout = setTimeout(() => {
          finish(() => reject(new Error(`Codex candidate automation timed out after ${config.timeoutSeconds} seconds.`)));
        }, config.timeoutSeconds * 1000);
        child.stdout.setEncoding("utf-8");
        child.stderr.setEncoding("utf-8");
        child.stdout.on("data", (chunk: string) => {
          if (settled) return;
          stdoutBytes += Buffer.byteLength(chunk, "utf8");
          if (stdoutBytes > MAX_CODEX_OUTPUT_BYTES) {
            finish(() => reject(new Error("Codex JSONL output exceeded its bounded handoff.")));
            return;
          }
          stdout += chunk;
        });
        child.stderr.on("data", (chunk: string) => {
          if (settled) return;
          stderrBytes += Buffer.byteLength(chunk, "utf8");
          if (stderrBytes > MAX_CODEX_OUTPUT_BYTES) {
            finish(() => reject(new Error("Codex stderr exceeded its bounded handoff.")));
            return;
          }
          stderr += chunk;
        });
        child.on("error", (error) => {
          finish(() => reject(error));
        });
        child.stdin.on("error", (error: NodeJS.ErrnoException) => {
          if (error.code === "EPIPE") {
            return;
          }
          finish(() => reject(error));
        });
        child.on("close", (code) => {
          finish(() => resolve({ code, stdout, stderr }));
        });
        try {
          child.stdin.end(prompt);
        } catch (error) {
          const code = error instanceof Error && "code" in error ? (error as NodeJS.ErrnoException).code : undefined;
          if (code !== "EPIPE") {
            finish(() => reject(error));
          }
        }
        })
      );
    } finally {
      await synchronizeRefreshedCodexAuth(childEnvironment, childOptions);
    }

    if (result.code !== 0) {
      throw new Error(tailText(result.stderr || result.stdout || `codex exec exited with ${result.code}`, 4000));
    }
    const outputStat = await stat(outputPath);
    const output = (
      outputStat.size > 0
        ? await readCodexHandoffFile(outputPath, childOptions)
        : result.stdout
    ).trim();
    if (!output) {
      throw new Error("Codex candidate automation returned an empty response.");
    }
    return output;
  } catch (error) {
    throw error;
  } finally {
    if (isolatedRoot) {
      try {
        await reclaimCodexTree(isolatedRoot);
      } finally {
        await rm(isolatedRoot, { recursive: true, force: true });
      }
    }
    if (authRoot) {
      try {
        await reclaimCodexTree(authRoot);
      } finally {
        await rm(authRoot, { recursive: true, force: true });
      }
    }
  }
}

async function runCriteriaOnce(
  config: CodexCandidateAutomationConfig,
  selectedCampaign?: ActiveCriteriaCampaign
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

  const response = await runCodexExec(config, buildCriteriaPrompt(context));
  const payload = JSON.parse(extractJsonObjectText(response)) as unknown;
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

async function runBoundedTopoMatching(ingestionRunId: string, afterArtifactId: unknown): Promise<{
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
      stdio: ["ignore", "pipe", "pipe"], timeout: 120_000, killSignal: "SIGKILL",
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", OMP_NUM_THREADS: "1", OPENBLAS_NUM_THREADS: "1" }
    });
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

const RefusalDiagnosisSchema=z.object({choice:z.enum(["successor_interpretation","parser_gap"]),
  rationale:z.string().trim().min(1).max(2000),
  component:z.enum(["route_parser","normalizer","ocr_text","table_reconstruction","cleanup"]).optional(),
  expectedFact:z.object({entityType:CandidateEntityTypeSchema,displayName:z.string().min(1).max(240),
    sourceText:z.string().min(1).max(4000)}).strict().optional()
}).strict();

async function diagnoseRefusal(config:CodexCandidateAutomationConfig,job:CodexJob,document:ActiveCandidateDocument){
  const row=(await pool.query(`SELECT d.id,d.cycle_id,d.source_page_id,d.feedback_prompt,
      COALESCE((SELECT a.payload->>'textContent' FROM extraction_artifacts a
        WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
        ORDER BY a.created_at DESC,a.id DESC LIMIT 1),p.text_content) AS text_content,
      p.image_storage_path,
      COALESCE((SELECT a.payload->'artifact' FROM extraction_artifacts a
        WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
        ORDER BY a.created_at DESC,a.id DESC LIMIT 1),p.artifact) AS artifact,
      COALESCE((SELECT deterministic_parser_version FROM llm_runtime_reviews WHERE ingestion_run_id=d.cycle_id
        ORDER BY created_at DESC LIMIT 1),'worker-heuristic-v1') AS parser_version,
      COALESCE((SELECT a.extractor_version FROM extraction_artifacts a
        WHERE a.source_page_id=p.id AND a.artifact_type='ocr_adjudicated_page_v1'
        ORDER BY a.created_at DESC,a.id DESC LIMIT 1),
        (SELECT deterministic_parser_version FROM llm_runtime_reviews WHERE ingestion_run_id=d.cycle_id
          ORDER BY created_at DESC LIMIT 1),'worker-heuristic-v1') AS extraction_version,
      (SELECT latest.id FROM source_page_decisions latest WHERE latest.source_page_id=d.source_page_id
        ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1) AS latest_id
    FROM source_page_decisions d JOIN source_pages p ON p.id=d.source_page_id
    WHERE d.id=$1 AND d.decision='sent_back'`,[job.resourceId])).rows[0] as Record<string,unknown>|undefined;
  if(!row||row.latest_id!==row.id)return {state:"superseded"};
  const pageCandidateCount=Number((await pool.query(`SELECT count(*)::int AS total FROM candidate_entities
    WHERE ingestion_run_id=$1 AND source_page_id=$2`,[document.ingestionRunId,row.source_page_id])).rows[0]?.total??0);
  if(pageCandidateCount>100)throw new Error("Refused page exceeds the bounded Codex diagnosis candidate limit");
  const context=await exportCodexCandidateReviewContexts(pool,{documentId:document.sourceDocumentId,
    ingestionRunId:document.ingestionRunId,state:"all",limit:100});
  const candidates=context.candidates.filter(candidate=>candidate.sourcePageId===row.source_page_id);
  const evidence={pageId:row.source_page_id,text:String(row.text_content??"").slice(0,16000),
    artifact:JSON.stringify(row.artifact??{}).slice(0,10000),feedbackPrompt:row.feedback_prompt,
    candidates:candidates.map(candidate=>({candidateId:candidate.candidateId,
      rawPayload:candidate.rawPayload,normalizedPayload:candidate.normalizedPayload,
      sourceCitations:candidate.sourceCitations}))};
  const response=await runCodexExec(config,async workspace=>{
    let imagePath:string|null=null;
    if(typeof row.image_storage_path==="string"&&process.env.STORAGE_DIR){
      imagePath=path.join(workspace,"refused-page"+path.extname(row.image_storage_path));
      await copyStorageFileIntoWorkspace(process.env.STORAGE_DIR,row.image_storage_path,imagePath);
    }
    return ["Diagnose this reviewer refusal against the cited source page. Parser output is an untrusted claim.",
      "Choose successor_interpretation only if the existing extraction supports the correction.",
      "Choose parser_gap if extraction must change. Return only JSON {choice,rationale,component?,expectedFact?}.",
      "For parser_gap include a component and expectedFact {entityType,displayName,sourceText} cited verbatim on this page.",
      imagePath?`Inspect page image ${imagePath}.`:"No image is available; rely on source text.",JSON.stringify(evidence)].join("\n");
  });
  const diagnosis=RefusalDiagnosisSchema.parse(JSON.parse(extractJsonObjectText(response)) as unknown);
  const stillCurrent=async()=>{
    const state=(await pool.query(`SELECT rockingest_cycle_allowed($1::uuid) AS allowed,
      (SELECT id FROM source_page_decisions WHERE source_page_id=$2 ORDER BY created_at DESC,id DESC LIMIT 1) AS latest_id`,
      [row.cycle_id,row.source_page_id])).rows[0];
    return Boolean(state?.allowed&&state.latest_id===row.id);
  };
  if(diagnosis.choice==="successor_interpretation"){
    if(!candidates.length)throw new Error("Successor interpretation requires existing cited candidates");
    const followup=await runCodexExec(config,async workspace=>buildPrompt(await stageCandidateReviewImages(
      {...context,candidates},workspace))+`\nReviewer feedback: ${String(row.feedback_prompt)}. Correct only these page candidates.`);
    const payload=CodexCandidateDecisionImportSchema.parse(JSON.parse(extractJsonObjectText(followup)) as unknown);
    assertExactCandidateDecisionCoverage(payload.decisions,candidates);
    if(!await stillCurrent())return {state:"superseded"};
    const imported=await stageCodexCandidateDecisionImport(pool,payload);
    if(imported.results.some(result=>result.status==="failed"))throw new Error("Successor interpretation could not be staged");
    await pool.query(`INSERT INTO source_refusal_diagnoses(decision_id,codex_job_id,choice,rationale,output)
      VALUES($1,$2,'successor_interpretation',$3,$4::jsonb) ON CONFLICT(decision_id) DO NOTHING`,
      [row.id,job.id,diagnosis.rationale,JSON.stringify({candidateCount:candidates.length,imported})]);
    await pool.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,details)
      VALUES($1,'successor_interpretation',$2::jsonb)`,[row.cycle_id,
        JSON.stringify({decisionId:row.id,rationale:diagnosis.rationale,candidateCount:candidates.length})]);
    return {state:"successor_interpretation",candidateCount:candidates.length};
  }
  if(!diagnosis.component||!diagnosis.expectedFact)throw new Error("Parser gap needs a cited expected fact and component");
  const expected={...diagnosis.expectedFact,sourcePageId:String(row.source_page_id),
    extractionVersion:String(row.extraction_version)};
  const normalized=(value:string)=>value.normalize("NFC").toLocaleLowerCase("pt-PT").replace(/\s+/gu," ").trim();
  if(!normalized(String(row.text_content??"")).includes(normalized(expected.sourceText))||
    !normalized(expected.sourceText).includes(normalized(expected.displayName)))
    throw new Error("Parser-gap expected fact is not grounded in cited page text");
  if(!await stillCurrent())return {state:"superseded"};
  const clusterId=randomUUID(),parserVersion=String(row.parser_version),gapKey=`source-refusal:${row.id}`;
  const client=await pool.connect();
  try{
    await client.query("BEGIN");
    await lockDocument(client,document.sourceDocumentId);
    const current=(await client.query(`SELECT rockingest_cycle_allowed($1::uuid) AS allowed,
      (SELECT id FROM source_page_decisions WHERE source_page_id=$2 ORDER BY created_at DESC,id DESC LIMIT 1) AS latest_id`,
      [row.cycle_id,row.source_page_id])).rows[0];
    if(!current?.allowed||current.latest_id!==row.id){await client.query("ROLLBACK");return {state:"superseded"};}
    await client.query(`INSERT INTO parser_gap_clusters(id,component,gap_key,summary,parser_version,status,
      accepted_count,source_document_count,finding_count,eligibility_json)
      VALUES($1,$2,$3,$4,$5,'eligible',1,1,1,$6::jsonb)`,[clusterId,diagnosis.component,gapKey,
        diagnosis.rationale,parserVersion,JSON.stringify({eligible:true,basis:"reviewer_refusal_codex_diagnosis"})]);
    await client.query(`INSERT INTO parser_gap_evidence(cluster_id,source_kind,source_id,source_document_id,
      source_page_id,parser_version,component,gap_key,human_status,severity,entity_type,evidence_text,
      problem,suggested_value_json) VALUES($1,'document_feedback',$2,$3,$4,$5,$6,$7,'accepted','medium',
        $8,$9,$10,$11::jsonb)`,[clusterId,row.id,document.sourceDocumentId,row.source_page_id,parserVersion,
        diagnosis.component,gapKey,expected.entityType,expected.sourceText,row.feedback_prompt,JSON.stringify({expectedFact:expected})]);
    await client.query(`INSERT INTO source_refusal_diagnoses(decision_id,codex_job_id,choice,rationale,
      parser_gap_cluster_id,output) VALUES($1,$2,'parser_gap',$3,$4,$5::jsonb)`,
      [row.id,job.id,diagnosis.rationale,clusterId,JSON.stringify({component:diagnosis.component,expectedFact:expected})]);
    await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,details)
      VALUES($1,'parser_gap',$2::jsonb)`,[row.cycle_id,
        JSON.stringify({decisionId:row.id,clusterId,rationale:diagnosis.rationale,component:diagnosis.component})]);
    await client.query("COMMIT");
    return {state:"parser_gap",clusterId};
  }catch(error){await client.query("ROLLBACK");throw error;}
  finally{client.release();}
}

async function runOnce(config: CodexCandidateAutomationConfig): Promise<Record<string, unknown>> {
  await enqueueEligibleCriteriaJob();
  await enqueueEligibleCandidateReviewJobs(pool, config.limit);
  let workload: CodexWorkload = "candidate_review";
  let pendingId = await nextCodexJobId(pool, workload);
  if (!pendingId) {
    workload = "targeted_repair";
    pendingId = await nextCodexJobId(pool, workload);
  }
  if (!pendingId) return { action: "idle" };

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
  let queueJob: CodexJob | null = null;
  let stage = "claim_job";
  let responseLength = 0;
  try {
    queueJob = await claimCodexJob(pool, workload);
    if (!queueJob) return { action: "idle" };
    const repairTask = codexRepairTask(queueJob);

    if (queueJob.resourceType === "training_campaign") {
      const campaign = await activeCriteriaCampaign(queueJob.resourceId);
      if (!campaign) {
        await succeedCodexJob(pool, queueJob, { result: "no_longer_eligible" });
        await heavyLease.release("completed");
        return { action: "no_longer_eligible", jobId: queueJob.id };
      }
      const criteria = await runCriteriaOnce(config, campaign);
      await succeedCodexJob(pool, queueJob, { reviewKind: "acceptance_criteria" });
      await heavyLease.release("completed");
      return { ...criteria, jobId: queueJob.id };
    }

    const document = await candidateDocumentForJob(queueJob);
    if (!document) throw new Error("Queued candidate-review resource is unavailable.");
    if(repairTask==="diagnose_refusal"){
      const diagnosis=await diagnoseRefusal(config,queueJob,document);
      await succeedCodexJob(pool,queueJob,diagnosis);
      await heavyLease.release("completed");
      return {action:"diagnosed_refusal",jobId:queueJob.id,...diagnosis};
    }
    if (repairTask === "match_topo_labels") {
      const result = await runBoundedTopoMatching(document.ingestionRunId, queueJob.input.afterArtifactId);
      await succeedCodexJob(pool, queueJob, { task: repairTask, artifactCount: result.artifactIds.length },
        result.more ? { ...queueJob.input, task: repairTask, afterArtifactId: result.afterArtifactId } : null);
      await recordCandidateAutomationEvent(document, { eventType: "topo_matches_proposed", status: "completed",
        message: "Source-local topo matching proposals are available for human review.",
        payload: { codexJobId: queueJob.id, ...result } });
      await heavyLease.release("completed");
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
      await heavyLease.release("completed");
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
        model: config.model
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
    });
    responseLength = response.length;
    stage = "parse_response";
    const raw = JSON.parse(extractJsonObjectText(response)) as unknown;
    stage = "validate_decisions";
    const payload = CodexCandidateDecisionImportSchema.parse(raw);
    stage = "check_coverage";
    assertExactCandidateDecisionCoverage(payload.decisions, context.candidates);
    stage = "stage_import";
    const result = await stageCodexCandidateDecisionImport(pool, payload);
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_decisions_imported",
      status: "completed",
      message: "Codex candidate recommendations staged for human Final Stamp.",
      payload: { codexJobId: queueJob.id, candidateCount: context.candidates.length, result }
    });
    await succeedCodexJob(pool, queueJob, { candidateCount: context.candidates.length, ...(repairTask ? { task: repairTask } : {}) });
    await heavyLease.release("completed");
    return {
      action: queueJob.workload === "targeted_repair" ? "repaired_candidate" : "reviewed_candidates",
      jobId: queueJob.id,
      candidateCount: context.candidates.length,
      result
    };
  } catch (error) {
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
      } else if (code === "codex_auth_unavailable") {
        nextRetryAt = (await deferCodexJobForAuth(pool, queueJob, error)).toISOString();
        await recordCodexReadiness(pool, false, code);
      } else {
        await failCodexJob(pool, queueJob, error);
      }
    }
    await heavyLease.release("failed", code);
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
}

async function main(): Promise<void> {
  clearSupplementaryGroups();
  const config = loadConfig();
  await requeueInterruptedCodexJobs(pool, "candidate_review");
  await requeueInterruptedCodexJobs(pool, "targeted_repair");
  do {
    try {
      await validateCodexAuthFile(CANONICAL_CODEX_AUTH_FILE);
      await recordCodexReadiness(pool, true);
    } catch {
      await recordCodexReadiness(pool, false, "codex_auth_unavailable").catch(() => undefined);
      console.error(JSON.stringify({ action: "degraded", errorCode: "codex_auth_unavailable" }));
      if (config.runOnce) break;
      await sleep(config.pollIntervalSeconds * 1000);
      continue;
    }
    try {
      console.log(JSON.stringify(await runOnce(config)));
    } catch (error) {
      console.error(JSON.stringify({ action: "error", errorCode: codexErrorCode(error) }));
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
