import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import http from "node:http";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

const required = process.env.ROCKINGEST_UPLOAD_HTTP_TEST_REQUIRED === "1";
const digest = (value) => createHash("sha256").update(value).digest("hex");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(predicate, message, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  do { if (await predicate()) return; await sleep(20); } while (Date.now() < deadline);
  assert.fail(message);
}

test("actual upload socket preserves checkpoints, owner/CSRF gates, immutable bytes and exact completion replay", {
  skip: !required && "requires the bounded isolated HTTP/database lane", timeout: 90_000
}, async () => {
  const repository = process.env.ROCKINGEST_UPLOAD_HTTP_ROOT ?? process.cwd();
  const require = createRequire(path.join(repository, "apps/api/package.json"));
  const Fastify = require("fastify"); const pg = require("pg");
  const module = (relative) => import(pathToFileURL(path.join(repository, relative)).href);
  assert.ok(process.env.DATABASE_URL, "The isolated database URL must be explicit");
  const connection = new URL(process.env.DATABASE_URL); connection.pathname = "/postgres";
  const admin = new pg.Pool({ connectionString: connection.toString(), max: 2 });
  const databaseName = `upload_http_test_${randomUUID().replaceAll("-", "")}`;
  await admin.query(`CREATE DATABASE ${databaseName}`); connection.pathname = `/${databaseName}`;
  process.env.DATABASE_URL = connection.toString();
  const storage = await mkdtemp(path.join(process.env.ROCKINGEST_TEST_STORAGE_ROOT ?? "/tmp", "upload-http-"));
  process.env.STORAGE_DIR = storage;
  const database = new pg.Pool({ connectionString: connection.toString(), max: 8 });
  const probe = new pg.Client({ connectionString: connection.toString() });
  let app; let closeGlobalDatabase; const sockets = new Set();
  try {
    const { findMigrationDirectory, runMigrationLedger } = await module("apps/api/dist/migrationLedger.js");
    const locker = await database.connect(); const migrator = await database.connect(); let migrations;
    try { migrations = await runMigrationLedger(locker, migrator, await findMigrationDirectory()); }
    finally { locker.release(); migrator.release(); }
    assert.equal(migrations.applied.length, 38); assert.equal(migrations.applied.at(-1), "038_priority_ingestion_checkpoints.sql");
    const { SOURCE_UPLOAD_CHUNK_BYTES } = await module("packages/core/dist/index.js");
    const { ResumableUploadService } = await module("apps/api/dist/resumableUploadService.js");
    const { resumableUploadPath } = await module("apps/api/dist/resumableUploadFiles.js");
    const { registerResumableUploadRoutes } = await module("apps/api/dist/routes/resumableUploads.js");
    const { registerWorkspaceFacadeHooks, workspaceFacadeRewriteUrl } = await module("apps/api/dist/workspaceFacade.js");
    const { registerInternalMutationAuthorization } = await module("apps/api/dist/internalAuthorization.js");
    const { TopomareBrowserUpstream } = await module("apps/api/dist/topomareBrowser.js");
    ({ closeDb: closeGlobalDatabase } = await module("apps/api/dist/db.js"));
    const origin = "https://rockingest.topomare.de"; const owner = randomUUID(); const other = randomUUID();
    const authorizations = [];
    const platform = new TopomareBrowserUpstream({ provider: "platform", origin: "https://platform.topomare.test", browserOrigins: [origin],
      fetcher: async (url, options) => {
        const headers = new Headers(options?.headers); const cookie = headers.get("cookie") ?? "";
        const token = /__Host-topomare-session=([^;]+)/u.exec(cookie)?.[1];
        const userId = token === "owner-fixture" ? owner : token === "other-fixture" || token === "revoked-fixture" ? other : null;
        const pathname = new URL(String(url)).pathname;
        authorizations.push({ pathname, userId, csrf: headers.get("x-topomare-csrf") });
        if (!userId) return Response.json({ authenticated: false }, { status: 401 });
        if (pathname === "/v1/auth/session") return Response.json({ authenticated: true, user: { id: userId, displayName: "Isolated upload reviewer" } });
        assert.equal(pathname, "/v1/integrations/climbing-ingest/operation-authorization");
        if (token === "revoked-fixture") return Response.json({ authorized: false }, { status: 403 });
        return Response.json({ schemaVersion: 1, authorized: true, applicationKey: "climbing-ingest", permissionKey: "climbing_ingest.operate", topomareUserId: userId, accountStatus: "ACTIVE" });
      } });
    app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl, logger: false, requestTimeout: 10_000 });
    await registerWorkspaceFacadeHooks(app, { platform, database });
    await registerInternalMutationAuthorization(app, "isolated-internal-token");
    await registerResumableUploadRoutes(app, new ResumableUploadService(database, storage));
    await app.listen({ host: "127.0.0.1", port: 0 }); const address = app.server.address(); assert.ok(address && typeof address === "object");
    await probe.connect();
    const defaultHeaders = { host: "rockingest.topomare.de", origin, cookie: "__Host-topomare-session=owner-fixture; __Host-topomare-csrf=fixture-csrf", "x-topomare-csrf": "fixture-csrf" };
    const headersFor = (body, overrides = {}) => ({ ...defaultHeaders, ...(body === undefined ? {} : { "content-type": Buffer.isBuffer(body) ? "application/octet-stream" : "application/json",
      "content-length": Buffer.byteLength(Buffer.isBuffer(body) ? body : JSON.stringify(body)) }), ...overrides });
    const send = (method, route, body, overrides = {}) => new Promise((resolve, reject) => {
      const request = http.request({ host: "127.0.0.1", port: address.port, method, path: route, headers: headersFor(body, overrides), agent: false }, (response) => {
        const parts = []; let size = 0;
        response.on("data", (part) => { size += part.length; if (size > 1024 * 1024) response.destroy(new Error("Unbounded test response")); else parts.push(part); });
        response.on("error", reject); response.on("end", () => {
          const text = Buffer.concat(parts).toString("utf8");
          try { resolve({ status: response.statusCode, body: text ? JSON.parse(text) : null, headers: response.headers }); } catch (error) { reject(error); }
        });
      });
      sockets.add(request); request.once("close", () => sockets.delete(request));
      request.setTimeout(10_000, () => request.destroy(new Error("HTTP qualification timeout"))); request.on("error", reject);
      request.end(body === undefined ? undefined : Buffer.isBuffer(body) ? body : JSON.stringify(body));
    });
    const chunks = [Buffer.alloc(SOURCE_UPLOAD_CHUNK_BYTES, 65), Buffer.alloc(SOURCE_UPLOAD_CHUNK_BYTES, 66), Buffer.alloc(12_345, 67)];
    chunks[0].write("%PDF-1.7\nIsolated source upload HTTP fixture\n");
    const hash = createHash("sha256"); chunks.forEach((part) => hash.update(part)); const wholeSha256 = hash.digest("hex");
    const sizeBytes = chunks.reduce((sum, part) => sum + part.length, 0);
    const manifest = { fileName: "socket-fixture.pdf", mediaType: "application/pdf", sizeBytes, chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES,
      chunkSha256s: chunks.map(digest), expectedSha256: wholeSha256 };
    const create = { requestId: randomUUID(), manifest }; const base = "/api/workspace/v1/uploads";
    const noCsrf = await send("POST", base, create, { "x-topomare-csrf": "wrong" }); assert.equal(noCsrf.status, 403); assert.equal(noCsrf.body.error, "csrf_mismatch");
    const wrongOrigin = await send("POST", base, create, { origin: "https://elsewhere.test" }); assert.equal(wrongOrigin.status, 403);
    const revoked = await send("POST", base, create, { cookie: "__Host-topomare-session=revoked-fixture; __Host-topomare-csrf=fixture-csrf" }); assert.equal(revoked.status, 403);
    const forged = await send("POST", base, { ...create, ownerUserId: other }); assert.equal(forged.status, 400);
    assert.equal((await database.query("SELECT count(*)::int AS n FROM source_upload_sessions")).rows[0].n, 0);
    const created = await send("POST", base, create); assert.equal(created.status, 200, JSON.stringify(created.body));
    const uploadId = created.body.uploadId; const upload = `${base}/${uploadId}`;
    assert.equal(created.headers["cache-control"], "no-store"); assert.equal(created.body.committedBytes, 0);
    const replayCreate = await send("POST", base, create); assert.equal(replayCreate.status, 200); assert.equal(replayCreate.body.uploadId, uploadId);
    const ownerMismatch = { cookie: "__Host-topomare-session=other-fixture; __Host-topomare-csrf=fixture-csrf" };
    for (const [method, route] of [["GET", upload], ["POST", `${upload}/complete`], ["POST", `${upload}/cancel`]]) assert.equal((await send(method, route, undefined, ownerMismatch)).status, 404);
    assert.equal((await send("PUT", `${upload}/chunks/0`, chunks[0].subarray(0, 32), { ...ownerMismatch, "x-upload-sha256": manifest.chunkSha256s[0] })).status, 404);
    assert.equal((await send("POST", "/api/source-uploads", create, { authorization: "Bearer isolated-internal-token" })).status, 401);
    assert.equal((await send("POST", `${upload}/complete`)).body.code, "upload_incomplete");
    const put = (index, bytes = chunks[index]) => send("PUT", `${upload}/chunks/${index * SOURCE_UPLOAD_CHUNK_BYTES}`, bytes, { "x-upload-sha256": manifest.chunkSha256s[index] });
    const first = await put(0); assert.equal(first.status, 200, JSON.stringify(first.body)); assert.equal(first.body.committedBytes, SOURCE_UPLOAD_CHUNK_BYTES);
    const deniedChunk = await send("PUT", `${upload}/chunks/${SOURCE_UPLOAD_CHUNK_BYTES}`, chunks[1].subarray(0, 32), { "x-upload-sha256": manifest.chunkSha256s[1], "x-topomare-csrf": "wrong" });
    assert.equal(deniedChunk.status, 403);
    const stagingPath = await resumableUploadPath(storage, uploadId);
    // Disconnect after the writer has observed a partial second chunk. The exact
    // durable checkpoint and all first-chunk bytes must survive the socket error.
    const interrupted = http.request({ host: "127.0.0.1", port: address.port, method: "PUT", path: `${upload}/chunks/${SOURCE_UPLOAD_CHUNK_BYTES}`, agent: false,
      headers: headersFor(chunks[1], { "x-upload-sha256": manifest.chunkSha256s[1] }) });
    sockets.add(interrupted); const closed = new Promise((resolve) => interrupted.once("close", () => { sockets.delete(interrupted); resolve(); })); interrupted.on("error", () => undefined);
    interrupted.on("response", (response) => response.resume()); interrupted.write(chunks[1].subarray(0, 512 * 1024));
    await until(async () => (await stat(stagingPath)).size > SOURCE_UPLOAD_CHUNK_BYTES, "The actual stream never reached its partial-chunk writer");
    interrupted.destroy(new Error("Simulated client disconnect")); await closed;
    await until(async () => (await stat(stagingPath)).size === SOURCE_UPLOAD_CHUNK_BYTES, "Interrupted chunk did not trim its uncommitted tail");
    await until(async () => {
      const acquired = (await probe.query("SELECT pg_try_advisory_lock(hashtextextended('workspace-browser-upload',0)) AS acquired")).rows[0].acquired;
      if (acquired) await probe.query("SELECT pg_advisory_unlock(hashtextextended('workspace-browser-upload',0))");
      return acquired;
    }, "Interrupted HTTP request leaked the upload facade lease");
    const checkpoint = await send("GET", upload); assert.equal(checkpoint.status, 200); assert.equal(checkpoint.body.committedBytes, SOURCE_UPLOAD_CHUNK_BYTES);
    assert.equal(digest(await readFile(stagingPath)), manifest.chunkSha256s[0]);
    const repeatedFirst = await put(0); assert.equal(repeatedFirst.status, 200); assert.equal(repeatedFirst.body.committedBytes, SOURCE_UPLOAD_CHUNK_BYTES);
    const second = await put(1); assert.equal(second.status, 200); assert.equal(second.body.committedBytes, SOURCE_UPLOAD_CHUNK_BYTES * 2);
    const corrupt = Buffer.from(chunks[2]); corrupt[corrupt.length - 1] ^= 1;
    const rejected = await put(2, corrupt); assert.equal(rejected.status, 409); assert.equal(rejected.body.code, "chunk_checksum_mismatch");
    assert.equal((await stat(stagingPath)).size, SOURCE_UPLOAD_CHUNK_BYTES * 2);
    const finalChunk = await put(2); assert.equal(finalChunk.status, 200); assert.equal(finalChunk.body.committedBytes, sizeBytes);
    const completed = await send("POST", `${upload}/complete`); assert.equal(completed.status, 200, JSON.stringify(completed.body));
    const exactReplay = await send("POST", `${upload}/complete`); assert.equal(exactReplay.status, 200); assert.deepEqual(exactReplay.body, completed.body);
    assert.equal(completed.body.verifiedSha256, wholeSha256);
    const document = (await database.query("SELECT * FROM source_documents")).rows[0]; assert.equal(document.sha256, wholeSha256);
    assert.equal((await database.query("SELECT count(*)::int AS n FROM source_documents")).rows[0].n, 1);
    assert.equal((await database.query("SELECT count(*)::int AS n FROM ingestion_runs")).rows[0].n, 1);
    assert.equal(digest(await readFile(document.storage_path)), wholeSha256);
    const file = await stat(document.storage_path); assert.equal(file.size, sizeBytes); assert.equal(file.mode & 0o777, 0o400); assert.equal(file.nlink, 1);
    assert.equal((await send("GET", upload)).body.status, "completed");
    assert.equal((await send("POST", `${upload}/cancel`)).status, 409);
    const audits = (await database.query("SELECT topomare_user_id,action,resource_id FROM workspace_audit_events ORDER BY occurred_at,id")).rows;
    assert.ok(audits.length >= 8); assert.ok(audits.every((row) => row.topomare_user_id === owner && row.resource_id === uploadId));
    assert.equal(audits.filter((row) => row.action === "source.upload.complete").length, 2);
    assert.ok(authorizations.filter((call) => call.pathname.endsWith("/operation-authorization")).length >= 20, "Each authorized request needs a fresh permission projection");
    const sourceHashes = {};
    for (const relative of ["apps/api/src/workspaceFacade.ts", "apps/api/src/routes/resumableUploads.ts", "apps/api/src/resumableUploadService.ts", "apps/api/src/resumableUploadFiles.ts",
      "apps/api/dist/workspaceFacade.js", "apps/api/dist/routes/resumableUploads.js", "apps/api/dist/resumableUploadService.js", "apps/api/dist/resumableUploadFiles.js"]) sourceHashes[relative] = digest(await readFile(path.join(repository, relative)));
    const report = { schemaVersion: "rockingest-upload-http-qualification.v1", sizeBytes, chunks: chunks.length, sha256: wholeSha256,
      actualSocket: true, actualService: true, actualDatabase: true, migrationCount: 37, platform: "controlled strict response projections; real browser authorization client and guards",
      interruptionCheckpoint: SOURCE_UPLOAD_CHUNK_BYTES, retryAndCompletionReplay: true, ownerAndCsrfDenials: true,
      documents: 1, ingestionRuns: 1, auditEvents: audits.length, maximumRssBytes: process.resourceUsage().maxRSS * 1024, sourceHashes };
    if (process.env.ROCKINGEST_UPLOAD_HTTP_REPORT) await writeFile(process.env.ROCKINGEST_UPLOAD_HTTP_REPORT, JSON.stringify(report, null, 2));
    process.stdout.write(`Actual HTTP upload: ${sizeBytes} bytes / ${chunks.length} chunks; interruption, owner/CSRF denial, checksum rollback and completion replay passed\n`);
  } finally {
    for (const request of sockets) request.destroy();
    if (app) await app.close(); await probe.end().catch(() => undefined); if (closeGlobalDatabase) await closeGlobalDatabase(); await database.end();
    await admin.query(`DROP DATABASE ${databaseName} WITH (FORCE)`); await admin.end(); await rm(storage, { recursive: true, force: true });
  }
});
