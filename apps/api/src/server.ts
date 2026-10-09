import { startActivityProvider } from "./activity-provider-runtime.js";
import { readRockingestActivity } from "./activity-provider.js";
import {adoptLegacyFactFeedbackOnce} from './adoptFactFeedback.js';
import multipart from "@fastify/multipart";
import Fastify, { LogController } from "fastify";
import { CatalogProposalApiClient, CatalogPublicationService } from "./catalogPublication.js";
import { ROCKINGEST_CANONICAL_ORIGIN, config } from "./config.js";
import { closeDb, pool } from "./db.js";
import { cleanupAbandonedDocumentUploads, MAX_UPLOAD_BYTES } from "./documentUpload.js";
import { ResumableUploadService } from "./resumableUploadService.js";
import { registerResumableUploadRoutes } from "./routes/resumableUploads.js";
import { registerReconciliationRoutes } from "./routes/reconciliation.js";
import { registerEvidenceImageRoutes } from "./routes/evidenceImages.js";
import { registerPlaceEvidenceRoutes } from "./routes/placeEvidence.js";
import { advanceReconciliationOnce } from "./reconciliationCoordinator.js";
import { SubjectCatalogClient } from "./subjectCatalogClient.js";
import { SubjectPublicationService } from "./subjectPublicationService.js";
import { SourceAssetAttestationService } from "./sourceAssetAttestation.js";
import { RockingestCatalogProvider } from "./rockingestCatalogProvider.js";
import { registerSubjectPublicationRoutes } from "./routes/subjectPublications.js";
import { buildCatalogProviderTlsApp, CATALOG_PROVIDER_TLS_PORT } from "./catalogProviderTls.js";
import { registerInternalMutationAuthorization } from "./internalAuthorization.js";
import { readRuntimeToken } from "./runtimeSecret.js";
import { transferPreparedSourcesOnce } from "./sourceCopyTransfer.js";
import { advanceSourcePurgeOnce } from "./sourcePurge.js";
import { advanceParserPatchReextractionOnce } from "./sourceParserReextraction.js";
import { buildMonitoringApp } from "./monitoring.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerCatalogPublicationRoutes } from "./routes/catalogPublications.js";
import { registerCodexDecisionRoutes } from "./routes/codexDecisions.js";
import { registerCodexAuthSessionRoutes } from "./routes/codexAuthSessions.js";
import { registerDocumentWorkflowRoutes } from "./routes/documentWorkflow.js";
import {advanceTopoJobsOnce,enqueueUnattendedTopoOnce} from './topoRecordStore.js';
import { registerSourceQueueRoutes } from "./routes/sourceQueue.js";
import { registerProcessingRoutes } from "./routes/processing.js";
import {registerFactRoutes} from './routes/facts.js';
import {deliverApprovedFactsOnce,approvedDeliveryProof} from './approvedDelivery.js';
import { registerCaptureRoutes } from "./routes/captures.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import { advanceAutonomousCampaignsOnce, registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";
import { registerWebSourceRoutes } from "./routes/webSources.js";
import { registerWorkspaceDataRoutes, workspaceReadinessCache } from "./routes/workspaceData.js";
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
  database: pool,
  invalidateEvidenceReadiness: () => workspaceReadinessCache.invalidate()
});
await registerInternalMutationAuthorization(app, internalMutationToken);

await registerTopomareBrowserRoutes(
  app,
  { platform: platformBrowser, rockdb: rockdbBrowser },
  (body, context) => catalogPublicationService.exactReceiptedReplayBody(body, context)
);

await registerDocumentRoutes(app);
await registerCaptureRoutes(app, platformBrowser);
const resumableUploads = new ResumableUploadService(pool, config.STORAGE_DIR);
await registerResumableUploadRoutes(app, resumableUploads, platformBrowser);
await registerReconciliationRoutes(app);
await registerEvidenceImageRoutes(app);
await registerPlaceEvidenceRoutes(app);
const subjectCatalogClient=new SubjectCatalogClient(platformBrowser, rockdbBrowser);
const subjectPublicationService = new SubjectPublicationService(pool, subjectCatalogClient);
await registerDocumentWorkflowRoutes(app, catalogPublicationService, subjectPublicationService, platformBrowser);
await registerSourceQueueRoutes(app, platformBrowser,subjectCatalogClient);
await registerProcessingRoutes(app,platformBrowser);
await registerFactRoutes(app,platformBrowser);
await registerSubjectPublicationRoutes(app,
  subjectPublicationService,
  platformBrowser, new SourceAssetAttestationService(pool, config.STORAGE_DIR));
let catalogProviderApp: Awaited<ReturnType<typeof buildCatalogProviderTlsApp>> | undefined;
if (config.CATALOG_EVIDENCE_TOKEN_FILE && config.CATALOG_SOURCE_TOKEN_FILE && config.CATALOG_PROVIDER_TLS_CERT_FILE && config.CATALOG_PROVIDER_TLS_KEY_FILE) {
  const evidenceToken = await readRuntimeToken(config.CATALOG_EVIDENCE_TOKEN_FILE);
  const sourceToken = await readRuntimeToken(config.CATALOG_SOURCE_TOKEN_FILE);
  if (evidenceToken === internalMutationToken || sourceToken === internalMutationToken) {
    throw new Error("Catalog provider credentials must be distinct from the internal mutation credential");
  }
  catalogProviderApp = await buildCatalogProviderTlsApp({
    certificateFile: config.CATALOG_PROVIDER_TLS_CERT_FILE, keyFile: config.CATALOG_PROVIDER_TLS_KEY_FILE,
    provider: new RockingestCatalogProvider(pool, config.STORAGE_DIR), credentials: { evidenceToken, sourceToken },
    approvedProof:raw=>approvedDeliveryProof(pool,raw)
  });
}
await registerWorkspaceDataRoutes(app);
await registerCandidateRoutes(app);
await registerCatalogPublicationRoutes(
  app,
  catalogPublicationService,
  platformBrowser
);
await registerCodexDecisionRoutes(app);
await registerCodexAuthSessionRoutes(app);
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
let reconciliationRunning = false;
let reconciliationClosing = false;
let sourceCopyTimer: ReturnType<typeof setInterval> | undefined;
let sourcePurgeTimer: ReturnType<typeof setInterval> | undefined;
let parserReextractionTimer: ReturnType<typeof setInterval> | undefined;
let topoJobTimer: ReturnType<typeof setInterval> | undefined;
let topoJobAdvancing=false;
async function runReconciliation(): Promise<void> {
  if (reconciliationRunning || reconciliationClosing) return;
  reconciliationRunning = true;
  try {
    const result = await advanceReconciliationOnce(pool);
    if (result.status === "reconciled" || result.status === "blocked" || result.status === "shadow_evaluated") workspaceReadinessCache.invalidate();
    if (result.status === "blocked") app.log.warn({ ingestionRunId: result.ingestionRunId, code: result.code }, "source reconciliation requires attention");
  } catch (error) {
    app.log.error({ err: error }, "source reconciliation step failed");
  } finally { reconciliationRunning = false; }
}
const reconciliationTimer = setInterval(() => { void runReconciliation(); }, 5_000);
reconciliationTimer.unref();
let approvedDeliveryRunning=false;
const approvedDeliveryTimer=setInterval(()=>{
  if(approvedDeliveryRunning||reconciliationClosing)return;
  approvedDeliveryRunning=true;
  void deliverApprovedFactsOnce(pool).catch(error=>app.log.error({err:error},'approved delivery failed'))
    .finally(()=>{approvedDeliveryRunning=false;});
},10000);
approvedDeliveryTimer.unref();
if(config.TOPO_RECORD_PIPELINE_ENABLED==='true') {
  topoJobTimer=setInterval(()=>{
    if(topoJobAdvancing)return;
    topoJobAdvancing=true;
    void enqueueUnattendedTopoOnce(pool).then(()=>advanceTopoJobsOnce(pool)).catch(error=>app.log.error({err:error},'topo record finalization failed'))
      .finally(()=>{topoJobAdvancing=false;});
  },5000);
  topoJobTimer.unref();
}
if(config.ROCKDB_SOURCE_COPY_ORIGIN){
  const copy=()=>void transferPreparedSourcesOnce().catch(error=>app.log.error({err:error},"prepared source transfer failed"));
  sourceCopyTimer=setInterval(copy,10_000);sourceCopyTimer.unref();copy();
}
{
  const purge=()=>void advanceSourcePurgeOnce(envBoolean(process.env.SOURCE_AUTOMATIC_PURGE_ENABLED))
    .catch(error=>app.log.error({err:error},"source purge step failed"));
  sourcePurgeTimer=setInterval(purge,15_000);sourcePurgeTimer.unref();purge();
  const reextract=()=>void adoptLegacyFactFeedbackOnce().then(()=>advanceParserPatchReextractionOnce())
    .catch(error=>app.log.error({err:error},"deployed parser patch reextraction failed"));
  parserReextractionTimer=setInterval(reextract,20_000);parserReextractionTimer.unref();reextract();
}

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
  reconciliationClosing = true;
  clearInterval(approvedDeliveryTimer);
  clearInterval(reconciliationTimer);
  if(sourceCopyTimer)clearInterval(sourceCopyTimer);
  if(sourcePurgeTimer)clearInterval(sourcePurgeTimer);
  if(parserReextractionTimer)clearInterval(parserReextractionTimer);
  if(topoJobTimer)clearInterval(topoJobTimer);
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
  await catalogProviderApp?.close();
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

await catalogProviderApp?.listen({ host: config.API_HOST, port: CATALOG_PROVIDER_TLS_PORT });
await monitoringApp.listen({ host: config.MONITORING_HOST, port: config.MONITORING_PORT });
const activityProvider = await startActivityProvider(query => readRockingestActivity(pool, query));
app.addHook("onClose", async () => { await activityProvider?.close(); });
await app.listen({
  host: config.API_HOST,
  port: config.API_PORT
});
