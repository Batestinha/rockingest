import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { config } from "../config.js";
import { pool } from "../db.js";
import { detectUploadMediaType } from "../documentUpload.js";
import { openStorageFileInsideRoot } from "./documents.js";
import { evidenceActor, evidenceHandler } from "./reconciliation.js";

export async function registerEvidenceImageRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/internal/evidence/source-pages", evidenceHandler(async (request) => {
    evidenceActor(request);
    const { sourceDocumentId, limit, offset } = z.object({ sourceDocumentId: z.string().uuid(), limit: z.coerce.number().int().min(1).max(100).default(50), offset: z.coerce.number().int().nonnegative().default(0) }).strict().parse(request.query);
    const result = await pool.query(`SELECT p.id,p.page_number AS "pageNumber",p.width,p.height,p.ingestion_run_id AS "ingestionRunId"
      FROM source_pages p WHERE p.source_document_id=$1 AND p.image_storage_path IS NOT NULL
      AND p.ingestion_run_id=(SELECT id FROM ingestion_runs WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1)
      ORDER BY p.page_number,p.id LIMIT $2 OFFSET $3`, [sourceDocumentId, limit, offset]);
    return { pages: result.rows, limit, offset };
  }));
  app.get("/api/internal/evidence/assets", evidenceHandler(async (request) => {
    evidenceActor(request);
    const { sourceDocumentId, limit, offset } = z.object({ sourceDocumentId: z.string().uuid(), limit: z.coerce.number().int().min(1).max(100).default(50), offset: z.coerce.number().int().nonnegative().default(0) }).strict().parse(request.query);
    const result = await pool.query(`SELECT a.id,a.asset_type AS "assetType",a.media_type AS "mimeType",
      e.id AS "evidenceId",e.source_document_id AS "sourceDocumentId",e.source_page_id AS "sourcePageId",
      e.sha256,e.byte_size::float8 AS "byteSize",e.width,e.height,e.orientation_degrees AS "orientationDegrees",
      e.source_to_crop AS "sourceToCrop",e.source_locator AS "sourceLocator",e.created_at AS "createdAt"
      FROM source_assets a JOIN source_asset_evidence e ON e.source_asset_id=a.id
      WHERE e.source_document_id=$1 ORDER BY e.created_at DESC,e.id LIMIT $2 OFFSET $3`, [sourceDocumentId, limit, offset]);
    return { assets: result.rows, limit, offset };
  }));
  app.get("/api/internal/evidence/assets/:id/image", evidenceHandler(async (request, reply) => {
    evidenceActor(request);
    const { id } = z.object({ id: z.string().uuid() }).parse(request.params);
    const result = await pool.query<{ storage_path: string; media_type: string }>("SELECT storage_path,media_type FROM source_assets WHERE id=$1", [id]);
    if (!result.rows[0]) return reply.code(404).send({ error: "asset_not_found" });
    let handle;
    try { handle = await openStorageFileInsideRoot(config.STORAGE_DIR, result.rows[0].storage_path); }
    catch { return reply.code(404).send({ error: "asset_unavailable" }); }
    try {
      const metadata = await handle.stat();
      if (metadata.size > 64 * 1024 * 1024 || metadata.size <= 0) return reply.code(413).send({ error: "asset_size_limit" });
      const header = Buffer.alloc(16);
      const { bytesRead } = await handle.read(header, 0, header.length, 0);
      const mediaType = detectUploadMediaType(header.subarray(0, bytesRead));
      if (!["image/png", "image/jpeg", "image/webp"].includes(mediaType ?? "") || mediaType !== result.rows[0].media_type) {
        return reply.code(415).send({ error: "invalid_asset_format" });
      }
      reply.header("cache-control", "no-store").header("cross-origin-resource-policy", "same-origin")
        .header("x-content-type-options", "nosniff").type(mediaType!);
      const stream = handle.createReadStream({ start: 0, autoClose: true });
      handle = undefined;
      return reply.send(stream);
    } finally { await handle?.close(); }
  }));
}
