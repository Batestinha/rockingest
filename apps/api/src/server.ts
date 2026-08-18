import multipart from "@fastify/multipart";
import Fastify from "fastify";
import { CatalogProposalApiClient, CatalogPublicationService } from "./catalogPublication.js";
import { CLIMBING_INGEST_CANONICAL_ORIGIN, config } from "./config.js";
import { closeDb, pool } from "./db.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerCatalogPublicationRoutes } from "./routes/catalogPublications.js";
import { registerCodexDecisionRoutes } from "./routes/codexDecisions.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerExtractionRoutes } from "./routes/extraction.js";
import { registerLlmUsageRoutes } from "./routes/llmUsage.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTailscaleRoutes } from "./routes/tailscale.js";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import { advanceAutonomousCampaignsOnce, registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";
import { registerWebSourceRoutes } from "./routes/webSources.js";
import { TopomareBrowserUpstream } from "./topomareBrowser.js";

const app = Fastify({
  logger: true
});

await app.register(multipart, {
  limits: {
    fileSize: 250 * 1024 * 1024
  }
});

app.get("/health", async () => ({ ok: true }));

const topomareBrowser = new TopomareBrowserUpstream({
  origin: config.TOPOMARE_API_ORIGIN,
  browserOrigins: [
    CLIMBING_INGEST_CANONICAL_ORIGIN,
    config.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN
  ],
  timeoutMs: config.TOPOMARE_API_TIMEOUT_MS
});
const catalogPublicationService = new CatalogPublicationService(
  pool,
  new CatalogProposalApiClient(topomareBrowser)
);

await registerTopomareBrowserRoutes(
  app,
  topomareBrowser,
  (body, context) => catalogPublicationService.exactReceiptedReplayBody(body, context)
);

await registerDocumentRoutes(app);
await registerCandidateRoutes(app);
await registerCatalogPublicationRoutes(
  app,
  catalogPublicationService,
  topomareBrowser
);
await registerCodexDecisionRoutes(app);
await registerExtractionRoutes(app);
await registerRuntimeReviewRoutes(app);
await registerParserGapRoutes(app);
await registerAutoPatchRoutes(app);
await registerRuntimeSettingsRoutes(app);
await registerLlmUsageRoutes(app);
await registerTailscaleRoutes(app);
await registerTrainingCampaignRoutes(app);
await registerWebSourceRoutes(app);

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

app.addHook("onClose", async () => {
  if (trainingCampaignAutonomyTimer) {
    clearInterval(trainingCampaignAutonomyTimer);
  }
  if (trainingCampaignAutonomyStartupTimer) {
    clearTimeout(trainingCampaignAutonomyStartupTimer);
  }
});

const shutdown = async () => {
  await app.close();
  await closeDb();
};

process.on("SIGINT", () => {
  shutdown().finally(() => process.exit(0));
});
process.on("SIGTERM", () => {
  shutdown().finally(() => process.exit(0));
});

await app.listen({
  host: config.API_HOST,
  port: config.API_PORT
});
