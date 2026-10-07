import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const sql = await readFile(
  new URL("../../../db/migrations/029_immutable_source_artifacts.sql", import.meta.url),
  "utf8"
);

test("source immutability guards cover originals, rendered evidence, and web snapshots", () => {
  for (const trigger of [
    "source_documents_original_immutable",
    "source_pages_immutable",
    "source_assets_immutable",
    "extraction_artifacts_immutable",
    "rendered_page_tables_immutable",
    "web_snapshots_immutable",
    "web_snapshot_pages_immutable",
    "web_page_versions_immutable",
    "web_sources_identity_immutable"
  ]) {
    assert.match(sql, new RegExp(`CREATE TRIGGER ${trigger}\\b`, "u"));
  }
  assert.match(sql, /OLD\.source_document_id IS NULL[\s\S]+NEW\.source_document_id IS NOT NULL/u);
  assert.match(sql, /OLD\.metadata IS DISTINCT FROM NEW\.metadata/u);
  assert.match(sql, /OLD\.normalized_url IS DISTINCT FROM NEW\.normalized_url/u);
  assert.match(sql, /OLD\.source_rights IS DISTINCT FROM NEW\.source_rights/u);
  assert.doesNotMatch(sql, /DROP\s+TABLE|TRUNCATE/u);
});
