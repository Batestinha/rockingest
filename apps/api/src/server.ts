import multipart from "@fastify/multipart";
import Fastify, { LogController } from "fastify";
import { createPublicKey } from "node:crypto";
import { readFile } from "node:fs/promises";
import { CatalogProposalApiClient, CatalogPublicationService } from "./catalogPublication.js";
import { ROCKINGEST_CANONICAL_ORIGIN, config } from "./config.js";
import { closeDb, pool } from "./db.js";
import { ModelBudgetStore } from "./modelBudgetStore.js";
import { registerInternalMutationAuthorization } from "./internalAuthorization.js";
import {
  ModelCredentialService,
  ModelProxyValidationClient
} from "./modelCredentialService.js";
import { readRuntimeToken } from "./modelProxyConfig.js";
import { buildMonitoringApp } from "./monitoring.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerCatalogPublicationRoutes } from "./routes/catalogPublications.js";
import { registerCodexDecisionRoutes } from "./routes/codexDecisions.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerExtractionRoutes } from "./routes/extraction.js";
import { registerLlmUsageRoutes } from "./routes/llmUsage.js";
import {
  registerModelAdministrationRoutes,
  registerModelCredentialCommissioningRoute
} from "./routes/modelAdministration.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import { advanceAutonomousCampaignsOnce, registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";
import { registerWebSourceRoutes } from "./routes/webSources.js";
import { TopomareBrowserUpstream } from "./topomareBrowser.js";

const app = Fastify({
  logger: true,
  // Provider credentials are accepted only by one narrow administration
  // route. Fastify request bodies must never be emitted by access logging.
  logController: new LogController({ disableRequestLogging: true })
});

await app.register(multipart, {
  limits: {
    fileSize: 250 * 1024 * 1024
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
await registerInternalMutationAuthorization(app, internalMutationToken);
let modelCredentialService: ModelCredentialService | undefined;
if (config.MODEL_CREDENTIAL_PUBLIC_KEY_FILE && config.MODEL_PROXY_CONTROL_TOKEN_FILE) {
  const [modelCredentialPublicKeyBytes, modelProxyControlToken] = await Promise.all([
    readFile(config.MODEL_CREDENTIAL_PUBLIC_KEY_FILE),
    readRuntimeToken(config.MODEL_PROXY_CONTROL_TOKEN_FILE)
  ]);
  const modelCredentialPublicKey = createPublicKey(modelCredentialPublicKeyBytes);
  modelCredentialPublicKeyBytes.fill(0);
  if (modelCredentialPublicKey.asymmetricKeyType !== "x25519") {
    throw new Error("The model credential public key is not X25519.");
  }
  modelCredentialService = new ModelCredentialService(
    pool,
    modelCredentialPublicKey,
    new ModelProxyValidationClient(config.MODEL_PROXY_INTERNAL_ORIGIN, modelProxyControlToken)
  );
}
const modelBudgetStore = new ModelBudgetStore(pool);

await registerTopomareBrowserRoutes(
  app,
  { platform: platformBrowser, rockdb: rockdbBrowser },
  (body, context) => catalogPublicationService.exactReceiptedReplayBody(body, context)
);

await registerDocumentRoutes(app);
await registerCandidateRoutes(app);
await registerCatalogPublicationRoutes(
  app,
  catalogPublicationService,
  platformBrowser
);
await registerCodexDecisionRoutes(app);
await registerExtractionRoutes(app, internalMutationToken);
await registerRuntimeReviewRoutes(app);
await registerParserGapRoutes(app);
await registerAutoPatchRoutes(app);
await registerRuntimeSettingsRoutes(app, internalMutationToken);
await registerLlmUsageRoutes(app);
await registerTrainingCampaignRoutes(app);
await registerWebSourceRoutes(app);
if (modelCredentialService) {
  await registerModelAdministrationRoutes(app, {
    platform: platformBrowser,
    credentials: modelCredentialService,
    budget: modelBudgetStore
  });
}
const modelCommissioningApp = modelCredentialService
  ? Fastify({
      logger: true,
      logController: new LogController({ disableRequestLogging: true })
    })
  : undefined;
if (modelCommissioningApp && modelCredentialService) {
  await registerInternalMutationAuthorization(modelCommissioningApp, internalMutationToken);
  await registerModelCredentialCommissioningRoute(modelCommissioningApp, {
    credentials: modelCredentialService,
    ...(internalMutationToken === undefined ? {} : { internalMutationToken })
  });
}
const monitoringApp = buildMonitoringApp({
  database: pool,
  storageDir: config.STORAGE_DIR,
  modelProxyOrigin: config.MODEL_PROXY_INTERNAL_ORIGIN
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
  await modelCommissioningApp?.close();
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
await modelCommissioningApp?.listen({ host: "127.0.0.1", port: 4103 });
await app.listen({
  host: config.API_HOST,
  port: config.API_PORT
});
