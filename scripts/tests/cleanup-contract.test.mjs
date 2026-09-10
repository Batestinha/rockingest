import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const cleanup = await readFile(
  new URL("../../ops/production/cleanup-rockingest.sh", import.meta.url),
  "utf8"
);

test("host cleanup is dry-run by default and targets only exact Rockingest artifacts", () => {
  assert.match(cleanup, /apply=false/u);
  assert.match(cleanup, /\[\[ \$\{1:-\} == --apply \]\]/u);
  assert.match(cleanup, /\/opt\/topomare\/rockingest/u);
  assert.match(cleanup, /rockingest-\(database\|api\|web\|gateway\|ingestion\|web-capture\|automation\)@sha256/u);
  assert.match(cleanup, /migration\|runtime-access\|backup/u);
  assert.match(cleanup, /previous-retired-at/u);
  assert.match(cleanup, /incident-holds/u);
  assert.match(cleanup, /automation_git_volume=topomare-rockingest-automation-git-v1/u);
  assert.match(cleanup, /topomare\.release/u);
});

test("host cleanup contains no global or provenance cleanup primitive", () => {
  assert.doesNotMatch(cleanup, /docker\s+(?:system|volume|builder)\s+prune/u);
  assert.doesNotMatch(cleanup, /git\s+(?:clean|reset|branch)/u);
  assert.doesNotMatch(cleanup, /rm\s+-rf\s+--?\s+(?:\/|\$HOME|~)/u);
  assert.doesNotMatch(cleanup, /climbing-guide-ingest[^\n]*(?:rm|find)/u);
});
