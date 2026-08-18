import assert from "node:assert/strict";
import { constants } from "node:fs";
import { lstat, open, realpath } from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import pg from "pg";

const databaseUrl = process.env.DATABASE_URL;
const storageRoot = process.env.STORAGE_DIR ?? "/app/storage";
if (!databaseUrl) {
  throw new Error("DATABASE_URL is required");
}
if (storageRoot !== "/app/storage") {
  throw new Error("The restored storage verifier requires STORAGE_DIR=/app/storage");
}

const rootStat = await lstat(storageRoot);
assert.equal(rootStat.isDirectory(), true, "the storage root must be a directory");
assert.equal(rootStat.isSymbolicLink(), false, "the storage root may not be a symlink");
const canonicalRoot = await realpath(storageRoot);

async function openContainedRegularFile(storagePath) {
  assert.equal(typeof storagePath, "string");
  assert.ok(storagePath.startsWith("/app/storage/"), `unrecognized storage path ${JSON.stringify(storagePath)}`);
  const relativePath = storagePath.slice("/app/storage/".length);
  assert.ok(relativePath.length > 0 && !relativePath.includes("\0"), "storage path is empty or invalid");
  const components = relativePath.split(path.sep);
  assert.ok(
    components.every((component) => component.length > 0 && component !== "." && component !== ".."),
    `storage path contains a non-canonical component: ${storagePath}`
  );
  let componentPath = storageRoot;
  for (const [index, component] of components.entries()) {
    componentPath = path.join(componentPath, component);
    const componentStat = await lstat(componentPath);
    assert.equal(componentStat.isSymbolicLink(), false, `storage path contains a symlink: ${storagePath}`);
    if (index < components.length - 1) {
      assert.equal(componentStat.isDirectory(), true, `storage path ancestor is not a directory: ${storagePath}`);
    }
  }
  const candidate = path.resolve(storageRoot, relativePath);
  assert.ok(candidate.startsWith(`${path.resolve(storageRoot)}${path.sep}`), "storage path escapes the root");
  const candidateStat = await lstat(candidate);
  assert.equal(candidateStat.isSymbolicLink(), false, `storage path is a symlink: ${storagePath}`);
  assert.equal(candidateStat.isFile(), true, `storage path is not a regular file: ${storagePath}`);
  const canonicalCandidate = await realpath(candidate);
  assert.ok(canonicalCandidate.startsWith(`${canonicalRoot}${path.sep}`), "canonical storage path escapes the root");
  return open(candidate, constants.O_RDONLY | constants.O_NOFOLLOW);
}

async function verifyFile(storagePath, expectedSha256 = null) {
  const handle = await openContainedRegularFile(storagePath);
  try {
    const digest = createHash("sha256").update(await handle.readFile()).digest("hex");
    if (expectedSha256 !== null) {
      assert.match(expectedSha256, /^[0-9a-f]{64}$/u);
      assert.equal(digest, expectedSha256, `storage digest mismatch for ${storagePath}`);
    }
    return digest;
  } finally {
    await handle.close();
  }
}

const pool = new pg.Pool({ connectionString: databaseUrl, max: 1 });
const client = await pool.connect();
const observed = new Set();
try {
  const sourceDocuments = await client.query(
    `
      SELECT id::text, storage_path, sha256
      FROM source_documents
      WHERE NOT (metadata ? 'originalDeletedAt')
      ORDER BY id
    `
  );
  for (const row of sourceDocuments.rows) {
    await verifyFile(row.storage_path, row.sha256);
    observed.add(`source_document:${row.id}`);
  }

  const webFiles = await client.query(
    `
      SELECT 'web_page_content:' || id::text AS ref, content_storage_path AS storage_path,
             content_sha256 AS sha256
      FROM web_page_versions
      UNION ALL
      SELECT 'web_page_screenshot:' || id::text, screenshot_storage_path, screenshot_sha256
      FROM web_page_versions
      WHERE screenshot_storage_path IS NOT NULL
      UNION ALL
      SELECT 'web_snapshot_manifest:' || id::text, manifest_storage_path, manifest_sha256
      FROM web_snapshots
      UNION ALL
      SELECT 'web_snapshot_archive:' || snapshot.id::text,
             snapshot.archive_storage_path, snapshot.archive_sha256
      FROM web_snapshots snapshot
      LEFT JOIN source_documents document ON document.id = snapshot.source_document_id
      WHERE snapshot.archive_storage_path IS NOT NULL
        AND NOT COALESCE(document.metadata ? 'originalDeletedAt', false)
      ORDER BY ref
    `
  );
  for (const row of webFiles.rows) {
    await verifyFile(row.storage_path, row.sha256);
    observed.add(row.ref);
  }

  const referencedFiles = await client.query(
    `
      SELECT 'source_page:' || id::text AS ref, image_storage_path AS storage_path
      FROM source_pages WHERE image_storage_path IS NOT NULL
      UNION ALL
      SELECT 'source_asset:' || id::text, storage_path FROM source_assets
      UNION ALL
      SELECT 'extraction_artifact:' || id::text, storage_path
      FROM extraction_artifacts WHERE storage_path IS NOT NULL
      UNION ALL
      SELECT 'topo_image:' || id::text, storage_path FROM topo_images
      ORDER BY ref
    `
  );
  for (const row of referencedFiles.rows) {
    await verifyFile(row.storage_path);
    observed.add(row.ref);
  }

  assert.ok(observed.has("source_document:10000000-0000-4000-8000-000000000001"));
  assert.ok(observed.has("source_page:10000000-0000-4000-8000-000000000003"));
  assert.ok(observed.has("extraction_artifact:10000000-0000-4000-8000-000000000004"));
  process.stdout.write(`verified ${observed.size} restored storage references\n`);
} finally {
  client.release();
  await pool.end();
}
