import { constants } from "node:fs";
import { open, realpath } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import path from "node:path";
import type { FastifyInstance, FastifyReply } from "fastify";
import { z } from "zod";
import { config } from "../config.js";
import { pool } from "../db.js";
import { documentOriginalAvailable } from "../documentDeletion.js";
import {
  discardStagedDocumentUpload,
  DocumentUploadError,
  normalizeMultipartUploadError,
  publishStagedDocumentUpload,
  stageDocumentUpload
} from "../documentUpload.js";

const DocumentParamsSchema = z.object({ id: z.string().uuid() });

export type DocumentQueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

export interface ImmutableUploadedDocumentInput {
  originalFilename: string;
  mediaType: string;
  sha256: string;
  storagePath: string;
  sizeBytes: number;
}

export type ExistingUploadDecision =
  | { kind: "reuse" }
  | { kind: "conflict"; code: "SOURCE_SHA_KIND_CONFLICT" | "SOURCE_ORIGINAL_DELETED"; message: string };


function imageContentType(storagePath: string): string {
  switch (path.extname(storagePath).toLowerCase()) {
    case ".jpg":
    case ".jpeg":
      return "image/jpeg";
    case ".webp":
      return "image/webp";
    case ".png":
      return "image/png";
    default:
      return "application/octet-stream";
  }
}

export async function openStorageFileInsideRoot(storageRoot: string, storagePath: string): Promise<FileHandle> {
  const canonicalRoot = await realpath(storageRoot);
  const handle = await open(storagePath, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const [canonicalOpenedPath, openedStat] = await Promise.all([
      realpath(`/proc/self/fd/${handle.fd}`),
      handle.stat()
    ]);
    const relativePath = path.relative(canonicalRoot, canonicalOpenedPath);
    if (
      !openedStat.isFile()
      || relativePath === ""
      || relativePath.startsWith(`..${path.sep}`)
      || relativePath === ".."
      || path.isAbsolute(relativePath)
    ) {
      throw new Error("Storage file resolved outside its canonical root.");
    }
    return handle;
  } catch (error) {
    await handle.close().catch(() => undefined);
    throw error;
  }
}

export async function sendSourcePageImage(
  client: DocumentQueryClient,
  storageRoot: string,
  sourcePageId: string,
  reply: FastifyReply
): Promise<FastifyReply> {
  const result = await client.query(
    `
      SELECT image_storage_path AS "imageStoragePath"
      FROM source_pages
      WHERE id = $1
    `,
    [sourcePageId]
  );
  if (!result.rowCount) {
    return reply.code(404).send({ error: "Source page not found." });
  }
  const imageStoragePath = result.rows[0]?.imageStoragePath as string | null | undefined;
  if (!imageStoragePath) {
    return reply.code(404).send({ error: "Source page has no image." });
  }
  let handle: FileHandle;
  try {
    handle = await openStorageFileInsideRoot(storageRoot, imageStoragePath);
  } catch {
    return reply.code(404).send({ error: "Source page image is unavailable." });
  }
  return reply
    .header("cache-control", "no-store")
    .header("cross-origin-resource-policy", "same-origin")
    .header("x-content-type-options", "nosniff")
    .type(imageContentType(imageStoragePath))
    .send(handle.createReadStream({ autoClose: true }));
}

function uploadedDocumentSelection(alias: string): string {
  return `
    ${alias}.id,
    ${alias}.original_filename AS "originalFilename",
    ${alias}.media_type AS "mediaType",
    ${alias}.sha256,
    ${alias}.source_rights AS "sourceRights",
    ${alias}.source_kind AS "sourceKind",
    ${alias}.captured_at AS "capturedAt",
    ${alias}.status,
    ${alias}.metadata,
    (${alias}.metadata->>'originalDeletedAt') AS "originalDeletedAt",
    (NOT (${alias}.metadata ? 'originalDeletedAt')) AS "originalAvailable",
    ${alias}.created_at AS "createdAt",
    ${alias}.updated_at AS "updatedAt"
  `;
}

export async function insertImmutableUploadedDocument(
  client: DocumentQueryClient,
  input: ImmutableUploadedDocumentInput
): Promise<{ document: Record<string, unknown>; created: boolean }> {
  const inserted = await client.query(
    `
      INSERT INTO source_documents (
        original_filename,
        media_type,
        sha256,
        storage_path,
        source_rights,
        status,
        source_kind,
        metadata
      )
      VALUES ($1, $2, $3, $4, 'personal_use', 'queued', 'file_upload', $5)
      ON CONFLICT (sha256) WHERE source_kind = 'file_upload' DO NOTHING
      RETURNING ${uploadedDocumentSelection("source_documents")}
    `,
    [
      input.originalFilename,
      input.mediaType,
      input.sha256,
      input.storagePath,
      { sizeBytes: input.sizeBytes }
    ]
  );
  const created = inserted.rows[0];
  if (created) {
    return { document: created, created: true };
  }

  // A separate SELECT deliberately follows ON CONFLICT DO NOTHING. Under
  // READ COMMITTED this sees a concurrently inserted row after its unique-key
  // wait completes, without ever updating that immutable source document.
  const existing = await client.query(
    `
      SELECT ${uploadedDocumentSelection("d")}
      FROM source_documents d
      WHERE d.sha256 = $1
        AND d.source_kind = 'file_upload'
      FOR UPDATE OF d
    `,
    [input.sha256]
  );
  const document = existing.rows[0];
  if (!document) {
    throw new Error("Could not resolve the existing immutable source document for this SHA-256.");
  }
  return { document, created: false };
}

export function existingUploadDecision(document: Record<string, unknown>): ExistingUploadDecision {
  const sourceKind = String(document.sourceKind ?? "file_upload");
  if (sourceKind !== "file_upload") {
    return {
      kind: "conflict",
      code: "SOURCE_SHA_KIND_CONFLICT",
      message: sourceKind === "web_snapshot"
        ? "Identical bytes already belong to an immutable web snapshot. Use the existing source document instead."
        : `Identical bytes already belong to an immutable ${sourceKind} source document. Use the existing source document instead.`
    };
  }
  if (!documentOriginalAvailable(document.metadata)) {
    return {
      kind: "conflict",
      code: "SOURCE_ORIGINAL_DELETED",
      message: "An immutable source document with this SHA-256 already exists, but its original file was deleted and cannot be replaced by upload."
    };
  }
  return { kind: "reuse" };
}

export async function createQueuedIngestionRun(client: DocumentQueryClient, documentId: string): Promise<Record<string, unknown>> {
  const runResult = await client.query(
    `
      INSERT INTO ingestion_runs (source_document_id, status, parser_plan, service_class)
      VALUES ($1, 'queued', $2, 'foreground')
      RETURNING id, status, created_at AS "createdAt"
    `,
    [
      documentId,
      {
        strategy: "deterministic_then_codex",
        candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"],
        codexJobs: "bounded_sequential"
      }
    ]
  );

  const run = runResult.rows[0];
  if (!run) {
    throw new Error("Could not queue ingestion run.");
  }
  return run;
}

export async function registerDocumentRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/documents", async (request) => {
    const QuerySchema = z.object({
      q: z.string().trim().max(200).optional(),
      runStatus: z.enum(["all", "active", "queued", "processing", "completed", "failed", "no_run"]).default("all"),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const params: unknown[] = [];
    const where: string[] = [];
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        d.original_filename ILIKE $${params.length}
        OR d.id::text ILIKE $${params.length}
        OR d.sha256 ILIKE $${params.length}
        OR d.media_type ILIKE $${params.length}
        OR d.source_rights ILIKE $${params.length}
        OR d.source_kind ILIKE $${params.length}
        OR COALESCE(web_source.display_name, '') ILIKE $${params.length}
        OR COALESCE(web_source.start_url, '') ILIKE $${params.length}
        OR d.status::text ILIKE $${params.length}
        OR COALESCE(lr.status::text, 'no run') ILIKE $${params.length}
      )`);
    }
    if (query.runStatus === "active") {
      where.push(`lr.status IN ('queued', 'processing')`);
    } else if (query.runStatus === "no_run") {
      where.push(`lr.status IS NULL`);
    } else if (query.runStatus !== "all") {
      params.push(query.runStatus);
      where.push(`lr.status::text = $${params.length}`);
    }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM source_documents d
        LEFT JOIN LATERAL (
          SELECT id, status
          FROM ingestion_runs
          WHERE source_document_id = d.id
          ORDER BY created_at DESC
          LIMIT 1
        ) lr ON true
        LEFT JOIN web_snapshots web_snapshot ON web_snapshot.source_document_id = d.id
        LEFT JOIN web_sources web_source ON web_source.id = web_snapshot.web_source_id
        ${whereSql}
      `,
      countParams
    );

    params.push(query.limit);
    const limitParam = `$${params.length}`;
    params.push(query.offset);
    const offsetParam = `$${params.length}`;
    const result = await pool.query(`
      SELECT
        d.id,
        d.original_filename AS "originalFilename",
        d.media_type AS "mediaType",
        d.sha256,
        d.source_rights AS "sourceRights",
        d.source_kind AS "sourceKind",
        d.captured_at AS "capturedAt",
        d.status,
        d.metadata,
        (d.metadata->>'originalDeletedAt') AS "originalDeletedAt",
        (NOT (d.metadata ? 'originalDeletedAt')) AS "originalAvailable",
        d.created_at AS "createdAt",
        d.updated_at AS "updatedAt",
        display_run.id AS "displayIngestionRunId",
        web_snapshot.id AS "webSnapshotId",
        web_source.id AS "webSourceId",
        web_source.display_name AS "webSourceName",
        web_source.start_url AS "webSourceUrl",
        COALESCE(p.page_count, 0)::int AS "pageCount",
        COALESCE(c.candidate_count, 0)::int AS "candidateCount",
        COALESCE(
          json_agg(
            json_build_object(
              'id', r.id,
              'status', r.status,
              'createdAt', r.created_at,
              'startedAt', r.started_at,
              'completedAt', r.completed_at,
              'errorMessage', r.error_message
            )
            ORDER BY r.created_at DESC
          ) FILTER (WHERE r.id IS NOT NULL),
          '[]'::json
        ) AS "ingestionRuns"
      FROM source_documents d
      LEFT JOIN LATERAL (
        SELECT id, status
        FROM ingestion_runs
        WHERE source_document_id = d.id
        ORDER BY created_at DESC
        LIMIT 1
      ) lr ON true
      LEFT JOIN LATERAL (
        SELECT id
        FROM ingestion_runs
        WHERE source_document_id = d.id
        ORDER BY
          CASE WHEN status = 'completed' THEN 0 ELSE 1 END,
          created_at DESC,
          id DESC
        LIMIT 1
      ) display_run ON true
      LEFT JOIN LATERAL (
        SELECT count(*) AS page_count
        FROM source_pages
        WHERE ingestion_run_id = display_run.id
      ) p ON true
      LEFT JOIN LATERAL (
        SELECT count(*) AS candidate_count
        FROM candidate_entities
        WHERE ingestion_run_id = display_run.id
      ) c ON true
      LEFT JOIN web_snapshots web_snapshot ON web_snapshot.source_document_id = d.id
      LEFT JOIN web_sources web_source ON web_source.id = web_snapshot.web_source_id
      LEFT JOIN ingestion_runs r ON r.source_document_id = d.id
      ${whereSql}
      GROUP BY d.id
        , p.page_count
        , c.candidate_count
        , display_run.id
        , web_snapshot.id
        , web_source.id
      ORDER BY d.created_at DESC
      LIMIT ${limitParam}
      OFFSET ${offsetParam}
    `, params);

    return {
      documents: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.post("/api/documents", async (request, reply) => {
    let upload;
    try {
      upload = await request.file();
    } catch (error) {
      const normalized = normalizeMultipartUploadError(error);
      if (normalized) {
        return reply.code(normalized.statusCode).send({ error: normalized.message, code: normalized.code });
      }
      throw error;
    }
    if (!upload) {
      return reply.code(400).send({ error: "Expected multipart file field." });
    }

    let stagedUpload;
    try {
      stagedUpload = await stageDocumentUpload(config.STORAGE_DIR, upload);
    } catch (error) {
      if (error instanceof DocumentUploadError) {
        return reply.code(error.statusCode).send({ error: error.message, code: error.code });
      }
      throw error;
    }

    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const resolution = await insertImmutableUploadedDocument(client, {
        originalFilename: stagedUpload.originalFilename,
        mediaType: stagedUpload.mediaType,
        sha256: stagedUpload.sha256,
        storagePath: stagedUpload.storagePath,
        sizeBytes: stagedUpload.sizeBytes
      });

      if (!resolution.created) {
        const decision = existingUploadDecision(resolution.document);
        if (decision.kind === "conflict") {
          await client.query("ROLLBACK");
          return reply.code(409).send({
            error: decision.message,
            code: decision.code,
            existingDocument: resolution.document
          });
        }
        const latestRun = await client.query(
          `
            SELECT id, status, created_at AS "createdAt", started_at AS "startedAt", completed_at AS "completedAt"
            FROM ingestion_runs
            WHERE source_document_id = $1
            ORDER BY created_at DESC, id DESC
            LIMIT 1
          `,
          [resolution.document.id]
        );
        await client.query("COMMIT");
        return reply.code(200).send({
          document: resolution.document,
          ingestionRun: latestRun.rows[0] ?? null,
          reusedExisting: true
        });
      }

      await publishStagedDocumentUpload(stagedUpload);
      const ingestionRun = await createQueuedIngestionRun(client, String(resolution.document.id));

      await client.query("COMMIT");
      return reply.code(201).send({
        document: resolution.document,
        ingestionRun,
        reusedExisting: false
      });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
      await discardStagedDocumentUpload(stagedUpload);
    }
  });

  app.post("/api/documents/:id/reingest", async (request, reply) => {
    const params = DocumentParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const documentResult = await client.query(
        `
          SELECT
            id,
            original_filename AS "originalFilename",
            media_type AS "mediaType",
            sha256,
            source_rights AS "sourceRights",
            source_kind AS "sourceKind",
            captured_at AS "capturedAt",
            status,
            metadata,
            storage_path AS "storagePath",
            created_at AS "createdAt",
            updated_at AS "updatedAt"
          FROM source_documents
          WHERE id = $1
          FOR UPDATE
        `,
        [params.id]
      );
      const document = documentResult.rows[0];
      if (!document) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Source document not found." });
      }
      if (!documentOriginalAvailable(document.metadata)) {
        await client.query("ROLLBACK");
        return reply.code(409).send({
          error: "This historical immutable record has no original file and cannot be re-ingested or replaced."
        });
      }

      const activeRun = await client.query(
        `
          SELECT id, status
          FROM ingestion_runs
          WHERE source_document_id = $1
            AND status IN ('queued', 'processing')
          ORDER BY created_at DESC
          LIMIT 1
        `,
        [params.id]
      );
      if (activeRun.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Document already has an active ingestion run.", ingestionRun: activeRun.rows[0] });
      }

      const ingestionRun = await createQueuedIngestionRun(client, params.id);
      const updatedDocument = await client.query(
        `
          UPDATE source_documents
          SET status = 'queued', updated_at = now()
          WHERE id = $1
          RETURNING
            id,
            original_filename AS "originalFilename",
            media_type AS "mediaType",
            sha256,
            source_rights AS "sourceRights",
            source_kind AS "sourceKind",
            captured_at AS "capturedAt",
            status,
            metadata,
            (metadata->>'originalDeletedAt') AS "originalDeletedAt",
            (NOT (metadata ? 'originalDeletedAt')) AS "originalAvailable",
            created_at AS "createdAt",
            updated_at AS "updatedAt"
        `,
        [params.id]
      );

      await client.query("COMMIT");
      return reply.code(201).send({ document: updatedDocument.rows[0], ingestionRun });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.get("/api/documents/:id/pages", async (request, reply) => {
    const params = DocumentParamsSchema.parse(request.params);
    const QuerySchema = z.object({
      runId: z.string().uuid().optional(),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const document = await pool.query("SELECT id FROM source_documents WHERE id = $1", [params.id]);
    if (!document.rowCount) {
      return reply.code(404).send({ error: "Source document not found." });
    }
    const runResult = await pool.query(
      `
        SELECT id, status, created_at AS "createdAt", completed_at AS "completedAt", error_message AS "errorMessage"
        FROM ingestion_runs
        WHERE source_document_id = $1
          AND ($2::uuid IS NULL OR id = $2)
        ORDER BY
          CASE WHEN $2::uuid IS NULL AND status = 'completed' THEN 0 ELSE 1 END,
          created_at DESC,
          id DESC
        LIMIT 1
      `,
      [params.id, query.runId ?? null]
    );
    const selectedRun = runResult.rows[0] ?? null;
    if (query.runId && !selectedRun) {
      return reply.code(404).send({ error: "Ingestion run not found for this source document." });
    }
    if (!selectedRun) {
      return {
        ingestionRun: null,
        pages: [],
        pagination: { limit: query.limit, offset: query.offset, total: 0 }
      };
    }
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM source_pages
        WHERE ingestion_run_id = $1
      `,
      [selectedRun.id]
    );
    const result = await pool.query(
      `
        SELECT
          id,
          source_document_id AS "sourceDocumentId",
          ingestion_run_id AS "ingestionRunId",
          web_snapshot_page_id AS "webSnapshotPageId",
          page_number AS "pageNumber",
          source_url AS "sourceUrl",
          source_title AS "sourceTitle",
          width,
          height,
          CASE WHEN image_storage_path IS NULL THEN NULL ELSE '/api/source-pages/' || id || '/image' END AS "imageUrl",
          left(COALESCE(text_content, ''), 2000) AS "textPreview",
          artifact,
          COALESCE((
            SELECT json_agg(
              json_build_object(
                'id', rpt.id,
                'renderedTableKey', rpt.rendered_table_key,
                'extractorName', rpt.extractor_name,
                'extractorVersion', rpt.extractor_version,
                'orientationDegrees', rpt.orientation_degrees,
                'tableIndex', rpt.table_index,
                'boundingBox', rpt.bbox_json,
                'rows', rpt.rows_json,
                'payload', rpt.payload_json,
                'warnings', rpt.warnings,
                'confidence', rpt.confidence::float,
                'createdAt', rpt.created_at
              )
              ORDER BY rpt.created_at DESC, rpt.table_index ASC
            )
            FROM rendered_page_tables rpt
            WHERE rpt.source_page_id = source_pages.id
          ), '[]'::json) AS "renderedTables",
          created_at AS "createdAt"
        FROM source_pages
        WHERE ingestion_run_id = $1
        ORDER BY page_number ASC
        LIMIT $2
        OFFSET $3
      `,
      [selectedRun.id, query.limit, query.offset]
    );

    return {
      ingestionRun: selectedRun,
      pages: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.get("/api/source-pages/:id/image", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    return sendSourcePageImage(pool, config.STORAGE_DIR, params.id, reply);
  });
}
