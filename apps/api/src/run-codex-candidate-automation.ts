import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { recordCampaignEvent } from "./campaignEvents.js";
import { pool, closeDb } from "./db.js";
import { applyCodexCandidateDecisionImport, exportCodexCandidateReviewContexts } from "./codexCandidateDecisions.js";
import { automationPauseReason } from "./automationSafety.js";
import { loadRuntimeSettings } from "./runtimeSettings.js";

interface ActiveCandidateDocument {
  campaignId: string;
  iterationId: string;
  sourceDocumentId: string;
  ingestionRunId: string;
  originalFilename: string;
}

interface CodexCandidateAutomationConfig {
  runOnce: boolean;
  pollIntervalSeconds: number;
  limit: number;
  timeoutSeconds: number;
  model: string | undefined;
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

function envString(name: string): string | undefined {
  const value = process.env[name]?.trim();
  return value ? value : undefined;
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
    limit: Math.min(envInt("CODEX_CANDIDATE_AUTOMATION_LIMIT", 25, 1), 100),
    timeoutSeconds: envInt("CODEX_CANDIDATE_AUTOMATION_TIMEOUT_SECONDS", 900, 60),
    model: envString("CODEX_CANDIDATE_AUTOMATION_MODEL")
      ?? envString("AUTO_PATCH_OPENAI_MODEL")
      ?? envString("AUTO_PATCH_MODEL"),
    command: commandFromEnv()
  };
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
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

async function activeCandidateDocument(): Promise<ActiveCandidateDocument | null> {
  const result = await pool.query<ActiveCandidateDocument>(
    `
      SELECT
        c.id::text AS "campaignId",
        i.id::text AS "iterationId",
        d.id::text AS "sourceDocumentId",
        m.ingestion_run_id::text AS "ingestionRunId",
        d.original_filename AS "originalFilename"
      FROM training_campaigns c
      JOIN training_campaign_iterations i ON i.id = c.current_iteration_id
      JOIN training_campaign_metrics m ON m.campaign_id = c.id AND m.iteration_id = i.id
      JOIN source_documents d ON d.id = m.source_document_id
      WHERE c.status = 'running'
        AND c.auto_run_enabled = true
        AND i.status = 'awaiting_codex'
        AND EXISTS (
          SELECT 1
          FROM candidate_entities candidate
          WHERE candidate.source_document_id = d.id
            AND candidate.ingestion_run_id = m.ingestion_run_id
            AND candidate.review_state = 'pending'
        )
      ORDER BY c.next_action_at ASC, i.iteration_number ASC, m.created_at ASC
      LIMIT 1
    `
  );
  return result.rows[0] ?? null;
}

function buildPrompt(context: unknown): string {
  return [
    "You are Codex running as the local autonomous candidate verifier for a climbing guide ingestion campaign.",
    "The parser is untrusted. Parser confidence values are non-authoritative and must not be used as truth.",
    "Verify every candidate against source text, citations, rendered table evidence, and page artifact data in the JSON.",
    "Return only valid JSON matching schemaVersion codex-candidate-decisions-v1.",
    "Use approved only when the candidate payload already exactly matches the source.",
    "Use edited when you can provide the corrected final candidate payload from source evidence.",
    "Use rejected for false positives.",
    "Use needs_more_context for ambiguous, safety-sensitive, unreadable, or insufficiently cited candidates.",
    "Set checkedCitations true only when you actually verified citation/source evidence.",
    "Set riskClass low only for straightforward non-safety climbing entities.",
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

async function runCodexExec(config: CodexCandidateAutomationConfig, prompt: string): Promise<string> {
  const dir = await mkdtemp(path.join(tmpdir(), "codex-candidates-"));
  const outputPath = path.join(dir, "last-message.txt");
  try {
    await writeFile(outputPath, "", "utf-8");
    const command = config.command[0] ?? "codex";
    const commandPrefixArgs = config.command.slice(1);
    const args = [
      ...commandPrefixArgs,
      "--ask-for-approval",
      "never",
      "exec",
      "--sandbox",
      "read-only",
      "--ephemeral",
      "--skip-git-repo-check",
      "-C",
      process.cwd(),
      "--output-last-message",
      outputPath
    ];
    if (config.model) {
      args.push("-m", config.model);
    }
    args.push("-");

    const result = await new Promise<{ code: number | null; stdout: string; stderr: string }>((resolve, reject) => {
      const child = spawn(command, args, { cwd: process.cwd(), stdio: ["pipe", "pipe", "pipe"] });
      let stdout = "";
      let stderr = "";
      let settled = false;
      let timeout: NodeJS.Timeout;
      const finish = (callback: () => void) => {
        if (settled) {
          return;
        }
        settled = true;
        clearTimeout(timeout);
        callback();
      };
      timeout = setTimeout(() => {
        child.kill("SIGTERM");
        finish(() => reject(new Error(`Codex candidate automation timed out after ${config.timeoutSeconds} seconds.`)));
      }, config.timeoutSeconds * 1000);
      child.stdout.setEncoding("utf-8");
      child.stderr.setEncoding("utf-8");
      child.stdout.on("data", (chunk: string) => {
        stdout += chunk;
      });
      child.stderr.on("data", (chunk: string) => {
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
    });

    if (result.code !== 0) {
      throw new Error(tailText(result.stderr || result.stdout || `codex exec exited with ${result.code}`, 4000));
    }
    const output = (await readFile(outputPath, "utf-8")).trim() || result.stdout.trim();
    if (!output) {
      throw new Error("Codex candidate automation returned an empty response.");
    }
    return output;
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

async function runOnce(config: CodexCandidateAutomationConfig): Promise<Record<string, unknown>> {
  const settings = await loadRuntimeSettings(pool);
  const pauseReason = automationPauseReason(settings);
  if (pauseReason) {
    return { action: "paused", reason: pauseReason };
  }

  const document = await activeCandidateDocument();
  if (!document) {
    return { action: "idle" };
  }
  const context = await exportCodexCandidateReviewContexts(pool, {
    documentId: document.sourceDocumentId,
    ingestionRunId: document.ingestionRunId,
    state: "pending",
    limit: config.limit
  });
  if (!context.candidates.length) {
    return { action: "idle", document };
  }
  await recordCandidateAutomationEvent(document, {
    eventType: "codex_context_exported",
    status: "completed",
    message: `Exported ${context.candidates.length} parser claim(s) for Codex review.`,
    payload: {
      candidateCount: context.candidates.length,
      limit: config.limit,
      schemaVersion: context.schemaVersion
    }
  });

  await recordCandidateAutomationEvent(document, {
    eventType: "codex_review_started",
    status: "processing",
    message: "Codex candidate review started.",
    payload: {
      candidateCount: context.candidates.length,
      command: config.command[0] ?? "codex",
      model: config.model ?? null
    }
  });
  let response = "";
  let result: Awaited<ReturnType<typeof applyCodexCandidateDecisionImport>>;
  try {
    response = await runCodexExec(config, buildPrompt(context));
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_review_completed",
      status: "completed",
      message: "Codex candidate review produced a response.",
      payload: {
        responseCharacters: response.length
      }
    });
    const payload = JSON.parse(extractJsonObjectText(response)) as unknown;
    result = await applyCodexCandidateDecisionImport(pool, payload);
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_decisions_imported",
      status: "completed",
      message: "Codex candidate decisions imported.",
      payload: {
        result,
        candidateCount: context.candidates.length
      }
    });
  } catch (error) {
    await recordCandidateAutomationEvent(document, {
      eventType: "codex_review_failed",
      status: "failed",
      message: error instanceof Error ? error.message : "Codex candidate review failed.",
      payload: {
        candidateCount: context.candidates.length,
        responseCharacters: response.length
      }
    });
    throw error;
  }
  return {
    action: "reviewed_candidates",
    document,
    candidateCount: context.candidates.length,
    result
  };
}

async function main(): Promise<void> {
  if (envBool("CODEX_CANDIDATE_AUTOMATION_DISABLED")) {
    console.log(JSON.stringify({ action: "disabled" }));
    return;
  }
  const config = loadConfig();
  do {
    try {
      console.log(JSON.stringify(await runOnce(config)));
    } catch (error) {
      console.error(error instanceof Error ? error.message : error);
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
