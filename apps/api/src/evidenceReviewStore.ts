import { createHash } from "node:crypto";
import { canonicalEvidenceJson } from "@topomare/rockingest-core";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

export interface EvidenceClient {
  query(statement: string, values?: unknown[]): Promise<{ rows: Record<string, unknown>[]; rowCount: number | null }>;
}
export interface EvidencePool {
  connect(): Promise<EvidenceClient & { release(): void }>;
}
export class EvidenceReviewError extends Error {
  constructor(public readonly statusCode: number, public readonly code: string, message: string,
    public readonly details?: Record<string,unknown>) { super(message); }
}
export function evidenceHash(value: unknown): string {
  return createHash("sha256").update(canonicalEvidenceJson(value)).digest("hex");
}
export function evidenceRow(rows: Record<string, unknown>[], message = "Evidence record does not exist"): Record<string, unknown> {
  if (!rows[0]) throw new EvidenceReviewError(404, "not_found", message);
  return rows[0];
}
export function evidenceDate(value: unknown): string {
  return value instanceof Date ? value.toISOString() : String(value);
}
export function requireRevision(actual: number, expected: number): void {
  if (actual !== expected) throw new EvidenceReviewError(409, "stale_revision", "The reviewed revision has changed; reload its current evidence");
}

/** Human edits serialize with bibliography/policy edits; the whole request, including replay, is atomic. */
export async function evidenceOperation<T>(
  pool: EvidencePool, actor: WorkspaceActor, action: string,
  input: { requestId: string }, callback: (client: EvidenceClient) => Promise<T>
): Promise<T> {
  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    await client.query("SET LOCAL lock_timeout = '10s'");
    await client.query("SET LOCAL statement_timeout = '60s'");
    await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
    const hash = evidenceHash(input);
    const prior = (await client.query("SELECT * FROM evidence_review_operations WHERE request_id = $1", [input.requestId])).rows[0];
    if (prior) {
      if (prior.actor_topomare_user_id !== actor.topomareUserId || prior.action !== action || prior.request_sha256 !== hash) {
        throw new EvidenceReviewError(409, "idempotency_conflict", "This request ID already identifies a different operation");
      }
      await client.query("COMMIT");
      return prior.result_json as T;
    }
    const result = await callback(client);
    await client.query(`INSERT INTO evidence_review_operations
      (request_id,actor_topomare_user_id,action,request_sha256,result_json) VALUES($1,$2,$3,$4,$5::jsonb)`,
    [input.requestId, actor.topomareUserId, action, hash, JSON.stringify(result)]);
    await client.query("COMMIT");
    return result;
  } catch (error) {
    await client.query("ROLLBACK").catch(() => undefined);
    throw error;
  } finally { client.release(); }
}

export async function assertEvidenceCitations(client: EvidenceClient, citationIds: readonly string[], sourceDocumentIds: readonly string[]): Promise<void> {
  const unique = [...new Set(citationIds)];
  if (!unique.length) throw new EvidenceReviewError(400, "citation_required", "Reviewed evidence requires at least one source citation");
  const rows = (await client.query("SELECT id, source_document_id FROM evidence_citations WHERE id = ANY($1::text[])", [unique])).rows;
  if (rows.length !== unique.length || rows.some((row) => !sourceDocumentIds.includes(String(row.source_document_id)))) {
    throw new EvidenceReviewError(400, "invalid_citation", "Every citation must exist and refer to a contributing source document");
  }
}

export async function registerEvidenceCitation(client: EvidenceClient, input: {
  sourceDocumentId: string; sourcePageId?: string | null; extractionArtifactId?: string | null; citation: Record<string, unknown>
}): Promise<string> {
  const document = await client.query("SELECT id FROM source_documents WHERE id = $1", [input.sourceDocumentId]);
  evidenceRow(document.rows, "Source document does not exist");
  if (input.sourcePageId) {
    const page = await client.query("SELECT id FROM source_pages WHERE id = $1 AND source_document_id = $2", [input.sourcePageId, input.sourceDocumentId]);
    if (!page.rows.length) throw new EvidenceReviewError(400, "citation_source_mismatch", "Citation page belongs to a different source");
  }
  if (input.extractionArtifactId) {
    const artifact = await client.query(`SELECT a.id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id
      WHERE a.id=$1 AND r.source_document_id=$2`, [input.extractionArtifactId, input.sourceDocumentId]);
    if (!artifact.rows.length) throw new EvidenceReviewError(400, "citation_source_mismatch", "Citation artifact belongs to a different source");
  }
  const citation = { ...input.citation, sourceDocumentId: input.sourceDocumentId,
    ...(input.sourcePageId ? { sourcePageId: input.sourcePageId } : {}),
    ...(input.extractionArtifactId ? { extractionArtifactId: input.extractionArtifactId } : {}) };
  const id = `citation:${evidenceHash(citation)}`;
  await client.query(`INSERT INTO evidence_citations(id,source_document_id,source_page_id,extraction_artifact_id,citation_json)
    VALUES($1,$2,$3,$4,$5::jsonb) ON CONFLICT(id) DO NOTHING`,
  [id, input.sourceDocumentId, input.sourcePageId ?? null, input.extractionArtifactId ?? null, JSON.stringify(citation)]);
  return id;
}
