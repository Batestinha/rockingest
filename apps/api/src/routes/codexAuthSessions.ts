import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";

const ParamsSchema = z.object({ id: z.string().uuid() });

function sessionProjection(alias = "session_row"): string {
  return `
    ${alias}.id::text AS id,
    ${alias}.status,
    ${alias}.verification_uri AS "verificationUri",
    ${alias}.user_code AS "userCode",
    ${alias}.account_fingerprint AS "accountFingerprint",
    ${alias}.error_code AS "errorCode",
    ${alias}.requested_at AS "requestedAt",
    ${alias}.started_at AS "startedAt",
    ${alias}.expires_at AS "expiresAt",
    ${alias}.completed_at AS "completedAt",
    ${alias}.updated_at AS "updatedAt"
  `;
}

export async function registerCodexAuthSessionRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/internal/workspace/codex-auth", async () => {
    const [latest, installed] = await Promise.all([
      pool.query(`SELECT ${sessionProjection()} FROM codex_auth_sessions session_row
        ORDER BY requested_at DESC, id DESC LIMIT 1`),
      pool.query(`SELECT account_fingerprint AS "accountFingerprint", completed_at AS "installedAt"
        FROM codex_auth_sessions WHERE status = 'succeeded'
        ORDER BY completed_at DESC, id DESC LIMIT 1`)
    ]);
    const session = latest.rows[0] ?? null;
    return {
      session,
      installed: installed.rows[0] ?? null,
      canStart: !session || !["queued", "running", "awaiting_user"].includes(String(session.status))
    };
  });

  app.post("/api/internal/workspace/codex-auth/sessions", async (_request, reply) => {
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      await client.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", ["codex-auth-session-create"]);
      const live = await client.query(`SELECT ${sessionProjection()} FROM codex_auth_sessions session_row
        WHERE status IN ('queued', 'running', 'awaiting_user')
        ORDER BY requested_at DESC, id DESC LIMIT 1`);
      if (live.rows[0]) {
        await client.query("COMMIT");
        return reply.code(409).send({ error: "codex_login_already_active", session: live.rows[0] });
      }
      const created = await client.query(`INSERT INTO codex_auth_sessions DEFAULT VALUES
        RETURNING ${sessionProjection("codex_auth_sessions")}`);
      await client.query("COMMIT");
      return reply.code(202).send({ session: created.rows[0] });
    } catch (error) {
      await client.query("ROLLBACK").catch(() => undefined);
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/internal/workspace/codex-auth/sessions/:id/cancel", async (request, reply) => {
    const { id } = ParamsSchema.parse(request.params);
    const result = await pool.query(`UPDATE codex_auth_sessions
      SET status = 'cancelled', verification_uri = NULL, user_code = NULL,
          lease_expires_at = NULL, completed_at = now(), updated_at = now()
      WHERE id = $1 AND status IN ('queued', 'running', 'awaiting_user')
      RETURNING ${sessionProjection("codex_auth_sessions")}`, [id]);
    if (!result.rows[0]) return reply.code(409).send({ error: "codex_login_not_active" });
    return { session: result.rows[0] };
  });
}
