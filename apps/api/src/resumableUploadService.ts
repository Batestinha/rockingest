import { createHash, randomUUID } from "node:crypto";
import { statfs } from "node:fs/promises";
import type { Pool, PoolClient } from "pg";
import {
  canonicalUploadManifest, CreateSourceUploadSchema, SourceUploadManifestSchema, SourceUploadStatusSchema,
  type SourceUploadManifest, type SourceUploadStatus
} from "@topomare/rockingest-core";
import { prepareUploadDirectories, publishStagedDocumentUpload } from "./documentUpload.js";
import {
  cleanupOrphanUploadFiles, createResumableUploadFile, removeResumableUploadFile, ResumableUploadError,
  verifyResumableUpload, writeResumableUploadChunk
} from "./resumableUploadFiles.js";
import { createQueuedIngestionRun, existingUploadDecision, insertImmutableUploadedDocument } from "./routes/documents.js";

interface UploadRow {
  id: string; owner_user_id: string; request_id: string; manifest: SourceUploadManifest;
  manifest_sha256: string; size_bytes: string; chunk_size_bytes: number; committed_bytes: string;
  status: SourceUploadStatus["status"]; expires_at: Date;
  completion_result: Record<string, unknown> | null;
}

function status(row: UploadRow): SourceUploadStatus {
  return SourceUploadStatusSchema.parse({ uploadId: row.id, requestId: row.request_id,
    manifestSha256: row.manifest_sha256, sizeBytes: Number(row.size_bytes),
    chunkSizeBytes: row.chunk_size_bytes, committedBytes: Number(row.committed_bytes),
    status: row.status, expiresAt: row.expires_at.toISOString() });
}

async function lockedUpload(client: PoolClient, uploadId: string, ownerId: string): Promise<UploadRow> {
  const result = await client.query<UploadRow>("SELECT * FROM source_upload_sessions WHERE id=$1 AND owner_user_id=$2 FOR UPDATE", [uploadId, ownerId]);
  if (!result.rows[0]) throw new ResumableUploadError("upload_not_found", "Upload session not found.", 404);
  const row = result.rows[0];
  if (row.status === "active" && row.expires_at.getTime() <= Date.now()) {
    throw new ResumableUploadError("upload_expired", "Upload session expired. Select the source again to start a new transfer.", 410);
  }
  return row;
}

function requireActive(row: UploadRow): void {
  if (row.status !== "active") throw new ResumableUploadError("upload_closed", `Upload is ${row.status}.`);
}

async function transaction<T>(database: Pool, action: (client: PoolClient) => Promise<T>): Promise<T> {
  const client = await database.connect();
  try {
    await client.query("BEGIN");
    const result = await action(client);
    await client.query("COMMIT");
    return result;
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally { client.release(); }
}

export class ResumableUploadService {
  constructor(private readonly database: Pool, private readonly storageRoot: string) {}

  async create(ownerId: string, body: unknown): Promise<SourceUploadStatus> {
    const input = CreateSourceUploadSchema.parse(body);
    const manifestSha256 = createHash("sha256").update(canonicalUploadManifest(input.manifest)).digest("hex");
    return transaction(this.database, async (client) => {
      // Capacity reservation and idempotent creation are serialized independently
      // of the browser transport lease, including callers of this service.
      await client.query("SELECT pg_advisory_xact_lock(hashtextextended('source-upload-reservations',0))");
      const found = await client.query<UploadRow>("SELECT * FROM source_upload_sessions WHERE owner_user_id=$1 AND request_id=$2 FOR UPDATE", [ownerId, input.requestId]);
      if (found.rows[0]) {
        if (found.rows[0].manifest_sha256 !== manifestSha256) throw new ResumableUploadError("upload_request_conflict", "Upload request identity already belongs to a different source manifest.");
        return status(found.rows[0]);
      }
      const usage = await client.query<{ remaining: string; owned: string }>(`
        SELECT COALESCE(SUM(size_bytes-committed_bytes),0)::text AS remaining,
          COUNT(*) FILTER (WHERE owner_user_id=$1)::text AS owned
        FROM source_upload_sessions WHERE status='active' AND expires_at>now()`, [ownerId]);
      if (Number(usage.rows[0]?.owned ?? 0) >= 3) throw new ResumableUploadError("upload_session_limit", "Resume or cancel an unfinished upload before starting another.");
      await prepareUploadDirectories(this.storageRoot);
      const capacity = await statfs(this.storageRoot);
      if (capacity.bavail * capacity.bsize - Number(usage.rows[0]?.remaining ?? 0) - input.manifest.sizeBytes < 1024 ** 3) {
        throw new ResumableUploadError("upload_capacity", "Source storage has insufficient unreserved capacity for this upload.", 507);
      }
      const uploadId = randomUUID();
      await createResumableUploadFile(this.storageRoot, uploadId);
      try {
        const inserted = await client.query<UploadRow>(`
          INSERT INTO source_upload_sessions (id,owner_user_id,request_id,manifest,manifest_sha256,size_bytes,chunk_size_bytes)
          VALUES ($1,$2,$3,$4::jsonb,$5,$6,$7) RETURNING *`,
        [uploadId, ownerId, input.requestId, JSON.stringify(input.manifest), manifestSha256, input.manifest.sizeBytes, input.manifest.chunkSizeBytes]);
        return status(inserted.rows[0]!);
      } catch (error) { await removeResumableUploadFile(this.storageRoot, uploadId); throw error; }
    });
  }

  async get(ownerId: string, uploadId: string): Promise<SourceUploadStatus> {
    const result = await this.database.query<UploadRow>("SELECT * FROM source_upload_sessions WHERE id=$1 AND owner_user_id=$2", [uploadId, ownerId]);
    if (!result.rows[0]) throw new ResumableUploadError("upload_not_found", "Upload session not found.", 404);
    const row = result.rows[0];
    if (row.status === "active" && row.expires_at.getTime() <= Date.now()) row.status = "expired";
    return status(row);
  }

  async chunk(ownerId: string, uploadId: string, offset: number, declaredSha256: string,
    body: AsyncIterable<Uint8Array>): Promise<SourceUploadStatus> {
    return transaction(this.database, async (client) => {
      const row = await lockedUpload(client, uploadId, ownerId);
      requireActive(row);
      const committed = await writeResumableUploadChunk({ storageRoot: this.storageRoot, uploadId: row.id,
        manifest: SourceUploadManifestSchema.parse(row.manifest), committedBytes: Number(row.committed_bytes), offset, declaredSha256, body });
      const updated = await client.query<UploadRow>(`UPDATE source_upload_sessions
        SET committed_bytes=$2,updated_at=now(),expires_at=now()+interval '24 hours' WHERE id=$1 RETURNING *`, [row.id, committed]);
      return status(updated.rows[0]!);
    });
  }

  async complete(ownerId: string, uploadId: string): Promise<Record<string, unknown>> {
    const result = await transaction(this.database, async (client) => {
      const row = await lockedUpload(client, uploadId, ownerId);
      if (row.status === "completed") return row.completion_result!;
      requireActive(row);
      if (Number(row.committed_bytes) !== Number(row.size_bytes)) throw new ResumableUploadError("upload_incomplete", "Upload every chunk before completing this source.");
      const staged = await verifyResumableUpload({ storageRoot: this.storageRoot, uploadId: row.id, manifest: row.manifest });
      const resolution = await insertImmutableUploadedDocument(client, staged);
      let ingestionRun: Record<string, unknown> | null;
      if (resolution.created) {
        await publishStagedDocumentUpload(staged, { retainStaging: true });
        ingestionRun = await createQueuedIngestionRun(client, String(resolution.document.id));
      } else {
        const decision = existingUploadDecision(resolution.document);
        if (decision.kind === "conflict") throw new ResumableUploadError(decision.code, decision.message);
        const latest = await client.query(`SELECT id,status,created_at AS "createdAt",started_at AS "startedAt",completed_at AS "completedAt"
          FROM ingestion_runs WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`, [resolution.document.id]);
        ingestionRun = latest.rows[0] ?? null;
      }
      const completion = { document: resolution.document, ingestionRun, reusedExisting: !resolution.created, verifiedSha256: staged.sha256 };
      await client.query(`UPDATE source_upload_sessions SET status='completed',source_document_id=$2,
        completion_result=$3::jsonb,updated_at=now() WHERE id=$1`, [row.id, resolution.document.id, JSON.stringify(completion)]);
      return completion;
    });
    // The retained receipt makes a lost HTTP response safe to replay. Cleanup
    // after commit may be retried independently and never removes an original.
    await this.cleanupStaging(uploadId).catch(() => undefined);
    return result;
  }

  async cancel(ownerId: string, uploadId: string): Promise<SourceUploadStatus> {
    const result = await transaction(this.database, async (client) => {
      const row = await lockedUpload(client, uploadId, ownerId);
      if (row.status === "cancelled") return status(row);
      requireActive(row);
      const updated = await client.query<UploadRow>("UPDATE source_upload_sessions SET status='cancelled',updated_at=now() WHERE id=$1 RETURNING *", [row.id]);
      return status(updated.rows[0]!);
    });
    await this.cleanupStaging(uploadId).catch(() => undefined);
    return result;
  }

  private async cleanupStaging(uploadId: string): Promise<void> {
    await removeResumableUploadFile(this.storageRoot, uploadId);
    await this.database.query("UPDATE source_upload_sessions SET staging_cleaned_at=now() WHERE id=$1 AND status<>'active' AND staging_cleaned_at IS NULL", [uploadId]);
  }

  async cleanupExpired(limit = 100): Promise<number> {
    const removed = await transaction(this.database, async (client) => {
      const selected = await client.query<UploadRow>(`SELECT * FROM source_upload_sessions
        WHERE staging_cleaned_at IS NULL AND ((status='active' AND expires_at<=now()) OR status<>'active')
        ORDER BY expires_at,id LIMIT $1 FOR UPDATE SKIP LOCKED`, [Math.min(100, Math.max(1, limit))]);
      for (const row of selected.rows) {
        await removeResumableUploadFile(this.storageRoot, row.id);
        if (row.status === "active") await client.query("UPDATE source_upload_sessions SET status='expired',updated_at=now(),staging_cleaned_at=now() WHERE id=$1", [row.id]);
        else await client.query("UPDATE source_upload_sessions SET staging_cleaned_at=now() WHERE id=$1 AND staging_cleaned_at IS NULL", [row.id]);
      }
      return selected.rowCount ?? 0;
    });
    return removed + await cleanupOrphanUploadFiles(this.storageRoot, async (uploadId) => {
      const found = await this.database.query("SELECT 1 FROM source_upload_sessions WHERE id=$1", [uploadId]);
      return Boolean(found.rowCount);
    });
  }
}
