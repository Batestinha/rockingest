import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { CandidatePayloadSchema } from "@climbing-guide/core";
import {
  PromotionBlockedError,
  promoteCandidate,
  type QueryClient
} from "./candidates.js";

const sourceDocumentId = "11111111-1111-1111-1111-111111111111";
const sourcePageId = "22222222-2222-2222-2222-222222222222";

class RecordingClient implements QueryClient {
  calls: Array<{ statement: string; values: unknown[] }> = [];

  constructor(private readonly options: { existingPromotion?: boolean } = {}) {}

  async query(statement: string, values: unknown[] = []): Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }> {
    this.calls.push({ statement, values });

    if (statement.includes("FROM review_decisions") && statement.includes("canonical_table")) {
      return this.options.existingPromotion
        ? { rowCount: 1, rows: [{ canonicalTable: "routes", canonicalId: "33333333-3333-3333-3333-333333333333" }] }
        : { rowCount: 0, rows: [] };
    }

    if (statement.includes("SELECT id") && statement.includes("FROM areas")) {
      return { rowCount: 0, rows: [] };
    }
    if (statement.includes("SELECT id") && statement.includes("FROM crags")) {
      return { rowCount: 0, rows: [] };
    }
    if (statement.includes("SELECT id") && statement.includes("FROM sectors")) {
      return { rowCount: 0, rows: [] };
    }
    if (statement.includes("SELECT id") && statement.includes("FROM walls")) {
      return { rowCount: 0, rows: [] };
    }
    if (statement.includes("SELECT id") && statement.includes("FROM routes")) {
      return { rowCount: 0, rows: [] };
    }

    if (statement.includes("INSERT INTO routes")) {
      return { rowCount: 1, rows: [{ id: "44444444-4444-4444-4444-444444444444" }] };
    }
    if (statement.includes("INSERT INTO source_citations")) {
      return { rowCount: 1, rows: [] };
    }

    return { rowCount: 1, rows: [] };
  }
}

function routeCandidate() {
  const sourceText = "1 Midnight Arete 6B+ 25m";
  const payload = CandidatePayloadSchema.parse({
    entityType: "sport_route",
    name: {
      value: "Midnight Arete",
      citation: {
        sourceDocumentId,
        sourcePageId,
        pageNumber: 1,
        sourceUrl: "https://example.com/routes",
        capturedAt: "2026-08-10T09:30:00Z",
        snapshotSha256: "a".repeat(64),
        contentSha256: "b".repeat(64),
        semanticSha256: "c".repeat(64),
        sourceLocator: { kind: "html_table_cell", rowIndex: 1, column: "name" },
        sourceText,
        confidence: 0.9
      }
    },
    grade: {
      raw: "6B+",
      value: "6b+",
      citation: { sourceDocumentId, sourcePageId, pageNumber: 1, sourceText, confidence: 0.88 }
    },
    lengthMeters: {
      raw: "25m",
      value: 25,
      citation: { sourceDocumentId, sourcePageId, pageNumber: 1, sourceText, confidence: 0.8 }
    }
  });

  return {
    id: "55555555-5555-5555-5555-555555555555",
    sourceDocumentId,
    sourcePageId,
    entityType: "sport_route",
    payload,
    sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 1, sourceText, confidence: 0.75 }]
  };
}

describe("candidate promotion", () => {
  it("promotes a sport route into canonical routes with citations", async () => {
    const client = new RecordingClient();
    const result = await promoteCandidate(client, routeCandidate());

    assert.deepEqual(result, {
      canonicalTable: "routes",
      canonicalId: "44444444-4444-4444-4444-444444444444",
      promoted: true
    });

    const routeInsert = client.calls.find((call) => call.statement.includes("INSERT INTO routes"));
    assert.ok(routeInsert);
    assert.equal(routeInsert.values[4], "sport");
    assert.equal(routeInsert.values[5], "Midnight Arete");
    assert.equal(routeInsert.values[6], "6B+");
    assert.equal(routeInsert.values[8], "6b+");
    assert.equal(routeInsert.values[9], 25);

    const citationInserts = client.calls.filter((call) => call.statement.includes("INSERT INTO source_citations"));
    assert.ok(citationInserts.length >= 3);
    assert.ok(citationInserts.some((call) => call.values[5] === "name"));
    assert.ok(citationInserts.some((call) => call.values[5] === "grade"));
    assert.ok(citationInserts.every((call) => call.values[0] === "routes"));
    assert.ok(citationInserts.every((call) => call.values[1] === "44444444-4444-4444-4444-444444444444"));
    const nameCitation = citationInserts.find((call) => call.values[5] === "name");
    assert.ok(nameCitation);
    assert.equal(nameCitation.values[9], "https://example.com/routes");
    assert.equal(nameCitation.values[11], "a".repeat(64));
    assert.equal(nameCitation.values[12], "b".repeat(64));
    assert.equal(nameCitation.values[13], "c".repeat(64));
    assert.deepEqual(nameCitation.values[14], { kind: "html_table_cell", rowIndex: 1, column: "name" });
  });

  it("reuses an existing review promotion without inserting duplicates", async () => {
    const client = new RecordingClient({ existingPromotion: true });
    const result = await promoteCandidate(client, routeCandidate());

    assert.deepEqual(result, {
      canonicalTable: "routes",
      canonicalId: "33333333-3333-3333-3333-333333333333",
      promoted: false
    });
    assert.equal(client.calls.some((call) => call.statement.includes("INSERT INTO routes")), false);
    assert.equal(client.calls.some((call) => call.statement.includes("INSERT INTO source_citations")), false);
  });

  it("blocks sector promotion when the required crag is absent", async () => {
    const client = new RecordingClient();
    const payload = CandidatePayloadSchema.parse({
      entityType: "sector",
      name: { value: "Main Wall" }
    });

    await assert.rejects(
      () =>
        promoteCandidate(client, {
          id: "66666666-6666-6666-6666-666666666666",
          sourceDocumentId,
          sourcePageId,
          entityType: "sector",
          payload,
          sourceCitations: []
        }),
      PromotionBlockedError
    );
  });
});
