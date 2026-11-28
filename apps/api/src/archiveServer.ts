import {NativeArchiveBrowser,nativeArchiveUrl} from './nativeArchive.js';
import multipart from "@fastify/multipart";
import Fastify, { LogController } from "fastify";
import { CatalogProposalApiClient, CatalogPublicationService } from "./catalogPublication.js";
import { ROCKINGEST_CANONICAL_ORIGIN, config } from "./config.js";
import { closeDb, pool } from "./db.js";
import { MAX_UPLOAD_BYTES } from "./documentUpload.js";
import { ResumableUploadService } from "./resumableUploadService.js";
import { registerResumableUploadRoutes } from "./routes/resumableUploads.js";
import { registerReconciliationRoutes } from "./routes/reconciliation.js";
import { registerEvidenceImageRoutes } from "./routes/evidenceImages.js";
import { registerPlaceEvidenceRoutes } from "./routes/placeEvidence.js";
import { SubjectCatalogClient } from "./subjectCatalogClient.js";
import { SubjectPublicationService } from "./subjectPublicationService.js";
import { SourceAssetAttestationService } from "./sourceAssetAttestation.js";
import { RockingestCatalogProvider } from "./rockingestCatalogProvider.js";
import { registerSubjectPublicationRoutes } from "./routes/subjectPublications.js";
import { buildCatalogProviderTlsApp, CATALOG_PROVIDER_TLS_PORT } from "./catalogProviderTls.js";
import { registerInternalMutationAuthorization } from "./internalAuthorization.js";
import { readRuntimeToken } from "./runtimeSecret.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerCatalogPublicationRoutes } from "./routes/catalogPublications.js";
import { registerCodexDecisionRoutes } from "./routes/codexDecisions.js";
import { registerCodexAuthSessionRoutes } from "./routes/codexAuthSessions.js";
import { registerDocumentWorkflowRoutes } from "./routes/documentWorkflow.js";
import { registerSourceQueueRoutes } from "./routes/sourceQueue.js";
import { registerProcessingRoutes } from "./routes/processing.js";
import {registerFactRoutes} from './routes/facts.js';
import {approvedDeliveryProof} from './approvedDelivery.js';
import { registerCaptureRoutes } from "./routes/captures.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import { registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";
import { registerWebSourceRoutes } from "./routes/webSources.js";
import { registerWorkspaceDataRoutes, workspaceReadinessCache } from "./routes/workspaceData.js";
import { TopomareBrowserUpstream } from "./topomareBrowser.js";
import {
  registerWorkspaceFacadeHooks,
  workspaceFacadeRewriteUrl
} from "./workspaceFacade.js";

const rejectedReads=new WeakSet<object>();
const app = Fastify({
  logger: true,
  // Browser mutations may contain evidence annotations. Request bodies must
  // never be emitted by access logging.
  logController: new LogController({ disableRequestLogging: true }),
  rewriteUrl: request=>{
    if(nativeArchiveUrl(request))return workspaceFacadeRewriteUrl(request);
    rejectedReads.add(request);
    return '/archive-route-unavailable';
  }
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

app.get("/health", async () => {
  await pool.query('SELECT 1');
  return { ok: true, workspace: 'archive', readOnly: true };
});
app.addHook('onRequest', async (request, reply) => {
  const path = (request.raw.url ?? '').split('?')[0]!;
  reply.header('x-rockingest-workspace', 'archive');
  if(rejectedReads.has(request.raw))return reply.code(404).send({error:'archive_route_unavailable'});
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method)
      && !['/api/v1/auth/logout', '/api/v1/auth/logout/workspace'].includes(path)) {
    return reply.code(423).send({ error: 'workspace_archived',
      message: 'This workspace is a read-only archive. The replacement workspace is being prepared.' });
  }
});

const platformBrowser = new NativeArchiveBrowser({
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

const shutdown = async () => {
  await catalogProviderApp?.close();
  await app.close();
  await closeDb();
};
process.on('SIGINT', () => { void shutdown().finally(() => process.exit(0)); });
process.on('SIGTERM', () => { void shutdown().finally(() => process.exit(0)); });
await catalogProviderApp?.listen({ host: config.API_HOST, port: CATALOG_PROVIDER_TLS_PORT });
await app.listen({ host: config.API_HOST, port: config.API_PORT });
