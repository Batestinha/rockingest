import assert from "node:assert/strict";
import test from "node:test";
import { CandidatePayloadSchema, SourceCitationSchema } from "./schemas.js";

test("keeps source-backed direct area and sector hierarchy through candidate validation", () => {
  const siteSector = CandidatePayloadSchema.parse({
    entityType: "sector",
    name: { value: "Ultramar" },
    areaName: { value: "Biscaia" }
  });
  const route = CandidatePayloadSchema.parse({
    entityType: "sport_route",
    name: { value: "Gangbang Lucky Luke" },
    areaName: { value: "Biscaia" },
    sectorName: { value: "Ultramar" }
  });
  assert.deepEqual(siteSector, {
    entityType: "sector", name: { value: "Ultramar" }, areaName: { value: "Biscaia" }
  });
  assert.deepEqual(route, {
    entityType: "sport_route", name: { value: "Gangbang Lucky Luke" },
    areaName: { value: "Biscaia" }, sectorName: { value: "Ultramar" },
    gradeSystem: "french_sport"
  });
});

test("preserves immutable web citation provenance", () => {
  const snapshotSha256 = "a".repeat(64);
  const contentSha256 = "b".repeat(64);
  const semanticSha256 = "c".repeat(64);
  const citation = SourceCitationSchema.parse({
    sourceDocumentId: "11111111-1111-4111-8111-111111111111",
    sourcePageId: "22222222-2222-4222-8222-222222222222",
    pageNumber: 3,
    sourceUrl: "https://www.cabodaroca.pt/en_en/sector?page=2",
    capturedAt: "2026-08-10T09:30:00+00:00",
    snapshotSha256,
    contentSha256,
    semanticSha256,
    sourceLocator: {
      kind: "html_table_cell",
      tableKey: "routes",
      rowIndex: 4,
      cssSelector: "#routes tbody tr:nth-child(5) td:nth-child(3)"
    },
    sourceText: "Midnight Arete 6b+"
  });

  assert.equal(citation.sourceUrl, "https://www.cabodaroca.pt/en_en/sector?page=2");
  assert.equal(citation.snapshotSha256, snapshotSha256);
  assert.equal(citation.contentSha256, contentSha256);
  assert.equal(citation.semanticSha256, semanticSha256);
  assert.deepEqual(citation.sourceLocator, {
    kind: "html_table_cell",
    tableKey: "routes",
    rowIndex: 4,
    cssSelector: "#routes tbody tr:nth-child(5) td:nth-child(3)"
  });
});

test("rejects malformed immutable web citation hashes", () => {
  assert.throws(() => SourceCitationSchema.parse({ snapshotSha256: "not-a-sha" }));
});
