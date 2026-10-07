import type { QueryResultRow } from "pg";

interface Queryable {
  query<Row extends QueryResultRow = QueryResultRow>(
    statement: string,
    values?: unknown[]
  ): Promise<{ rows: Row[]; rowCount: number | null }>;
}

const MAX_RECONCILIATION_BATCH = 100;

// One retry is allowed when Codex supplied an edited payload with the wrong
// field shape. The existing blocked proposal remains append-only evidence.
export const RETRIABLE_INVALID_EDIT_SQL = `(
  c.review_state = 'needs_more_context'
  AND (SELECT count(*) FROM codex_candidate_decision_proposals prior
       WHERE prior.candidate_entity_id = c.id) = 1
  AND EXISTS (
    SELECT 1 FROM codex_candidate_decision_proposals prior
    WHERE prior.candidate_entity_id = c.id
      AND prior.status = 'blocked'
      AND prior.requested_decision = 'edited'
      AND prior.safety_report_json #>> '{blockReasons,0}'
          LIKE 'Codex edited payload failed candidate schema validation:%'
  )
)`;

/**
 * Reconcile durable candidate-review work in bounded batches. The ingestion
 * worker normally creates the first job for a run; this query creates any
 * required successor after a chunk completes and repairs enqueue crash gaps.
 */
export async function enqueueEligibleCandidateReviewJobs(
  database: Queryable,
  batchSize: number
): Promise<string[]> {
  if (!Number.isInteger(batchSize) || batchSize < 1 || batchSize > MAX_RECONCILIATION_BATCH) {
    throw new RangeError(`Candidate-review reconciliation batch must be between 1 and ${MAX_RECONCILIATION_BATCH}.`);
  }

  const result = await database.query<{ id: string }>(
    `
      WITH eligible_runs AS (
        SELECT
          c.ingestion_run_id,
          r.source_document_id,
          MIN(c.created_at) AS first_candidate_at
        FROM candidate_entities c
        JOIN ingestion_runs r ON r.id = c.ingestion_run_id
        WHERE r.status = 'completed'
          AND NOT EXISTS (SELECT 1 FROM ocr_retry_jobs retry JOIN ocr_adjudications a ON a.id=retry.adjudication_id
            WHERE a.ingestion_run_id=r.id AND retry.state IN ('queued','running'))
          AND rockingest_page_adjudications_complete(r.id)
          AND (
            ((c.review_state = 'pending'
              OR (c.review_state = 'needs_more_context' AND c.entity_type = 'access_note'))
              AND NOT EXISTS (
                SELECT 1 FROM codex_candidate_decision_proposals proposal
                WHERE proposal.candidate_entity_id = c.id
              ))
            OR ${RETRIABLE_INVALID_EDIT_SQL}
          )
          AND NOT EXISTS (
            SELECT 1
            FROM codex_jobs live_job
            WHERE live_job.workload = 'candidate_review'
              AND live_job.resource_type = 'ingestion_run'
              AND live_job.resource_id = c.ingestion_run_id
              AND live_job.state IN ('queued', 'running', 'rate_limited')
          )
        GROUP BY c.ingestion_run_id, r.source_document_id
        ORDER BY MIN(c.created_at) ASC, c.ingestion_run_id ASC
        LIMIT $1
      )
      INSERT INTO codex_jobs (workload, resource_type, resource_id, input_json)
      SELECT
        'candidate_review',
        'ingestion_run',
        eligible_runs.ingestion_run_id,
        jsonb_build_object('sourceDocumentId', eligible_runs.source_document_id)
      FROM eligible_runs
      ORDER BY eligible_runs.first_candidate_at ASC, eligible_runs.ingestion_run_id ASC
      ON CONFLICT (workload, resource_type, resource_id)
        WHERE state IN ('queued', 'running', 'rate_limited')
      DO NOTHING
      RETURNING id::text
    `,
    [batchSize]
  );
  return result.rows.map((row) => row.id);
}

export function assertExactCandidateDecisionCoverage(
  decisions: ReadonlyArray<{ candidateId: string }>,
  candidates: ReadonlyArray<Record<string, unknown>>
): void {
  const expected = candidates.map((candidate) => {
    if (typeof candidate.id !== "string") {
      throw new Error("Candidate-review context contained an invalid candidate id.");
    }
    return candidate.id;
  });
  const expectedIds = new Set(expected);
  const decisionIds = new Set(decisions.map((decision) => decision.candidateId));

  if (decisionIds.size !== decisions.length) {
    throw new Error("Codex candidate response contained duplicate candidate decisions.");
  }
  if (
    expectedIds.size !== expected.length
    || decisionIds.size !== expectedIds.size
    || [...decisionIds].some((candidateId) => !expectedIds.has(candidateId))
  ) {
    throw new Error("Codex candidate response must contain exactly one decision for every exported candidate.");
  }
}
