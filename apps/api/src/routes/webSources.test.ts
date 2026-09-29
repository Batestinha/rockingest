import assert from "node:assert/strict";
import test from "node:test";
import Fastify from "fastify";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  CreateWebSourceBodySchema,
  UpdateWebSourceBodySchema,
  cancelQueuedNonManualChecksForPause,
  isFinalWebSourceChangeReviewStatus,
  normalizeMonitoredWebUrl,
  resolveWebCrawlConfig,
  registerWebSourceRoutes,
  webSnapshotArchiveSelection,
  webSourceCheckOperationalSelection,
  webSourceSettingsSnapshot
} = await import("./webSources.js");

class RecordingClient {
  calls: Array<{ statement: string; values: unknown[] }> = [];

  async query(statement: string, values: unknown[] = []) {
    this.calls.push({ statement, values });
    return { rowCount: 2, rows: [{ id: "one" }, { id: "two" }] };
  }
}

test("normalizes monitored HTTP URLs without discarding meaningful query parameters", () => {
  assert.equal(
    normalizeMonitoredWebUrl("HTTPS://WWW.CABODAROCA.PT:443/en_en/sector?page=2#routes"),
    "https://www.cabodaroca.pt/en_en/sector?page=2"
  );
});

test("aligns source identity by sorting query values and dropping only tracking parameters", () => {
  assert.equal(
    normalizeMonitoredWebUrl(
      "https://Example.com/a/../routes/?z=2&utm_source=newsletter&page=2&a=3&fbclid=ignored&a=1"
    ),
    "https://example.com/routes/?a=1&a=3&page=2&z=2"
  );
});

test("rejects non-web URLs and embedded credentials", () => {
  assert.throws(() => normalizeMonitoredWebUrl("file:///tmp/guide.html"), /http or https/);
  assert.throws(() => normalizeMonitoredWebUrl("https://user:secret@example.com/"), /credentials/);
  assert.throws(() => normalizeMonitoredWebUrl("https://example.com:8443/"), /standard HTTP or HTTPS port/);
  assert.throws(() => normalizeMonitoredWebUrl("/relative/path"), /absolute URL/);
});

test("applies bounded crawl defaults and restricts capture to the start host", () => {
  const config = resolveWebCrawlConfig({}, "https://www.cabodaroca.pt/");
  assert.deepEqual(config.allowedHosts, ["www.cabodaroca.pt"]);
  assert.equal(config.maxPages, 500);
  assert.equal(config.discoveryMode, "sitemap");
  assert.equal(config.followNext, true);
  assert.equal(config.captureAssets, true);
  assert.equal(config.maxAssetsPerPage, 128);
  assert.equal(config.maxAssetBytes, 134_217_728);
  assert.equal(config.maxTotalBytes, 2_147_483_648);
  assert.equal(config.maxTotalAssetBytes, 2_013_265_920);
  assert.equal(config.allowUnavailableAssetRobots, false);
  assert.equal(config.wixOriginalFallback, false);
  assert.equal(config.captureMode, "http_ssr");
  assert.throws(
    () => resolveWebCrawlConfig({ maxPages: 5001 }, "https://www.cabodaroca.pt/"),
    /less than or equal to 5000/i
  );
});

test("new URLs default to monthly sitemap monitoring and an immediate initial check", () => {
  const input = CreateWebSourceBodySchema.parse({ startUrl: "https://example.com/guide" });
  assert.equal(input.monitoringStatus, "active");
  assert.equal(input.checkIntervalMinutes, 43200);
  assert.equal(input.enqueueInitialCheck, true);
  assert.equal(input.crawlConfig.discoveryMode, "sitemap");
  assert.equal(input.crawlConfig.maxPages, 500);
});

test("web source identity and provenance cannot be edited", () => {
  assert.equal(UpdateWebSourceBodySchema.safeParse({ monitoringStatus: "paused" }).success, true);
  assert.equal(UpdateWebSourceBodySchema.safeParse({ checkIntervalMinutes: 1440 }).success, true);
  assert.equal(UpdateWebSourceBodySchema.safeParse({ startUrl: "https://other.example/" }).success, false);
  assert.equal(UpdateWebSourceBodySchema.safeParse({ sourceRights: "public" }).success, false);
});

test("does not register web-source deletion or archival", async () => {
  const app = Fastify();
  await registerWebSourceRoutes(app);
  const response = await app.inject({
    method: "DELETE",
    url: "/api/web-sources/11111111-1111-4111-8111-111111111111"
  });
  assert.equal(response.statusCode, 404);
  await app.close();
});

test("deduplicates and validates explicit allowed hosts", () => {
  const config = resolveWebCrawlConfig(
    {
      allowedHosts: ["WWW.CABODAROCA.PT", "www.cabodaroca.pt."],
      allowedAssetHosts: ["STATIC.WIXSTATIC.COM"]
    },
    "https://www.cabodaroca.pt/"
  );
  assert.deepEqual(config.allowedHosts, ["www.cabodaroca.pt"]);
  assert.deepEqual(config.allowedAssetHosts, ["static.wixstatic.com"]);
  assert.equal(resolveWebCrawlConfig({allowUnavailableAssetRobots:true},
    "https://www.cabodaroca.pt/").allowUnavailableAssetRobots,true);
  assert.equal(resolveWebCrawlConfig({wixOriginalFallback:true},
    "https://www.cabodaroca.pt/").wixOriginalFallback,true);
  assert.throws(
    () => resolveWebCrawlConfig({ allowedHosts: ["https://example.com"] }, "https://example.com/"),
    /Invalid allowed host/
  );
});

test("check settings are a frozen, explicit capture contract", () => {
  const crawlConfig = resolveWebCrawlConfig({ maxPages: 20 }, "https://example.com/guide");
  assert.deepEqual(
    webSourceSettingsSnapshot({
      startUrl: "https://example.com/guide",
      normalizedUrl: "https://example.com/guide",
      crawlConfig,
      sourceRights: "unknown"
    }),
    {
      startUrl: "https://example.com/guide",
      normalizedUrl: "https://example.com/guide",
      crawlConfig,
      sourceRights: "unknown"
    }
  );
});

test("only terminal web change reviews block a later final decision", () => {
  assert.equal(isFinalWebSourceChangeReviewStatus("pending"), false);
  assert.equal(isFinalWebSourceChangeReviewStatus("needs_context"), false);
  assert.equal(isFinalWebSourceChangeReviewStatus("approved"), true);
  assert.equal(isFinalWebSourceChangeReviewStatus("rejected"), true);
});

test("exposes check lease timing and attempt metadata without exposing lease tokens", () => {
  const selection = webSourceCheckOperationalSelection("check_row");
  assert.match(selection, /attempt_count AS "attemptCount"/);
  assert.match(selection, /lease_expires_at AS "leaseExpiresAt"/);
  assert.match(selection, /heartbeat_at AS "heartbeatAt"/);
  assert.doesNotMatch(selection, /lease_token|leaseToken/);
});

test("exposes the immutable snapshot archive hash independently of a source document", () => {
  assert.equal(webSnapshotArchiveSelection("snapshot"), 'snapshot.archive_sha256 AS "archiveSha256"');
});

test("pausing cancels queued non-manual checks and clears their complete lease tuple", async () => {
  const client = new RecordingClient();
  const cancelledCount = await cancelQueuedNonManualChecksForPause(client, "source-id");

  assert.equal(cancelledCount, 2);
  assert.equal(client.calls.length, 1);
  const call = client.calls[0];
  assert.ok(call);
  assert.deepEqual(call.values, ["source-id"]);
  assert.match(call.statement, /status = 'cancelled'/);
  assert.match(call.statement, /status = 'queued'/);
  assert.match(call.statement, /trigger_kind <> 'manual'/);
  assert.match(call.statement, /lease_token = NULL/);
  assert.match(call.statement, /lease_expires_at = NULL/);
  assert.match(call.statement, /heartbeat_at = NULL/);
});
