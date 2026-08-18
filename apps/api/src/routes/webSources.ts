import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { findOrCreateReviewer } from "../reviewers.js";

const WebSourceParamsSchema = z.object({ id: z.string().uuid() });

const PaginationSchema = z.object({
  limit: z.coerce.number().int().positive().max(200).default(25),
  offset: z.coerce.number().int().nonnegative().default(0)
});

export const WebCrawlConfigSchema = z.object({
  allowedHosts: z.array(z.string().trim().min(1).max(253)).max(50).optional(),
  allowedAssetHosts: z.array(z.string().trim().min(1).max(253)).max(100).optional(),
  discoveryMode: z.enum(["single", "sitemap"]).default("sitemap"),
  followNext: z.boolean().default(true),
  maxPages: z.coerce.number().int().positive().max(1000).default(100),
  maxSitemaps: z.coerce.number().int().positive().max(200).default(32),
  maxSitemapDepth: z.coerce.number().int().nonnegative().max(8).default(3),
  maxResponseBytes: z.coerce.number().int().min(65_536).max(67_108_864).default(8_388_608),
  maxTotalBytes: z.coerce.number().int().positive().max(2_000_000_000).default(250_000_000),
  captureAssets: z.boolean().default(true),
  maxAssetsPerPage: z.coerce.number().int().nonnegative().max(200).default(24),
  maxAssetBytes: z.coerce.number().int().min(65_536).max(67_108_864).default(8_388_608),
  maxTotalAssetBytes: z.coerce.number().int().nonnegative().max(1_000_000_000).default(100_000_000),
  captureMode: z.literal("http_ssr").default("http_ssr")
}).strict();

const CreateWebSourceBodySchema = z.object({
  displayName: z.string().trim().min(1).max(160).optional(),
  startUrl: z.string().trim().min(1).max(2000),
  monitoringStatus: z.enum(["active", "paused"]).default("active"),
  checkIntervalMinutes: z.coerce.number().int().min(5).max(525600).default(1440),
  crawlConfig: WebCrawlConfigSchema.default({}),
  sourceRights: z.string().trim().min(1).max(120).default("unknown"),
  enqueueInitialCheck: z.boolean().default(true)
}).strict();

const UpdateWebSourceBodySchema = z.object({
  displayName: z.string().trim().min(1).max(160).optional(),
  startUrl: z.string().trim().min(1).max(2000).optional(),
  monitoringStatus: z.enum(["active", "paused"]).optional(),
  checkIntervalMinutes: z.coerce.number().int().min(5).max(525600).optional(),
  crawlConfig: WebCrawlConfigSchema.optional(),
  sourceRights: z.string().trim().min(1).max(120).optional()
}).strict().refine((value) => Object.keys(value).length > 0, {
  message: "Expected at least one web source field."
});

const WebSourceListQuerySchema = PaginationSchema.extend({
  q: z.string().trim().max(200).optional(),
  status: z.enum(["all", "active", "paused", "archived"]).default("all")
});

const WebSourceCheckListQuerySchema = PaginationSchema.extend({
  status: z.enum(["all", "queued", "processing", "completed", "failed", "cancelled"]).default("all")
});

const WebSourceSnapshotListQuerySchema = PaginationSchema.extend({
  status: z.enum(["all", "completed", "partial"]).default("all")
});

const WebSourceChangeListQuerySchema = PaginationSchema.extend({
  q: z.string().trim().max(200).optional(),
  changeType: z.enum(["all", "added", "modified", "removed"]).default("all"),
  reviewStatus: z.enum(["all", "pending", "approved", "rejected", "needs_context"]).default("all"),
  riskClass: z.enum(["all", "low", "medium", "high"]).default("all"),
  safetySensitive: z.enum(["all", "true", "false"]).default("all")
});

const WebSourceChangeParamsSchema = WebSourceParamsSchema.extend({ changeId: z.string().uuid() });

const ReviewWebSourceChangeBodySchema = z.object({
  decision: z.enum(["approved", "rejected", "needs_context"]),
  reviewerName: z.string().trim().min(1).max(160).default("Local reviewer"),
  reviewerEmail: z.string().email().optional(),
  notes: z.string().trim().max(2000).optional(),
  riskClass: z.enum(["low", "medium", "high"]).optional(),
  safetySensitive: z.boolean().optional()
}).strict();

type QueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

type CrawlConfig = z.infer<typeof WebCrawlConfigSchema>;

interface WebSourceSettings {
  startUrl: string;
  normalizedUrl: string;
  crawlConfig: CrawlConfig;
  sourceRights: string;
}

const trackingQueryKeys = new Set(["fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"]);
const percentEscapePattern = /%([0-9a-fA-F]{2})/g;
const unreservedUrlCharacter = /^[A-Za-z0-9._~-]$/;

function normalizedUrlPath(pathname: string): string {
  const invalidEscape = pathname.replace(percentEscapePattern, "");
  if (invalidEscape.includes("%")) {
    throw new Error("Start URL path contains an invalid percent escape.");
  }
  const decodedUnreserved = pathname.replace(percentEscapePattern, (_match, encoded: string) => {
    const character = String.fromCharCode(Number.parseInt(encoded, 16));
    return unreservedUrlCharacter.test(character) ? character : `%${encoded.toUpperCase()}`;
  });
  const trailingSlash = decodedUnreserved.endsWith("/");
  const segments: string[] = [];
  for (const segment of decodedUnreserved.split("/")) {
    if (!segment || segment === ".") {
      continue;
    }
    if (segment === "..") {
      segments.pop();
      continue;
    }
    segments.push(segment);
  }
  const normalized = `/${segments.join("/")}`;
  return trailingSlash && normalized !== "/" ? `${normalized}/` : normalized;
}

function pythonStyleQueryEncode(value: string): string {
  return encodeURIComponent(value)
    .replace(/%20/g, "+")
    .replace(/[!'()*]/g, (character) => `%${character.charCodeAt(0).toString(16).toUpperCase()}`);
}

export function normalizeMonitoredWebUrl(value: string): string {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error("Start URL must be a valid absolute URL.");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("Start URL must use http or https.");
  }
  if (url.username || url.password) {
    throw new Error("Start URL must not contain credentials.");
  }
  if (url.port && url.port !== "80" && url.port !== "443") {
    throw new Error("Start URL must use a standard HTTP or HTTPS port.");
  }
  url.hash = "";
  url.hostname = url.hostname.toLowerCase().replace(/\.$/, "");
  url.pathname = normalizedUrlPath(url.pathname || "/");
  const queryItems = [...url.searchParams.entries()]
    .filter(([key]) => {
      const normalizedKey = key.toLowerCase();
      return !normalizedKey.startsWith("utm_") && !trackingQueryKeys.has(normalizedKey);
    })
    .sort(([leftKey, leftValue], [rightKey, rightValue]) => {
      if (leftKey !== rightKey) {
        return leftKey < rightKey ? -1 : 1;
      }
      return leftValue === rightValue ? 0 : leftValue < rightValue ? -1 : 1;
    });
  const query = queryItems
    .map(([key, itemValue]) => `${pythonStyleQueryEncode(key)}=${pythonStyleQueryEncode(itemValue)}`)
    .join("&");
  url.search = query ? `?${query}` : "";
  return url.toString();
}

function normalizedAllowedHosts(hosts: string[] | undefined, defaultHosts: string[]): string[] {
  const normalized = (hosts?.length ? hosts : defaultHosts).map((host) => host.toLowerCase().replace(/\.$/, ""));
  for (const host of normalized) {
    if (!/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*$/.test(host)) {
      throw new Error(`Invalid allowed host: ${host}`);
    }
  }
  return [...new Set(normalized)];
}

export function resolveWebCrawlConfig(input: unknown, normalizedUrl: string): CrawlConfig {
  const parsed = WebCrawlConfigSchema.parse(input ?? {});
  const defaultHost = new URL(normalizedUrl).hostname.toLowerCase();
  return {
    ...parsed,
    allowedHosts: normalizedAllowedHosts(parsed.allowedHosts, [defaultHost]),
    allowedAssetHosts: normalizedAllowedHosts(parsed.allowedAssetHosts, [])
  };
}

export function webSourceSettingsSnapshot(settings: WebSourceSettings): Record<string, unknown> {
  return {
    startUrl: settings.startUrl,
    normalizedUrl: settings.normalizedUrl,
    crawlConfig: settings.crawlConfig,
    sourceRights: settings.sourceRights
  };
}

export function isFinalWebSourceChangeReviewStatus(value: unknown): boolean {
  return value === "approved" || value === "rejected";
}

export function webSourceCheckOperationalSelection(alias: string): string {
  return `
    ${alias}.attempt_count AS "attemptCount",
    ${alias}.lease_expires_at AS "leaseExpiresAt",
    ${alias}.heartbeat_at AS "heartbeatAt"
  `;
}

export function webSnapshotArchiveSelection(alias: string): string {
  return `${alias}.archive_sha256 AS "archiveSha256"`;
}

export async function cancelQueuedNonManualChecksForPause(
  client: QueryClient,
  webSourceId: string
): Promise<number> {
  const cancelled = await client.query(
    `
      UPDATE web_source_checks
      SET
        status = 'cancelled',
        result_summary_json = jsonb_build_object(
          'changed', false,
          'error', 'monitoring_inactive',
          'attemptCount', attempt_count
        ),
        error_message = 'Monitoring was paused before capture started.',
        completed_at = now(),
        lease_token = NULL,
        lease_expires_at = NULL,
        heartbeat_at = NULL,
        updated_at = now()
      WHERE web_source_id = $1
        AND status = 'queued'
        AND trigger_kind <> 'manual'
      RETURNING id
    `,
    [webSourceId]
  );
  return cancelled.rowCount ?? 0;
}

function webSourceSelection(alias = "s"): string {
  return `
    ${alias}.id::text,
    ${alias}.display_name AS "displayName",
    ${alias}.start_url AS "startUrl",
    ${alias}.normalized_url AS "normalizedUrl",
    ${alias}.monitoring_status AS "monitoringStatus",
    ${alias}.check_interval_minutes AS "checkIntervalMinutes",
    ${alias}.crawl_config_json AS "crawlConfig",
    ${alias}.source_rights AS "sourceRights",
    ${alias}.last_checked_at AS "lastCheckedAt",
    ${alias}.next_check_at AS "nextCheckAt",
    ${alias}.created_at AS "createdAt",
    ${alias}.updated_at AS "updatedAt"
  `;
}

async function loadWebSource(client: QueryClient, id: string, lock = false): Promise<Record<string, unknown> | null> {
  const result = await client.query(
    `
      SELECT ${webSourceSelection()}
      FROM web_sources s
      WHERE s.id = $1
      ${lock ? "FOR UPDATE" : ""}
    `,
    [id]
  );
  return result.rows[0] ?? null;
}

function settingsFromRow(row: Record<string, unknown>): WebSourceSettings {
  const startUrl = String(row.startUrl);
  const normalizedUrl = String(row.normalizedUrl);
  return {
    startUrl,
    normalizedUrl,
    crawlConfig: resolveWebCrawlConfig(row.crawlConfig, normalizedUrl),
    sourceRights: String(row.sourceRights)
  };
}

async function insertCheck(
  client: QueryClient,
  sourceId: string,
  triggerKind: "initial" | "manual" | "scheduled",
  settings: WebSourceSettings
): Promise<Record<string, unknown>> {
  const result = await client.query(
    `
      INSERT INTO web_source_checks (
        web_source_id,
        trigger_kind,
        status,
        settings_snapshot_json
      )
      VALUES ($1, $2, 'queued', $3)
      RETURNING
        id::text,
        web_source_id::text AS "webSourceId",
        trigger_kind AS "triggerKind",
        status,
        ${webSourceCheckOperationalSelection("web_source_checks")},
        settings_snapshot_json AS "settingsSnapshot",
        result_summary_json AS "resultSummary",
        error_message AS "errorMessage",
        requested_at AS "requestedAt",
        started_at AS "startedAt",
        completed_at AS "completedAt",
        created_at AS "createdAt",
        updated_at AS "updatedAt"
    `,
    [sourceId, triggerKind, webSourceSettingsSnapshot(settings)]
  );
  const check = result.rows[0];
  if (!check) {
    throw new Error("Could not queue web source check.");
  }
  return check;
}

function databaseConflict(error: unknown): boolean {
  return Boolean(error && typeof error === "object" && "code" in error && (error as { code?: unknown }).code === "23505");
}

export async function registerWebSourceRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/web-sources", async (request) => {
    const query = WebSourceListQuerySchema.parse(request.query);
    const params: unknown[] = [];
    const where: string[] = [];
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        s.display_name ILIKE $${params.length}
        OR s.start_url ILIKE $${params.length}
        OR s.normalized_url ILIKE $${params.length}
        OR s.id::text ILIKE $${params.length}
      )`);
    }
    if (query.status !== "all") {
      params.push(query.status);
      where.push(`s.monitoring_status = $${params.length}`);
    }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const count = await pool.query(`SELECT COUNT(*)::int AS total FROM web_sources s ${whereSql}`, params);

    params.push(query.limit);
    const limitParam = `$${params.length}`;
    params.push(query.offset);
    const offsetParam = `$${params.length}`;
    const result = await pool.query(
      `
        SELECT
          ${webSourceSelection()},
          latest_check.id::text AS "latestCheckId",
          latest_check.status AS "latestCheckStatus",
          latest_check.requested_at AS "latestCheckRequestedAt",
          latest_check.attempt_count AS "latestCheckAttemptCount",
          latest_check.lease_expires_at AS "latestCheckLeaseExpiresAt",
          latest_check.heartbeat_at AS "latestCheckHeartbeatAt",
          latest_snapshot.id::text AS "latestSnapshotId",
          latest_snapshot.status AS "latestSnapshotStatus",
          latest_snapshot.captured_at AS "latestSnapshotCapturedAt",
          latest_snapshot.archive_sha256 AS "latestSnapshotArchiveSha256",
          COALESCE(counts.check_count, 0)::int AS "checkCount",
          COALESCE(counts.snapshot_count, 0)::int AS "snapshotCount",
          COALESCE(counts.change_count, 0)::int AS "changeCount"
        FROM web_sources s
        LEFT JOIN LATERAL (
          SELECT id, status, requested_at, attempt_count, lease_expires_at, heartbeat_at
          FROM web_source_checks
          WHERE web_source_id = s.id
          ORDER BY requested_at DESC, id DESC
          LIMIT 1
        ) latest_check ON true
        LEFT JOIN LATERAL (
          SELECT id, status, captured_at, archive_sha256
          FROM web_snapshots
          WHERE web_source_id = s.id
          ORDER BY captured_at DESC, id DESC
          LIMIT 1
        ) latest_snapshot ON true
        LEFT JOIN LATERAL (
          SELECT
            (SELECT COUNT(*) FROM web_source_checks c WHERE c.web_source_id = s.id) AS check_count,
            (SELECT COUNT(*) FROM web_snapshots sn WHERE sn.web_source_id = s.id) AS snapshot_count,
            (SELECT COUNT(*) FROM web_source_changes ch WHERE ch.web_source_id = s.id) AS change_count
        ) counts ON true
        ${whereSql}
        ORDER BY s.updated_at DESC, s.id DESC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );
    return {
      webSources: result.rows,
      pagination: { limit: query.limit, offset: query.offset, total: Number(count.rows[0]?.total ?? 0) }
    };
  });

  app.get("/api/web-sources/:id", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const result = await pool.query(
      `
        SELECT
          ${webSourceSelection()},
          latest_check.id::text AS "latestCheckId",
          latest_check.status AS "latestCheckStatus",
          latest_check.requested_at AS "latestCheckRequestedAt",
          latest_check.error_message AS "latestCheckErrorMessage",
          latest_check.attempt_count AS "latestCheckAttemptCount",
          latest_check.lease_expires_at AS "latestCheckLeaseExpiresAt",
          latest_check.heartbeat_at AS "latestCheckHeartbeatAt",
          latest_snapshot.id::text AS "latestSnapshotId",
          latest_snapshot.status AS "latestSnapshotStatus",
          latest_snapshot.source_document_id::text AS "latestSourceDocumentId",
          latest_snapshot.captured_at AS "latestSnapshotCapturedAt",
          latest_snapshot.page_count AS "latestSnapshotPageCount",
          latest_snapshot.change_count AS "latestSnapshotChangeCount",
          latest_snapshot.archive_sha256 AS "latestSnapshotArchiveSha256"
        FROM web_sources s
        LEFT JOIN LATERAL (
          SELECT id, status, requested_at, error_message, attempt_count, lease_expires_at, heartbeat_at
          FROM web_source_checks
          WHERE web_source_id = s.id
          ORDER BY requested_at DESC, id DESC
          LIMIT 1
        ) latest_check ON true
        LEFT JOIN LATERAL (
          SELECT id, status, source_document_id, captured_at, page_count, change_count, archive_sha256
          FROM web_snapshots
          WHERE web_source_id = s.id
          ORDER BY captured_at DESC, id DESC
          LIMIT 1
        ) latest_snapshot ON true
        WHERE s.id = $1
      `,
      [params.id]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Web source not found." });
    }
    return { webSource: result.rows[0] };
  });

  app.post("/api/web-sources", async (request, reply) => {
    const body = CreateWebSourceBodySchema.parse(request.body);
    let normalizedUrl: string;
    let crawlConfig: CrawlConfig;
    try {
      normalizedUrl = normalizeMonitoredWebUrl(body.startUrl);
      crawlConfig = resolveWebCrawlConfig(body.crawlConfig, normalizedUrl);
    } catch (error) {
      return reply.code(400).send({ error: error instanceof Error ? error.message : "Invalid web source URL or crawl settings." });
    }
    const displayName = body.displayName ?? new URL(normalizedUrl).hostname;
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const inserted = await client.query(
        `
          INSERT INTO web_sources (
            display_name,
            start_url,
            normalized_url,
            monitoring_status,
            check_interval_minutes,
            crawl_config_json,
            source_rights,
            next_check_at
          )
          VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
          ON CONFLICT (normalized_url) DO NOTHING
          RETURNING ${webSourceSelection("web_sources")}
        `,
        [
          displayName,
          body.startUrl,
          normalizedUrl,
          body.monitoringStatus,
          body.checkIntervalMinutes,
          crawlConfig,
          body.sourceRights,
          body.monitoringStatus === "active" && !body.enqueueInitialCheck ? new Date() : null
        ]
      );
      const webSource = inserted.rows[0];
      if (!webSource) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "A monitored web source already uses this normalized URL." });
      }
      const check = body.enqueueInitialCheck
        ? await insertCheck(client, String(webSource.id), "initial", settingsFromRow(webSource))
        : null;
      await client.query("COMMIT");
      return reply.code(201).send({ webSource, check });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.patch("/api/web-sources/:id", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const body = UpdateWebSourceBodySchema.parse(request.body);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const current = await loadWebSource(client, params.id, true);
      if (!current) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Web source not found." });
      }
      if (current.monitoringStatus === "archived") {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Archived web sources cannot be updated." });
      }

      let normalizedUrl: string;
      let crawlConfig: CrawlConfig;
      try {
        normalizedUrl = normalizeMonitoredWebUrl(body.startUrl ?? String(current.startUrl));
        const currentCrawlConfig = resolveWebCrawlConfig(current.crawlConfig, String(current.normalizedUrl));
        const crawlConfigInput = body.crawlConfig ?? (
          body.startUrl
            ? { ...currentCrawlConfig, allowedHosts: undefined }
            : currentCrawlConfig
        );
        crawlConfig = resolveWebCrawlConfig(crawlConfigInput, normalizedUrl);
      } catch (error) {
        await client.query("ROLLBACK");
        return reply.code(400).send({ error: error instanceof Error ? error.message : "Invalid web source URL or crawl settings." });
      }
      const monitoringStatus = body.monitoringStatus ?? String(current.monitoringStatus);
      const updated = await client.query(
        `
          UPDATE web_sources
          SET
            display_name = $2,
            start_url = $3,
            normalized_url = $4,
            monitoring_status = $5,
            check_interval_minutes = $6,
            crawl_config_json = $7,
            source_rights = $8,
            next_check_at = CASE
              WHEN $5 = 'paused' THEN NULL
              WHEN monitoring_status = 'paused' OR normalized_url IS DISTINCT FROM $4 THEN now()
              ELSE next_check_at
            END,
            updated_at = now()
          WHERE id = $1
          RETURNING ${webSourceSelection("web_sources")}
        `,
        [
          params.id,
          body.displayName ?? current.displayName,
          body.startUrl ?? current.startUrl,
          normalizedUrl,
          monitoringStatus,
          body.checkIntervalMinutes ?? current.checkIntervalMinutes,
          crawlConfig,
          body.sourceRights ?? current.sourceRights
        ]
      );
      if (monitoringStatus === "paused") {
        await cancelQueuedNonManualChecksForPause(client, params.id);
      }
      await client.query("COMMIT");
      return { webSource: updated.rows[0] };
    } catch (error) {
      await client.query("ROLLBACK");
      if (databaseConflict(error)) {
        return reply.code(409).send({ error: "A monitored web source already uses this normalized URL." });
      }
      throw error;
    } finally {
      client.release();
    }
  });

  app.delete("/api/web-sources/:id", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const archived = await client.query(
        `
          UPDATE web_sources
          SET monitoring_status = 'archived', next_check_at = NULL, updated_at = now()
          WHERE id = $1
          RETURNING ${webSourceSelection("web_sources")}
        `,
        [params.id]
      );
      if (!archived.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Web source not found." });
      }
      await client.query(
        `
          UPDATE web_source_checks
          SET status = 'cancelled', completed_at = now(), updated_at = now()
          WHERE web_source_id = $1 AND status = 'queued'
        `,
        [params.id]
      );
      await client.query("COMMIT");
      return { webSource: archived.rows[0] };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/web-sources/:id/checks", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const source = await loadWebSource(client, params.id, true);
      if (!source) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Web source not found." });
      }
      if (source.monitoringStatus === "archived") {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Archived web sources cannot be checked." });
      }
      const active = await client.query(
        `
          SELECT
            id::text,
            status,
            attempt_count AS "attemptCount",
            lease_expires_at AS "leaseExpiresAt",
            heartbeat_at AS "heartbeatAt",
            requested_at AS "requestedAt"
          FROM web_source_checks
          WHERE web_source_id = $1 AND status IN ('queued', 'processing')
          ORDER BY requested_at DESC
          LIMIT 1
        `,
        [params.id]
      );
      if (active.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Web source already has an active check.", check: active.rows[0] });
      }
      const check = await insertCheck(client, params.id, "manual", settingsFromRow(source));
      await client.query("COMMIT");
      return reply.code(202).send({ check });
    } catch (error) {
      await client.query("ROLLBACK");
      if (databaseConflict(error)) {
        return reply.code(409).send({ error: "Web source already has an active check." });
      }
      throw error;
    } finally {
      client.release();
    }
  });

  app.get("/api/web-sources/:id/checks", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const query = WebSourceCheckListQuerySchema.parse(request.query);
    if (!await loadWebSource(pool, params.id)) {
      return reply.code(404).send({ error: "Web source not found." });
    }
    const values: unknown[] = [params.id];
    const statusSql = query.status === "all" ? "" : `AND c.status = $${values.push(query.status)}`;
    const count = await pool.query(
      `SELECT COUNT(*)::int AS total FROM web_source_checks c WHERE c.web_source_id = $1 ${statusSql}`,
      values
    );
    values.push(query.limit);
    const limitParam = `$${values.length}`;
    values.push(query.offset);
    const result = await pool.query(
      `
        SELECT
          c.id::text,
          c.web_source_id::text AS "webSourceId",
          c.trigger_kind AS "triggerKind",
          c.status,
          ${webSourceCheckOperationalSelection("c")},
          c.settings_snapshot_json AS "settingsSnapshot",
          c.result_summary_json AS "resultSummary",
          c.error_message AS "errorMessage",
          c.requested_at AS "requestedAt",
          c.started_at AS "startedAt",
          c.completed_at AS "completedAt",
          c.created_at AS "createdAt",
          c.updated_at AS "updatedAt",
          sn.id::text AS "snapshotId",
          sn.source_document_id::text AS "sourceDocumentId"
        FROM web_source_checks c
        LEFT JOIN web_snapshots sn ON sn.web_source_check_id = c.id
        WHERE c.web_source_id = $1 ${statusSql}
        ORDER BY c.requested_at DESC, c.id DESC
        LIMIT ${limitParam}
        OFFSET $${values.length}
      `,
      values
    );
    return {
      checks: result.rows,
      pagination: { limit: query.limit, offset: query.offset, total: Number(count.rows[0]?.total ?? 0) }
    };
  });

  app.get("/api/web-sources/:id/snapshots", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const query = WebSourceSnapshotListQuerySchema.parse(request.query);
    if (!await loadWebSource(pool, params.id)) {
      return reply.code(404).send({ error: "Web source not found." });
    }
    const values: unknown[] = [params.id];
    const statusSql = query.status === "all" ? "" : `AND sn.status = $${values.push(query.status)}`;
    const count = await pool.query(
      `SELECT COUNT(*)::int AS total FROM web_snapshots sn WHERE sn.web_source_id = $1 ${statusSql}`,
      values
    );
    values.push(query.limit);
    const limitParam = `$${values.length}`;
    values.push(query.offset);
    const result = await pool.query(
      `
        SELECT
          sn.id::text,
          sn.web_source_id::text AS "webSourceId",
          sn.web_source_check_id::text AS "webSourceCheckId",
          sn.source_document_id::text AS "sourceDocumentId",
          sn.status,
          sn.manifest_sha256 AS "manifestSha256",
          ${webSnapshotArchiveSelection("sn")},
          sn.page_count AS "pageCount",
          sn.change_count AS "changeCount",
          sn.captured_at AS "capturedAt",
          sn.metadata_json AS metadata,
          sn.created_at AS "createdAt",
          d.original_filename AS "originalFilename",
          d.status AS "documentStatus",
          c.trigger_kind AS "triggerKind"
        FROM web_snapshots sn
        JOIN web_source_checks c ON c.id = sn.web_source_check_id
        LEFT JOIN source_documents d ON d.id = sn.source_document_id
        WHERE sn.web_source_id = $1 ${statusSql}
        ORDER BY sn.captured_at DESC, sn.id DESC
        LIMIT ${limitParam}
        OFFSET $${values.length}
      `,
      values
    );
    return {
      snapshots: result.rows,
      pagination: { limit: query.limit, offset: query.offset, total: Number(count.rows[0]?.total ?? 0) }
    };
  });

  app.get("/api/web-sources/:id/changes", async (request, reply) => {
    const params = WebSourceParamsSchema.parse(request.params);
    const query = WebSourceChangeListQuerySchema.parse(request.query);
    if (!await loadWebSource(pool, params.id)) {
      return reply.code(404).send({ error: "Web source not found." });
    }
    const values: unknown[] = [params.id];
    const where = ["ch.web_source_id = $1"];
    if (query.changeType !== "all") {
      values.push(query.changeType);
      where.push(`ch.change_type = $${values.length}`);
    }
    if (query.reviewStatus !== "all") {
      values.push(query.reviewStatus);
      where.push(`ch.review_status = $${values.length}`);
    }
    if (query.riskClass !== "all") {
      values.push(query.riskClass);
      where.push(`ch.risk_class = $${values.length}`);
    }
    if (query.safetySensitive !== "all") {
      values.push(query.safetySensitive === "true");
      where.push(`ch.safety_sensitive = $${values.length}`);
    }
    if (query.q) {
      values.push(`%${query.q}%`);
      where.push(`(
        ch.normalized_url ILIKE $${values.length}
        OR COALESCE(previous_version.title, '') ILIKE $${values.length}
        OR COALESCE(current_version.title, '') ILIKE $${values.length}
        OR ch.id::text ILIKE $${values.length}
      )`);
    }
    const whereSql = where.join(" AND ");
    const count = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM web_source_changes ch
        LEFT JOIN web_page_versions previous_version ON previous_version.id = ch.previous_page_version_id
        LEFT JOIN web_page_versions current_version ON current_version.id = ch.current_page_version_id
        WHERE ${whereSql}
      `,
      values
    );
    values.push(query.limit);
    const limitParam = `$${values.length}`;
    values.push(query.offset);
    const result = await pool.query(
      `
        SELECT
          ch.id::text,
          ch.web_source_id::text AS "webSourceId",
          ch.web_source_check_id::text AS "webSourceCheckId",
          ch.previous_snapshot_id::text AS "previousSnapshotId",
          ch.current_snapshot_id::text AS "currentSnapshotId",
          ch.normalized_url AS "normalizedUrl",
          ch.change_type AS "changeType",
          ch.previous_page_version_id::text AS "previousPageVersionId",
          ch.current_page_version_id::text AS "currentPageVersionId",
          ch.risk_class AS "riskClass",
          ch.review_status AS "reviewStatus",
          ch.safety_sensitive AS "safetySensitive",
          ch.reviewer_id::text AS "reviewerId",
          ch.reviewed_at AS "reviewedAt",
          ch.review_notes AS "reviewNotes",
          ch.change_summary_json AS "changeSummary",
          ch.created_at AS "createdAt",
          CASE WHEN reviewer.id IS NULL THEN NULL ELSE json_build_object(
            'id', reviewer.id,
            'displayName', reviewer.display_name,
            'email', reviewer.email
          ) END AS reviewer,
          previous_version.title AS "previousTitle",
          previous_version.final_url AS "previousUrl",
          previous_version.content_sha256 AS "previousContentSha256",
          current_version.title AS "currentTitle",
          current_version.final_url AS "currentUrl",
          current_version.content_sha256 AS "currentContentSha256",
          current_snapshot.captured_at AS "currentCapturedAt"
        FROM web_source_changes ch
        LEFT JOIN web_page_versions previous_version ON previous_version.id = ch.previous_page_version_id
        LEFT JOIN web_page_versions current_version ON current_version.id = ch.current_page_version_id
        JOIN web_snapshots current_snapshot ON current_snapshot.id = ch.current_snapshot_id
        LEFT JOIN reviewers reviewer ON reviewer.id = ch.reviewer_id
        WHERE ${whereSql}
        ORDER BY ch.created_at DESC, ch.id DESC
        LIMIT ${limitParam}
        OFFSET $${values.length}
      `,
      values
    );
    return {
      changes: result.rows,
      pagination: { limit: query.limit, offset: query.offset, total: Number(count.rows[0]?.total ?? 0) }
    };
  });

  app.post("/api/web-sources/:id/changes/:changeId/review", async (request, reply) => {
    const params = WebSourceChangeParamsSchema.parse(request.params);
    const body = ReviewWebSourceChangeBodySchema.parse(request.body);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const existing = await client.query(
        `
          SELECT
            id::text,
            review_status AS "reviewStatus",
            risk_class AS "riskClass",
            safety_sensitive AS "safetySensitive"
          FROM web_source_changes
          WHERE id = $1 AND web_source_id = $2
          FOR UPDATE
        `,
        [params.changeId, params.id]
      );
      const change = existing.rows[0];
      if (!change) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Web source change not found." });
      }
      if (isFinalWebSourceChangeReviewStatus(change.reviewStatus)) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Web source change already has a final review decision.", change });
      }

      const reviewer = await findOrCreateReviewer(client, {
        reviewerName: body.reviewerName,
        ...(body.reviewerEmail ? { reviewerEmail: body.reviewerEmail } : {})
      });
      const reviewed = await client.query(
        `
          UPDATE web_source_changes
          SET
            review_status = $3,
            risk_class = $4,
            safety_sensitive = $5,
            reviewer_id = $6,
            reviewed_at = now(),
            review_notes = $7
          WHERE id = $1 AND web_source_id = $2
          RETURNING
            id::text,
            web_source_id::text AS "webSourceId",
            web_source_check_id::text AS "webSourceCheckId",
            normalized_url AS "normalizedUrl",
            change_type AS "changeType",
            risk_class AS "riskClass",
            review_status AS "reviewStatus",
            safety_sensitive AS "safetySensitive",
            reviewer_id::text AS "reviewerId",
            reviewed_at AS "reviewedAt",
            review_notes AS "reviewNotes",
            change_summary_json AS "changeSummary",
            created_at AS "createdAt"
        `,
        [
          params.changeId,
          params.id,
          body.decision,
          body.riskClass ?? change.riskClass,
          body.safetySensitive ?? change.safetySensitive,
          reviewer.id,
          body.notes ?? null
        ]
      );
      const review = await client.query(
        `
          INSERT INTO web_source_change_reviews (
            web_source_change_id,
            reviewer_id,
            decision,
            notes
          )
          VALUES ($1, $2, $3, $4)
          RETURNING
            id::text,
            web_source_change_id::text AS "webSourceChangeId",
            reviewer_id::text AS "reviewerId",
            decision,
            notes,
            created_at AS "createdAt"
        `,
        [params.changeId, reviewer.id, body.decision, body.notes ?? null]
      );
      await client.query("COMMIT");
      return reply.code(201).send({
        change: reviewed.rows[0],
        review: review.rows[0],
        reviewer,
        canonicalRecordsMutated: false
      });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });
}
