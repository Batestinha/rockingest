import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { config } from "../config.js";
import { pool } from "../db.js";
import {
  deleteStoredFiles,
  documentOriginalAvailable,
  isStoragePathInsideRoot,
  type StoredFileDeletionResult,
  uniqueStoragePaths
} from "../documentDeletion.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";

const DocumentParamsSchema = z.object({ id: z.string().uuid() });
const DeleteDocumentBodySchema = z.object({
  mode: z.enum(["original_only", "document_and_ingestion_data"]).default("original_only")
});

type QueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

function safeFilename(filename: string): string {
  return path.basename(filename).replace(/[^a-zA-Z0-9._-]+/g, "_");
}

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

function deletionFailed(result: StoredFileDeletionResult): boolean {
  return result.skippedUnsafePaths.length > 0 || result.failedPaths.length > 0;
}

async function createQueuedIngestionRun(client: QueryClient, documentId: string, llmProvider: string): Promise<Record<string, unknown>> {
  const runResult = await client.query(
    `
      INSERT INTO ingestion_runs (source_document_id, status, parser_plan)
      VALUES ($1, 'queued', $2)
      RETURNING id, status, created_at AS "createdAt"
    `,
    [
      documentId,
      {
        strategy: "auto",
        candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"],
        llmProvider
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
          SELECT status
          FROM ingestion_runs
          WHERE source_document_id = d.id
          ORDER BY created_at DESC
          LIMIT 1
        ) lr ON true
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
        d.status,
        d.metadata,
        (d.metadata->>'originalDeletedAt') AS "originalDeletedAt",
        ((d.metadata->>'originalDeletedAt') IS NULL) AS "originalAvailable",
        d.created_at AS "createdAt",
        d.updated_at AS "updatedAt",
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
        SELECT status
        FROM ingestion_runs
        WHERE source_document_id = d.id
        ORDER BY created_at DESC
        LIMIT 1
      ) lr ON true
      LEFT JOIN (
        SELECT source_document_id, count(*) AS page_count
        FROM source_pages
        GROUP BY source_document_id
      ) p ON p.source_document_id = d.id
      LEFT JOIN (
        SELECT source_document_id, count(*) AS candidate_count
        FROM candidate_entities
        GROUP BY source_document_id
      ) c ON c.source_document_id = d.id
      LEFT JOIN ingestion_runs r ON r.source_document_id = d.id
      ${whereSql}
      GROUP BY d.id
        , p.page_count
        , c.candidate_count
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
    const upload = await request.file();
    if (!upload) {
      return reply.code(400).send({ error: "Expected multipart file field." });
    }

    const buffer = await upload.toBuffer();
    const sha256 = createHash("sha256").update(buffer).digest("hex");
    const filename = safeFilename(upload.filename);
    const storagePath = path.join(config.STORAGE_DIR, "originals", `${sha256}-${filename}`);

    await mkdir(path.dirname(storagePath), { recursive: true });
    await writeFile(storagePath, buffer, { flag: "wx" }).catch(async (error: NodeJS.ErrnoException) => {
      if (error.code !== "EEXIST") {
        throw error;
      }
    });

    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const runtimeSettings = await loadRuntimeSettings(client);
      const documentResult = await client.query(
        `
          INSERT INTO source_documents (
            original_filename,
            media_type,
            sha256,
            storage_path,
            source_rights,
            status,
            metadata
          )
          VALUES ($1, $2, $3, $4, 'personal_use', 'queued', $5)
          ON CONFLICT (sha256) DO UPDATE
          SET
            original_filename = EXCLUDED.original_filename,
            media_type = EXCLUDED.media_type,
            storage_path = EXCLUDED.storage_path,
            status = 'queued',
            metadata = EXCLUDED.metadata,
            updated_at = now()
          RETURNING
            id,
            original_filename AS "originalFilename",
            media_type AS "mediaType",
            sha256,
            source_rights AS "sourceRights",
            status,
            metadata,
            (metadata->>'originalDeletedAt') AS "originalDeletedAt",
            ((metadata->>'originalDeletedAt') IS NULL) AS "originalAvailable",
            created_at AS "createdAt",
            updated_at AS "updatedAt"
        `,
        [
          upload.filename,
          upload.mimetype || "application/octet-stream",
          sha256,
          storagePath,
          { sizeBytes: buffer.byteLength }
        ]
      );

      const documentId = documentResult.rows[0].id as string;
      const ingestionRun = await client.query(
        `
          INSERT INTO ingestion_runs (source_document_id, status, parser_plan)
          VALUES ($1, 'queued', $2)
          RETURNING id, status, created_at AS "createdAt"
        `,
        [
          documentId,
          {
            strategy: "auto",
            candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"],
            llmProvider: runtimeSettings.llm.provider
          }
        ]
      );

      await client.query("COMMIT");
      return reply.code(201).send({ document: documentResult.rows[0], ingestionRun: ingestionRun.rows[0] });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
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
        return reply.code(409).send({ error: "Original file has been deleted. Upload the document again to re-ingest." });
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

      const runtimeSettings = await loadRuntimeSettings(client);
      const ingestionRun = await createQueuedIngestionRun(client, params.id, runtimeSettings.llm.provider);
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
            status,
            metadata,
            (metadata->>'originalDeletedAt') AS "originalDeletedAt",
            ((metadata->>'originalDeletedAt') IS NULL) AS "originalAvailable",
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

  app.delete("/api/documents/:id", async (request, reply) => {
    const params = DocumentParamsSchema.parse(request.params);
    const body = DeleteDocumentBodySchema.parse(request.body ?? {});
    const client = await pool.connect();
    let purgePaths: string[] = [];
    let deletedDocument: Record<string, unknown> | null = null;

    try {
      await client.query("BEGIN");
      const documentResult = await client.query(
        `
          SELECT
            id,
            original_filename AS "originalFilename",
            media_type AS "mediaType",
            sha256,
            storage_path AS "storagePath",
            source_rights AS "sourceRights",
            status,
            metadata,
            (metadata->>'originalDeletedAt') AS "originalDeletedAt",
            ((metadata->>'originalDeletedAt') IS NULL) AS "originalAvailable",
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
        return reply.code(409).send({
          error: "Document has an active ingestion run. Pause or abort the campaign/run before deleting.",
          ingestionRun: activeRun.rows[0]
        });
      }

      if (body.mode === "original_only") {
        const fileDeletion = await deleteStoredFiles(config.STORAGE_DIR, [String(document.storagePath)]);
        if (deletionFailed(fileDeletion)) {
          await client.query("ROLLBACK");
          return reply.code(fileDeletion.skippedUnsafePaths.length ? 403 : 500).send({
            error: "Could not delete original file.",
            fileDeletion
          });
        }

        const updatedDocument = await client.query(
          `
            UPDATE source_documents
            SET
              metadata = metadata
                || jsonb_build_object(
                  'originalDeletedAt', now(),
                  'originalDeletionMode', 'original_only',
                  'ingestionDataPreserved', true
                ),
              updated_at = now()
            WHERE id = $1
            RETURNING
              id,
              original_filename AS "originalFilename",
              media_type AS "mediaType",
              sha256,
              source_rights AS "sourceRights",
              status,
              metadata,
              (metadata->>'originalDeletedAt') AS "originalDeletedAt",
              ((metadata->>'originalDeletedAt') IS NULL) AS "originalAvailable",
              created_at AS "createdAt",
              updated_at AS "updatedAt"
          `,
          [params.id]
        );
        await client.query("COMMIT");
        return {
          mode: body.mode,
          preservedIngestionData: true,
          document: updatedDocument.rows[0],
          fileDeletion
        };
      }

      const pathRows = await client.query(
        `
          WITH document_paths AS (
            SELECT storage_path
            FROM source_documents
            WHERE id = $1
            UNION
            SELECT image_storage_path AS storage_path
            FROM source_pages
            WHERE source_document_id = $1
              AND image_storage_path IS NOT NULL
            UNION
            SELECT a.storage_path
            FROM source_assets a
            WHERE a.source_document_id = $1
            UNION
            SELECT e.storage_path
            FROM extraction_artifacts e
            JOIN ingestion_runs r ON r.id = e.ingestion_run_id
            WHERE r.source_document_id = $1
              AND e.storage_path IS NOT NULL
          )
          SELECT DISTINCT dp.storage_path AS "storagePath"
          FROM document_paths dp
          WHERE dp.storage_path IS NOT NULL
            AND NOT EXISTS (
              SELECT 1
              FROM topo_images ti
              WHERE ti.storage_path = dp.storage_path
            )
        `,
        [params.id]
      );
      purgePaths = uniqueStoragePaths(pathRows.rows.map((row) => row.storagePath));

      const skippedUnsafePaths = purgePaths.filter((storagePath) => !isStoragePathInsideRoot(config.STORAGE_DIR, storagePath));
      if (skippedUnsafePaths.length > 0) {
        await client.query("ROLLBACK");
        return reply.code(403).send({
          error: "Document references storage outside the configured storage directory.",
          skippedUnsafePaths
        });
      }

      const deletedResult = await client.query(
        `
          DELETE FROM source_documents
          WHERE id = $1
          RETURNING
            id,
            original_filename AS "originalFilename",
            media_type AS "mediaType",
            sha256,
            source_rights AS "sourceRights",
            status,
            metadata,
            created_at AS "createdAt",
            updated_at AS "updatedAt"
        `,
        [params.id]
      );
      deletedDocument = deletedResult.rows[0] ?? document;
      await client.query("COMMIT");
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }

    const fileDeletion = await deleteStoredFiles(config.STORAGE_DIR, purgePaths);
    return {
      mode: body.mode,
      preservedIngestionData: false,
      document: deletedDocument,
      fileDeletion
    };
  });

  app.get("/api/documents/:id/pages", async (request) => {
    const params = DocumentParamsSchema.parse(request.params);
    const QuerySchema = z.object({
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM source_pages
        WHERE source_document_id = $1
      `,
      [params.id]
    );
    const result = await pool.query(
      `
        SELECT
          id,
          source_document_id AS "sourceDocumentId",
          page_number AS "pageNumber",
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
        WHERE source_document_id = $1
        ORDER BY page_number ASC
        LIMIT $2
        OFFSET $3
      `,
      [params.id, query.limit, query.offset]
    );

    return {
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
    const result = await pool.query(
      `
        SELECT image_storage_path AS "imageStoragePath"
        FROM source_pages
        WHERE id = $1
      `,
      [params.id]
    );

    if (!result.rowCount) {
      return reply.code(404).send({ error: "Source page not found." });
    }

    const imageStoragePath = result.rows[0].imageStoragePath as string | null;
    if (!imageStoragePath) {
      return reply.code(404).send({ error: "Source page has no image." });
    }

    const relativePath = path.relative(config.STORAGE_DIR, imageStoragePath);
    if (relativePath.startsWith("..") || path.isAbsolute(relativePath)) {
      return reply.code(403).send({ error: "Image path is outside the configured storage directory." });
    }

    return reply.type(imageContentType(imageStoragePath)).send(createReadStream(imageStoragePath));
  });
}
