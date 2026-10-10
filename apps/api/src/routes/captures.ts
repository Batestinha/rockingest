import type { FastifyInstance, FastifyRequest } from 'fastify';
import { z } from 'zod';
import { pool } from '../db.js';
import {transition} from '../workflow.js';
import { workspaceActorForRequest } from '../workspaceFacade.js';
import { authorizeWorkspaceRequest, type WorkspacePlatformAuthorization } from '../workspaceAuthorization.js';

const Params = z.object({ id: z.string().uuid() }).strict();
const BatchInput = z.object({ label: z.string().trim().min(1).max(255) }).strict();
const Empty = z.object({}).strict();
const ListQuery = z.object({ limit: z.coerce.number().int().min(1).max(100).default(30),
  offset: z.coerce.number().int().nonnegative().default(0) }).strict();
const captureSelection = `c.id,c.batch_id AS "batchId",c.filename,c.media_type AS "mediaType",c.input_sha256 AS "inputSha256",
  c.state,c.source_document_id AS "documentId",c.workspace_document_id AS "workspaceDocumentId",c.content_hint AS "contentHint",
  c.origin,c.deletion_state AS "deletionState",c.deletion_receipt AS "deletionReceipt",c.created_at AS "createdAt",c.updated_at AS "updatedAt",
  j.id AS "jobId",j.phase,j.checkpoint,j.error_code AS "errorCode",j.attempt,
  r.id AS "cleanupReceiptId",r.output_sha256 AS "cleanedSha256",r.validation,r.conversion,r.ocr_stack_sha256 AS "ocrStackSha256",
  g.id AS "generationId",g.ordinal AS "generationOrdinal",g.state AS "generationState",g.blockers AS "generationBlockers",
  CASE WHEN EXISTS(SELECT 1 FROM quality_attempts a WHERE a.generation_id=g.id AND a.state='testing') THEN 'testing_ocr_improvement'
    WHEN g.state='finalizing' THEN 'finalizing_source' ELSE g.state END AS "preparationStage"`;
const captureJoins = `LEFT JOIN LATERAL (SELECT * FROM capture_preparation_jobs WHERE capture_id=c.id ORDER BY attempt DESC LIMIT 1) j ON true
  LEFT JOIN source_cleanup_receipts r ON r.job_id=j.id
  LEFT JOIN processing_generations g ON g.id=c.processing_generation_id`;
function actorId(request: FastifyRequest): string {
  const actor = workspaceActorForRequest(request);
  if (!actor) throw Object.assign(new Error('Platform session required'), { statusCode: 401 });
  return actor.topomareUserId;
}

export async function registerCaptureRoutes(app: FastifyInstance, platform: WorkspacePlatformAuthorization) {
  const operate = async (request: FastifyRequest, mutation: boolean) => {
    await authorizeWorkspaceRequest(platform, request.headers, { permission: 'operate', mutation });
    return actorId(request);
  };
  app.post('/api/internal/ingest-batches', async (request, reply) => {
    await operate(request, true);
    const { label } = BatchInput.parse(request.body);
    const result = await pool.query('INSERT INTO ingest_batches(owner_user_id,label) VALUES ($1,$2) RETURNING id,label,created_at AS "createdAt"', [actorId(request), label]);
    return reply.code(201).send(result.rows[0]);
  });
  app.get('/api/internal/ingest-batches', async (request) => {
    await operate(request, false);
    const query = ListQuery.parse(request.query);
    const result = await pool.query(`WITH batches AS(SELECT b.id,b.label,b.created_at AS "createdAt",false AS legacy,count(c.id)::int AS total,
      count(c.id) FILTER (WHERE c.state IN ('promoted','expanded'))::int AS prepared,
      count(c.id) FILTER (WHERE c.state='failed')::int AS failed
      FROM ingest_batches b LEFT JOIN source_captures c ON c.batch_id=b.id
      GROUP BY b.id UNION ALL
      SELECT d.id,d.original_filename,d.created_at,true,1,1,0 FROM source_documents d
      WHERE NOT EXISTS(SELECT 1 FROM source_captures c WHERE c.source_document_id=d.id))
      SELECT * FROM batches ORDER BY "createdAt" DESC,id DESC LIMIT $1 OFFSET $2`, [query.limit, query.offset]);
    return { batches: result.rows };
  });
  app.get('/api/internal/ingest-batches/:id', async (request, reply) => {
    await operate(request, false);
    const { id } = Params.parse(request.params);
    const batch = await pool.query('SELECT id,label,created_at AS "createdAt" FROM ingest_batches WHERE id=$1', [id]);
    if (!batch.rowCount) {
      const legacy=(await pool.query(`SELECT id,original_filename AS label,created_at AS "createdAt" FROM source_documents d
        WHERE id=$1 AND NOT EXISTS(SELECT 1 FROM source_captures c WHERE c.source_document_id=d.id)`,[id])).rows[0];
      if(!legacy)return reply.code(404).send({code:'batch_not_found'});
      return {...legacy,legacy:true,captures:[{id,documentId:id,filename:legacy.label,state:'promoted',phase:'historical_source'}],entries:[]};
    }
    const captures = await pool.query(`SELECT ${captureSelection} FROM source_captures c ${captureJoins} WHERE c.batch_id=$1 ORDER BY c.created_at,c.id`, [id]);
    const entries = await pool.query(`SELECT e.normalized_path AS "path",e.entry_sha256 AS "sha256",e.capture_id AS "captureId",e.skipped_reason AS "skippedReason"
      FROM archive_entries e JOIN source_captures c ON c.id=e.archive_capture_id WHERE c.batch_id=$1 ORDER BY e.normalized_path`, [id]);
    return { ...batch.rows[0], captures: captures.rows, entries: entries.rows };
  });
  app.get('/api/internal/captures/:id', async (request, reply) => {
    await operate(request, false);
    const { id } = Params.parse(request.params);
    const result = await pool.query(`SELECT ${captureSelection} FROM source_captures c ${captureJoins} WHERE c.id=$1`, [id]);
    return result.rowCount ? result.rows[0] : reply.code(404).send({ code: 'capture_not_found' });
  });
  app.post('/api/internal/captures/:id/cleanup-retry', async (request, reply) => {
    await operate(request, true);
    const { id } = Params.parse(request.params);
    Empty.parse(request.body);
    const client = await pool.connect();
    try {
      await client.query('BEGIN');
      const found = await client.query('SELECT state,deletion_state FROM source_captures WHERE id=$1 FOR UPDATE', [id]);
      if (!found.rowCount) { await client.query('ROLLBACK'); return reply.code(404).send({ code: 'capture_not_found' }); }
      if (found.rows[0].state !== 'failed' || found.rows[0].deletion_state !== 'retained') {
        await client.query('ROLLBACK'); return reply.code(409).send({ code: 'capture_retry_unavailable' });
      }
      const existing=(await client.query('SELECT id,workflow_task_id,attempt FROM capture_preparation_jobs WHERE capture_id=$1 ORDER BY created_at DESC LIMIT 1',[id])).rows[0];
      if(!existing?.workflow_task_id){await client.query('ROLLBACK');return reply.code(409).send({code:'capture_requires_workflow_cutover'});}
      await transition(client,'retry',{taskId:existing.workflow_task_id});
      const result=await client.query("UPDATE capture_preparation_jobs SET state='queued',completed_at=NULL,error_code=NULL WHERE id=$1 RETURNING id,state,attempt",[existing.id]);
      await client.query("UPDATE source_captures SET state='queued',updated_at=now() WHERE id=$1", [id]);
      await client.query('COMMIT');
      return reply.code(202).send(result.rows[0]);
    } catch (error) { await client.query('ROLLBACK'); throw error; } finally { client.release(); }
  });
  app.post('/api/internal/captures/:id/cancel', async (request, reply) => {
    await operate(request, true);
    const {id}=Params.parse(request.params);Empty.parse(request.body);
    const client=await pool.connect();
    try {
      await client.query('BEGIN');
      // Match the preparation worker's job-before-capture lock order.
      await client.query("SELECT id FROM capture_preparation_jobs WHERE capture_id=$1 AND state IN('queued','running') FOR UPDATE",[id]);
      const capture=(await client.query('SELECT state,processing_generation_id FROM source_captures WHERE id=$1 FOR UPDATE',[id])).rows[0];
      if(!capture){await client.query('ROLLBACK');return reply.code(404).send({code:'capture_not_found'});}
      if(['promoted','expanded'].includes(capture.state)){await client.query('ROLLBACK');return reply.code(409).send({code:'capture_already_prepared'});}
      await client.query("UPDATE capture_preparation_jobs SET state='cancelled',phase='cancelled',completed_at=now(),lease_token=NULL,lease_expires_at=NULL WHERE capture_id=$1 AND state IN('queued','running')",[id]);
      await client.query("UPDATE source_captures SET state='cancelled',updated_at=now() WHERE id=$1",[id]);
      await client.query("UPDATE processing_generations SET state='superseded',blockers='[\"capture_cancelled_input_retained\"]'::jsonb WHERE id=$1 AND state='provisional'",[capture.processing_generation_id]);
      await client.query('COMMIT');return {id,state:'cancelled',inputRetained:true};
    } catch(error){await client.query('ROLLBACK');throw error;}finally{client.release();}
  });
}
