import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import type { FastifyInstance } from "fastify";
import { config } from "../config.js";
import { pool } from "../db.js";

function safeFilename(filename: string): string {
  return path.basename(filename).replace(/[^a-zA-Z0-9._-]+/g, "_");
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
      LEFT JOIN ingestion_runs r ON r.source_document_id = d.id
      GROUP BY d.id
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
          SET updated_at = now()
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
            llmProvider: config.LLM_PROVIDER
          }
        ]
      );

      await client.query("COMMIT");
      return reply.code(201).send({ document: documentResult.rows[0], ingestionRun: runResult.rows[0] });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });
}

