import { timingSafeEqual } from "node:crypto";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { evidenceActor, evidenceHandler, evidenceId, EvidencePaginationSchema } from "./reconciliation.js";
import type { SubjectPublicationService } from "../subjectPublicationService.js";
import type { SourceAssetAttestationService } from "../sourceAssetAttestation.js";
import type { RockingestCatalogProvider } from "../rockingestCatalogProvider.js";
import type { TopomareBrowserUpstream } from "../topomareBrowser.js";
import { EvidenceReviewError } from "../evidenceReviewStore.js";

/** The workspace facade must register these routes with the documented read/review/submit permissions. */
export async function registerSubjectPublicationRoutes(app: FastifyInstance, service: SubjectPublicationService,
  upstream: TopomareBrowserUpstream, assets: SourceAssetAttestationService): Promise<void> {
  const prefix = "/api/internal/evidence";
  app.get(`${prefix}/catalog-capabilities`, evidenceHandler(async request => {
    evidenceActor(request); return service.capabilities(upstream.context(request.headers));
  }));
  app.get(`${prefix}/subjects/:id/catalog-accepted-targets`, evidenceHandler(async (request, reply) => {
    reply.header("cache-control", "no-store");
    evidenceActor(request); z.object({}).strict().parse(request.query);
    return service.acceptedTargets(evidenceId(request), upstream.context(request.headers));
  }));
  app.get(`${prefix}/subjects/:id/publications`, evidenceHandler(async request => {
    evidenceActor(request); const { limit, offset } = EvidencePaginationSchema.parse(request.query);
    return service.history(evidenceId(request), limit, offset);
  }));
  app.get(`${prefix}/subjects/:id/publications/:snapshotId`, evidenceHandler(async request => {
    evidenceActor(request);
    const params = z.object({ id: z.string().uuid(), snapshotId: z.string().uuid() }).strict().parse(request.params);
    return service.snapshot(params.id, params.snapshotId);
  }));
  app.post(`${prefix}/subjects/:id/publication-preview`, { bodyLimit: 2 * 1024 * 1024 }, evidenceHandler(async request => {
    const actor = evidenceActor(request); return service.preview(evidenceId(request), request.body, upstream.context(request.headers), actor.topomareUserId);
  }));
  app.post(`${prefix}/subjects/:id/publications`, { bodyLimit: 2 * 1024 * 1024 }, evidenceHandler(async request => {
    const actor = evidenceActor(request); return service.submit(evidenceId(request), request.body, upstream.context(request.headers), actor.topomareUserId);
  }));
  app.post(`${prefix}/assets/:id/attest`, evidenceHandler(async request => {
    evidenceActor(request); z.object({}).strict().parse(request.body); return assets.attest(evidenceId(request));
  }));
  app.post(`${prefix}/source-pages/:id/crops`, evidenceHandler(async request => {
    evidenceActor(request); return assets.crop(evidenceId(request), request.body);
  }));
}
/** Private fixed paths only. Distinct credentials cannot authorize fact submission, review or Final Stamp. */
export async function registerRockingestCatalogProviderRoutes(app: FastifyInstance, provider: Pick<RockingestCatalogProvider, "evidence" | "source">,
  credentials: { evidenceToken: string; sourceToken: string }): Promise<void> {
  for (const token of Object.values(credentials)) if (!/^[A-Za-z0-9._~-]{32,512}$/.test(token)) throw new Error("Catalog provider credentials must be nonempty bounded machine tokens");
  if (credentials.evidenceToken === credentials.sourceToken) throw new Error("Evidence and byte-provider credentials must be distinct");
  let sendingSource = false;
  const auth = (header: string | undefined, cookie: string | undefined, token: string) => {
    const supplied = Buffer.from(header ?? ""), expected = Buffer.from(`Bearer ${token}`);
    if (cookie || supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) throw new EvidenceReviewError(401, "provider_authentication_required", "This private provider requires its dedicated machine credential");
  };
  app.post("/internal/v1/catalog-evidence/:proposalId", { bodyLimit: 64 * 1024 }, evidenceHandler(async request => {
    auth(request.headers.authorization, request.headers.cookie, credentials.evidenceToken);
    return provider.evidence(z.object({ proposalId: z.string().uuid() }).parse(request.params).proposalId, request.body);
  }));
  app.post("/internal/v1/catalog-source", { bodyLimit: 64 * 1024 }, async (request, reply) => {
    reply.header("cache-control", "no-store");
    let release: (() => void) | undefined;
    try {
      auth(request.headers.authorization, request.headers.cookie, credentials.sourceToken);
      if (sendingSource) throw new EvidenceReviewError(429, "source_provider_busy", "The bounded byte provider is occupied; retry this transfer");
      sendingSource = true;
      let released = false;
      release = () => { if (!released) { sendingSource = false; released = true; } };
      reply.raw.once("finish", release).once("close", release);
      const result = await provider.source(request.body);
      return reply.type(result.receipt.mimeType).header("content-length", result.bytes.length)
        .header("x-content-type-options", "nosniff").header("cross-origin-resource-policy", "same-origin")
        .header("x-topomare-rockingest-source-receipt", Buffer.from(JSON.stringify(result.receipt)).toString("base64url")).send(result.bytes);
    } catch (error) {
      release?.();
      if (error instanceof EvidenceReviewError) return reply.code(error.statusCode).send({ error: error.code, message: error.message });
      if (error instanceof z.ZodError) return reply.code(400).send({ error: "invalid_source_request", message: "Source request does not match the strict provider contract" });
      throw error;
    }
  });
}
