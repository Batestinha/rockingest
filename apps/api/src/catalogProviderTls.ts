import { createPrivateKey, X509Certificate } from "node:crypto";
import Fastify, { LogController } from "fastify";
import type { RockingestCatalogProvider } from "./rockingestCatalogProvider.js";
import { registerRockingestCatalogProviderRoutes } from "./routes/subjectPublications.js";
import { readPrivateRuntimeFile } from "./runtimeSecret.js";
import {timingSafeEqual} from 'node:crypto';
import {EvidenceReviewError} from './evidenceReviewStore.js';

export const CATALOG_PROVIDER_TLS_HOSTNAME = "rockingest-provider";
export const CATALOG_PROVIDER_TLS_PORT = 4103;

export async function buildCatalogProviderTlsApp(options: {
  certificateFile: string; keyFile: string;
  credentials: { evidenceToken: string; sourceToken: string };
  provider: Pick<RockingestCatalogProvider, "evidence" | "source">;
  approvedProof?:(raw:unknown)=>Promise<unknown>;
  climbProof?:(raw:unknown)=>Promise<unknown>;
}) {
  const certificateBytes = await readPrivateRuntimeFile(options.certificateFile, 32 * 1024);
  const keyBytes = await readPrivateRuntimeFile(options.keyFile, 16 * 1024);
  try {
    const certificate = new X509Certificate(certificateBytes);
    const key = createPrivateKey(keyBytes);
    const now = Date.now();
    const validFrom = Date.parse(certificate.validFrom), validTo = Date.parse(certificate.validTo);
    if (certificate.ca || !certificate.checkPrivateKey(key)
      || !certificate.checkHost(CATALOG_PROVIDER_TLS_HOSTNAME, { wildcards: false })
      || !Number.isFinite(validFrom) || !Number.isFinite(validTo) || validFrom > now || validTo <= now) {
      throw new Error("Private Catalog TLS certificate, key, hostname, or validity is invalid");
    }
    const app = Fastify({
      https: { cert: certificateBytes, key: keyBytes, minVersion: "TLSv1.2" },
      logger: { redact: ["req.headers.authorization", "req.headers.cookie"] },
      logController: new LogController({ disableRequestLogging: true }),
      bodyLimit: 64 * 1024, requestTimeout: 120_000, connectionTimeout: 30_000,
      keepAliveTimeout: 5_000, maxRequestsPerSocket: 100
    });
    // This listener has no browser, review, mutation, or commissioning routes.
    await registerRockingestCatalogProviderRoutes(app, options.provider, options.credentials);
    if(options.approvedProof)for(const version of [1,2])app.post(`/internal/v${version}/approval-seal`,async(request,reply)=>{
      reply.header('cache-control','no-store');
      const supplied=Buffer.from(request.headers.authorization??''),expected=Buffer.from(`Bearer ${options.credentials.evidenceToken}`);
      if(request.headers.cookie||supplied.length!==expected.length||!timingSafeEqual(supplied,expected))
        return reply.code(401).send({error:'provider_authentication_required'});
      const body=request.body as {schemaVersion?:unknown;contract?:unknown}|null;
      if(!body||body.schemaVersion!==version||body.contract!==`rockingest.approval-seal.request.v${version}`)
        return reply.code(400).send({error:'approval_seal_version_mismatch'});
      try{return await options.approvedProof!(request.body);}catch(error){
        if(error instanceof EvidenceReviewError)return reply.code(error.statusCode).send({error:error.code});throw error;}
    });
    if(options.climbProof)app.post('/internal/v1/climb-seal',async(request,reply)=>{
      reply.header('cache-control','no-store');
      const supplied=Buffer.from(request.headers.authorization??''),expected=Buffer.from(`Bearer ${options.credentials.evidenceToken}`);
      if(request.headers.cookie||supplied.length!==expected.length||!timingSafeEqual(supplied,expected))
        return reply.code(401).send({error:'provider_authentication_required'});
      try{return await options.climbProof!(request.body);}catch(error){
        if(error instanceof EvidenceReviewError)return reply.code(error.statusCode).send({error:error.code});throw error;}
    });
    return app;
  } finally { keyBytes.fill(0); certificateBytes.fill(0); }
}
