import assert from "node:assert/strict";
import test from "node:test";
import Fastify from "fastify";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  existingUploadDecision,
  insertImmutableUploadedDocument,
  registerDocumentRoutes
} = await import("./documents.js");

type QueryResult = { rowCount: number | null; rows: Record<string, unknown>[] };

class ScriptedClient {
  readonly calls: Array<{ statement: string; values: unknown[] }> = [];

  constructor(private readonly results: QueryResult[]) {}

  async query(statement: string, values: unknown[] = []): Promise<QueryResult> {
    this.calls.push({ statement, values });
    const result = this.results.shift();
    if (!result) {
      throw new Error(`Unexpected query: ${statement}`);
    }
    return result;
  }
}

const input = {
  originalFilename: "guide.pdf",
  mediaType: "application/pdf",
  sha256: "a".repeat(64),
  storagePath: "/storage/originals/immutable-guide.pdf",
  sizeBytes: 1234
};

test("inserts a new logical file upload without an update-on-conflict path", async () => {
  const document = {
    id: "11111111-1111-1111-1111-111111111111",
    sourceKind: "file_upload",
    status: "queued",
    metadata: { sizeBytes: 1234 }
  };
  const client = new ScriptedClient([{ rowCount: 1, rows: [document] }]);

  const result = await insertImmutableUploadedDocument(client, input);

  assert.deepEqual(result, { document, created: true });
  assert.equal(client.calls.length, 1);
  const insertCall = client.calls[0];
  assert.ok(insertCall);
  assert.match(insertCall.statement, /'file_upload'/);
  assert.match(insertCall.statement, /ON CONFLICT \(sha256\) WHERE source_kind = 'file_upload' DO NOTHING/);
  assert.doesNotMatch(insertCall.statement, /DO UPDATE|UPDATE\s+source_documents/i);
  assert.deepEqual(insertCall.values, [
    input.originalFilename,
    input.mediaType,
    input.sha256,
    input.storagePath,
    { sizeBytes: input.sizeBytes }
  ]);
});

test("deduplicates only against an identical existing file upload without mutating it", async () => {
  const existingDocument = {
    id: "22222222-2222-2222-2222-222222222222",
    originalFilename: "original-name.pdf",
    sourceKind: "file_upload",
    status: "processed",
    metadata: { sizeBytes: 1234, provenanceMarker: "preserve-me" },
    storagePath: "/storage/originals/original-path.pdf"
  };
  const client = new ScriptedClient([
    { rowCount: 0, rows: [] },
    { rowCount: 1, rows: [existingDocument] }
  ]);

  const result = await insertImmutableUploadedDocument(client, input);

  assert.deepEqual(result, { document: existingDocument, created: false });
  assert.equal(client.calls.length, 2);
  const lookupCall = client.calls[1];
  assert.ok(lookupCall);
  assert.match(lookupCall.statement, /WHERE d\.sha256 = \$1/);
  assert.match(lookupCall.statement, /d\.source_kind = 'file_upload'/);
  assert.match(lookupCall.statement, /FOR UPDATE OF d/);
  assert.equal(
    client.calls.some(({ statement }) => /DO UPDATE|UPDATE\s+source_documents/i.test(statement)),
    false
  );
});

test("allows a new file-upload logical source when the same bytes also back a web snapshot", async () => {
  const fileUploadDocument = {
    id: "44444444-4444-4444-4444-444444444444",
    sourceKind: "file_upload",
    sha256: input.sha256,
    status: "queued",
    metadata: { sizeBytes: input.sizeBytes }
  };
  // PostgreSQL's partial unique index ignores web_snapshot rows, so the INSERT
  // succeeds and no existing-row lookup is needed.
  const client = new ScriptedClient([{ rowCount: 1, rows: [fileUploadDocument] }]);

  const result = await insertImmutableUploadedDocument(client, input);

  assert.deepEqual(result, { document: fileUploadDocument, created: true });
  assert.equal(client.calls.length, 1);
  const insertCall = client.calls[0];
  assert.ok(insertCall);
  assert.match(insertCall.statement, /WHERE source_kind = 'file_upload'/);
});

test("reuses an existing file upload but explicitly conflicts with a web snapshot", () => {
  assert.deepEqual(existingUploadDecision({ sourceKind: "file_upload", metadata: {} }), { kind: "reuse" });

  const webSnapshotDecision = existingUploadDecision({
    sourceKind: "web_snapshot",
    status: "processed",
    metadata: { webSnapshotId: "33333333-3333-3333-3333-333333333333" }
  });
  assert.equal(webSnapshotDecision.kind, "conflict");
  if (webSnapshotDecision.kind === "conflict") {
    assert.equal(webSnapshotDecision.code, "SOURCE_SHA_KIND_CONFLICT");
    assert.match(webSnapshotDecision.message, /immutable web snapshot/i);
  }
});

test("does not silently replace an explicitly deleted immutable original", () => {
  for (const originalDeletedAt of ["2026-08-10T14:00:00Z", null]) {
    const decision = existingUploadDecision({
      sourceKind: "file_upload",
      metadata: { originalDeletedAt }
    });
    assert.equal(decision.kind, "conflict");
    if (decision.kind === "conflict") {
      assert.equal(decision.code, "SOURCE_ORIGINAL_DELETED");
    }
  }
});

test("does not register a document or original deletion route", async () => {
  const app = Fastify();
  await registerDocumentRoutes(app);
  const response = await app.inject({
    method: "DELETE",
    url: "/api/documents/11111111-1111-4111-8111-111111111111"
  });
  assert.equal(response.statusCode, 404);
  await app.close();
});
