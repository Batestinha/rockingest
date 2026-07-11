import { z } from "zod";
import type { FastifyInstance } from "fastify";
import { pool } from "../db.js";

const ReviewBodySchema = z.object({
  reviewerName: z.string().min(1).default("Local reviewer"),
  reviewerEmail: z.string().email().optional(),
  decision: z.enum(["approved", "edited", "rejected", "needs_more_context", "merged"]),
  editedPayload: z.unknown().optional(),
  notes: z.string().optional()
});

export async function registerCandidateRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/candidates", async (request) => {
    const QuerySchema = z.object({
      state: z.string().default("pending"),
      type: z.string().optional(),
      limit: z.coerce.number().int().positive().max(200).default(50)
    });
    const query = QuerySchema.parse(request.query);
    const params: unknown[] = [query.state, query.limit];
    const typeFilter = query.type ? "AND entity_type = $3" : "";
    if (query.type) {
      params.push(query.type);
    }

    const result = await pool.query(
      `
        SELECT
          id,
          source_document_id AS "sourceDocumentId",
          source_page_id AS "sourcePageId",
          entity_type AS "entityType",
          display_name AS "displayName",
          raw_payload AS "rawPayload",
          normalized_payload AS "normalizedPayload",
          source_citations AS "sourceCitations",
          confidence,
          review_state AS "reviewState",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM candidate_entities
        WHERE review_state = $1
        ${typeFilter}
        ORDER BY created_at ASC
        LIMIT $2
      `,
      params
    );

    return { candidates: result.rows };
  });

  app.post("/api/candidates/:id/review", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    const body = ReviewBodySchema.parse(request.body);

    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const reviewer = await client.query(
        `
          INSERT INTO reviewers (display_name, email)
          VALUES ($1, $2)
          RETURNING id, display_name AS "displayName", email
        `,
        [body.reviewerName, body.reviewerEmail ?? null]
      );

      const reviewerId = reviewer.rows[0].id as string;
      const decision = await client.query(
        `
          INSERT INTO review_decisions (
            candidate_entity_id,
            reviewer_id,
            decision,
            edited_payload,
            notes
          )
          VALUES ($1, $2, $3, $4, $5)
          RETURNING id, decision, created_at AS "createdAt"
        `,
        [params.id, reviewerId, body.decision, body.editedPayload ?? null, body.notes ?? null]
      );

      await client.query(
        `
          UPDATE candidate_entities
          SET review_state = $2, updated_at = now()
          WHERE id = $1
        `,
        [params.id, body.decision]
      );

      await client.query("COMMIT");
      return reply.code(201).send({ reviewer: reviewer.rows[0], decision: decision.rows[0] });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });
}

