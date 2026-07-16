import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { config } from "../config.js";
import { pool } from "../db.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";

const DocumentParamsSchema = z.object({ id: z.string().uuid() });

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
  app.get("/api/documents", async () => {
    const result = await pool.query(`
      SELECT
        d.id,
        d.original_filename AS "originalFilename",
        d.media_type AS "mediaType",
        d.sha256,
        d.source_rights AS "sourceRights",
        d.status,
        d.metadata,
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
      GROUP BY d.id
        , p.page_count
        , c.candidate_count
      ORDER BY d.created_at DESC
    `);

    return { documents: result.rows };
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

  app.get("/api/documents/:id/pages", async (request) => {
    const params = DocumentParamsSchema.parse(request.params);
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
      `,
      [params.id]
    );

    return { pages: result.rows };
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
