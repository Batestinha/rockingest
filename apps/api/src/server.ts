import multipart from "@fastify/multipart";
import Fastify, { LogController } from "fastify";
import { CatalogProposalApiClient, CatalogPublicationService } from "./catalogPublication.js";
import { ROCKINGEST_CANONICAL_ORIGIN, config } from "./config.js";
import { closeDb, pool } from "./db.js";
import { cleanupAbandonedDocumentUploads, MAX_UPLOAD_BYTES } from "./documentUpload.js";
import { ResumableUploadService } from "./resumableUploadService.js";
import { registerResumableUploadRoutes } from "./routes/resumableUploads.js";
import { registerInternalMutationAuthorization } from "./internalAuthorization.js";
import { readRuntimeToken } from "./runtimeSecret.js";
import { buildMonitoringApp } from "./monitoring.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerCatalogPublicationRoutes } from "./routes/catalogPublications.js";
import { registerCodexDecisionRoutes } from "./routes/codexDecisions.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import { advanceAutonomousCampaignsOnce, registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";
import { registerWebSourceRoutes } from "./routes/webSources.js";
import { registerWorkspaceDataRoutes } from "./routes/workspaceData.js";
import { TopomareBrowserUpstream } from "./topomareBrowser.js";
import {
  registerWorkspaceFacadeHooks,
  workspaceFacadeRewriteUrl
} from "./workspaceFacade.js";

const app = Fastify({
  logger: true,
  // Browser mutations may contain evidence annotations. Request bodies must
  // never be emitted by access logging.
  logController: new LogController({ disableRequestLogging: true }),
  rewriteUrl: workspaceFacadeRewriteUrl
});

await app.register(multipart, {
  throwFileSizeLimit: false,
  limits: {
    fileSize: MAX_UPLOAD_BYTES,
    files: 1,
    fields: 0,
    parts: 1
  }
});

app.get("/health", async () => ({ ok: true }));

const platformBrowser = new TopomareBrowserUpstream({
  provider: "platform",
  origin: config.PLATFORM_API_ORIGIN,
  browserOrigins: [ROCKINGEST_CANONICAL_ORIGIN],
  timeoutMs: config.PROVIDER_TIMEOUT_MS
});
const rockdbBrowser = new TopomareBrowserUpstream({
  provider: "rockdb",
  origin: config.ROCKDB_API_ORIGIN,
  browserOrigins: [ROCKINGEST_CANONICAL_ORIGIN],
  timeoutMs: config.PROVIDER_TIMEOUT_MS
});
const catalogPublicationService = new CatalogPublicationService(
  pool,
  new CatalogProposalApiClient(platformBrowser, rockdbBrowser)
);
const internalMutationToken = config.INTERNAL_MUTATION_TOKEN_FILE
  ? await readRuntimeToken(config.INTERNAL_MUTATION_TOKEN_FILE)
  : undefined;
await registerWorkspaceFacadeHooks(app, {
  platform: platformBrowser,
  database: pool
});
await registerInternalMutationAuthorization(app, internalMutationToken);

await registerTopomareBrowserRoutes(
  app,
  { platform: platformBrowser, rockdb: rockdbBrowser },
  (body, context) => catalogPublicationService.exactReceiptedReplayBody(body, context)
);

await registerDocumentRoutes(app);
const resumableUploads = new ResumableUploadService(pool, config.STORAGE_DIR);
await registerResumableUploadRoutes(app, resumableUploads);
await registerWorkspaceDataRoutes(app);
await registerCandidateRoutes(app);
await registerCatalogPublicationRoutes(
  app,
  catalogPublicationService,
  platformBrowser
);
await registerCodexDecisionRoutes(app);
await registerRuntimeReviewRoutes(app);
await registerParserGapRoutes(app);
await registerAutoPatchRoutes(app);
await registerRuntimeSettingsRoutes(app, internalMutationToken);
await registerTrainingCampaignRoutes(app);
await registerWebSourceRoutes(app);
const monitoringApp = buildMonitoringApp({
  database: pool,
  storageDir: config.STORAGE_DIR
});

function envBoolean(value: string | undefined): boolean {
  return ["1", "true", "yes", "on"].includes(String(value ?? "").toLowerCase());
}

function positiveIntegerEnv(value: string | undefined, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? Math.trunc(parsed) : fallback;
}

let trainingCampaignAutonomyTimer: ReturnType<typeof setInterval> | undefined;
let trainingCampaignAutonomyStartupTimer: ReturnType<typeof setTimeout> | undefined;
let trainingCampaignAutonomyRunning = false;
let abandonedUploadCleanupTimer: ReturnType<typeof setInterval> | undefined;
let abandonedUploadCleanupRunning = false;

async function runTrainingCampaignAutonomy(): Promise<void> {
  if (trainingCampaignAutonomyRunning) {
    return;
  }
  trainingCampaignAutonomyRunning = true;
  try {
    const results = await advanceAutonomousCampaignsOnce();
    if (results.length) {
      app.log.info({ results }, "advanced autonomous training campaigns");
    }
  } catch (error) {
    app.log.error({ err: error }, "autonomous training campaign advancement failed");
  } finally {
    trainingCampaignAutonomyRunning = false;
  }
}

if (!envBoolean(process.env.TRAINING_CAMPAIGN_AUTONOMY_DISABLED)) {
  const intervalMs = positiveIntegerEnv(process.env.TRAINING_CAMPAIGN_AUTONOMY_INTERVAL_SECONDS, 30) * 1000;
  trainingCampaignAutonomyTimer = setInterval(() => {
    void runTrainingCampaignAutonomy();
  }, intervalMs);
  trainingCampaignAutonomyTimer.unref?.();
  trainingCampaignAutonomyStartupTimer = setTimeout(() => {
    void runTrainingCampaignAutonomy();
  }, 1000);
  trainingCampaignAutonomyStartupTimer.unref?.();
}

async function cleanAbandonedUploads(): Promise<void> {
  if (abandonedUploadCleanupRunning) return;
  abandonedUploadCleanupRunning = true;
  try {
    const removed = await cleanupAbandonedDocumentUploads(config.STORAGE_DIR);
    await resumableUploads.cleanupExpired();
    if (removed.length) {
      app.log.info({ removedCount: removed.length }, "removed abandoned upload staging files");
    }
  } catch (error) {
    app.log.error({ err: error }, "abandoned upload staging cleanup failed");
  } finally {
    abandonedUploadCleanupRunning = false;
  }
}

await cleanAbandonedUploads();
abandonedUploadCleanupTimer = setInterval(() => {
  void cleanAbandonedUploads();
}, 60 * 60 * 1_000);
abandonedUploadCleanupTimer.unref?.();

app.addHook("onClose", async () => {
  if (trainingCampaignAutonomyTimer) {
    clearInterval(trainingCampaignAutonomyTimer);
  }
  if (trainingCampaignAutonomyStartupTimer) {
    clearTimeout(trainingCampaignAutonomyStartupTimer);
  }
  if (abandonedUploadCleanupTimer) {
    clearInterval(abandonedUploadCleanupTimer);
  }
});

const shutdown = async () => {
  await monitoringApp.close();
  await app.close();
  await closeDb();
};

process.on("SIGINT", () => {
  shutdown().finally(() => process.exit(0));
});
process.on("SIGTERM", () => {
  shutdown().finally(() => process.exit(0));
});

await monitoringApp.listen({ host: config.MONITORING_HOST, port: config.MONITORING_PORT });
await app.listen({
  host: config.API_HOST,
  port: config.API_PORT
});
