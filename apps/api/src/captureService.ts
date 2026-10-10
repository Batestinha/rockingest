import { randomUUID } from 'node:crypto';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import type { EvidenceClient } from './evidenceReviewStore.js';
import { publishStagedDocumentUpload, type StagedDocumentUpload } from './documentUpload.js';
import { ResumableUploadError } from './resumableUploadFiles.js';

export const CLEANUP_RECIPE = 'capture-cleanup-v2';

export async function receiveCapture(client: EvidenceClient, storageRoot: string, staged: StagedDocumentUpload,
  input: { captureId?: string; ownerId?: string; uploadId?: string; batchId?: string; workspaceDocumentId?: string; contentHint?: string; origin?: Record<string, unknown> } = {}) {
  if (input.batchId) {
    const batch = await client.query('SELECT id FROM ingest_batches WHERE id=$1 AND owner_user_id=$2 FOR SHARE', [input.batchId, input.ownerId]);
    if (!batch.rowCount) throw new ResumableUploadError('batch_not_found', 'Capture batch not found.', 404);
  }
  const captureId = input.captureId??randomUUID();
  const directory = path.join(storageRoot, 'captures', captureId);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const receivedPath = path.join(directory, 'received');
  // Durable bytes precede the durable receipt. A crash can orphan bytes, never
  // commit a receipt that refers to a partially written file.
  await publishStagedDocumentUpload({ ...staged, storagePath: receivedPath }, { retainStaging: true });
  const workspaceDocumentId=input.workspaceDocumentId??String((await client.query('INSERT INTO workspace_documents DEFAULT VALUES RETURNING id')).rows[0]!.id);
  await client.query('SELECT id FROM workspace_documents WHERE id=$1 FOR UPDATE',[workspaceDocumentId]);
  const row = await client.query(`INSERT INTO source_captures
    (id,batch_id,owner_user_id,upload_id,filename,media_type,input_sha256,size_bytes,received_path,origin,content_hint,workspace_document_id)
    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12)
    RETURNING id,filename,media_type AS "mediaType",input_sha256 AS "inputSha256",state,batch_id AS "batchId",created_at AS "createdAt"`,
  [captureId, input.batchId ?? null, input.ownerId ?? null, input.uploadId ?? null, staged.originalFilename,
    staged.mediaType, staged.sha256, staged.sizeBytes, receivedPath, JSON.stringify(input.origin ?? { kind: 'upload' }), input.contentHint ?? 'auto',workspaceDocumentId]);
  const predecessor=input.origin?.predecessorDocumentId;
  const generation=await client.query(`INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id,input_capture_id)
    SELECT $1,COALESCE(max(ordinal),0)+1,'provisional',$2,$3 FROM processing_generations WHERE workspace_document_id=$1 RETURNING id,ordinal,state`,
  [workspaceDocumentId,typeof predecessor==='string'?predecessor:null,captureId]);
  await client.query('UPDATE source_captures SET processing_generation_id=$2,updated_at=now() WHERE id=$1',[captureId,generation.rows[0]!.id]);
  await client.query('INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version) VALUES ($1,1,$2)', [captureId, CLEANUP_RECIPE]);
  return { capture: row.rows[0]!, preparation: { status: 'queued', recipeVersion: CLEANUP_RECIPE },
    generation:generation.rows[0]!,document: null, ingestionRun: null, verifiedSha256: staged.sha256 };
}
