import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  catalogSnapshotSealedAfterDocumentLock,
  catalogSnapshotDeletionConflict,
  existingUploadDecision,
  insertImmutableUploadedDocument,
  lockDocumentForDeletion,
  webSnapshotDeletionConflict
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

test("blocks both document deletion modes for monitored web snapshot evidence", () => {
  const document = {
    sourceKind: "web_snapshot",
    webSourceId: "55555555-5555-5555-5555-555555555555",
    webSnapshotId: "66666666-6666-6666-6666-666666666666",
    metadata: {}
  };

  for (const mode of ["original_only", "document_and_ingestion_data"] as const) {
    const conflict = webSnapshotDeletionConflict(document, mode);
    assert.ok(conflict);
    assert.equal(conflict.code, "WEB_SNAPSHOT_EVIDENCE_IMMUTABLE");
    assert.equal(conflict.requestedMode, mode);
    assert.equal(conflict.webSourceId, document.webSourceId);
    assert.equal(conflict.webSnapshotId, document.webSnapshotId);
    assert.match(conflict.message, /cannot be deleted through the document API/i);
  }
});

test("uses immutable capture metadata as a deletion guard if a snapshot join is unavailable", () => {
  const conflict = webSnapshotDeletionConflict(
    {
      sourceKind: "web_snapshot",
      metadata: {
        webSourceId: "77777777-7777-7777-7777-777777777777",
        webSnapshotId: "88888888-8888-8888-8888-888888888888"
      }
    },
    "original_only"
  );

  assert.ok(conflict);
  assert.equal(conflict.webSourceId, "77777777-7777-7777-7777-777777777777");
  assert.equal(conflict.webSnapshotId, "88888888-8888-8888-8888-888888888888");
});

test("also guards an inconsistent document that is linked to a monitored snapshot", () => {
  const conflict = webSnapshotDeletionConflict(
    {
      sourceKind: "file_upload",
      webSnapshotId: "99999999-9999-9999-9999-999999999999",
      metadata: {}
    },
    "document_and_ingestion_data"
  );
  assert.ok(conflict);
  assert.equal(conflict.code, "WEB_SNAPSHOT_EVIDENCE_IMMUTABLE");
});

test("keeps generic deletion available for ordinary file-upload documents", () => {
  assert.equal(
    webSnapshotDeletionConflict({ sourceKind: "file_upload", metadata: {} }, "original_only"),
    null
  );
});

test("blocks both deletion modes before filesystem I/O when Catalog sealed the source", () => {
  for (const mode of ["original_only", "document_and_ingestion_data"] as const) {
    const conflict = catalogSnapshotDeletionConflict({ catalogSnapshotSealed: true }, mode);
    assert.ok(conflict);
    assert.equal(conflict.code, "CATALOG_SOURCE_EVIDENCE_IMMUTABLE");
    assert.equal(conflict.requestedMode, mode);
  }
  assert.equal(catalogSnapshotDeletionConflict({ catalogSnapshotSealed: false }, "original_only"), null);
});

test("checks Catalog sealing in a fresh statement after the document lock", async () => {
  const document = { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", sourceKind: "file_upload" };
  const client = new ScriptedClient([
    { rowCount: 1, rows: [document] },
    { rowCount: 1, rows: [{ catalogSnapshotSealed: true }] }
  ]);

  assert.deepEqual(await lockDocumentForDeletion(client, document.id), {
    ...document,
    catalogSnapshotSealed: true
  });
  assert.equal(client.calls.length, 2);
  assert.match(client.calls[0]?.statement ?? "", /FOR UPDATE OF d/u);
  assert.doesNotMatch(client.calls[0]?.statement ?? "", /catalog_proposal_snapshots/u);
  assert.match(client.calls[1]?.statement ?? "", /SELECT EXISTS/u);
  assert.match(client.calls[1]?.statement ?? "", /catalog_proposal_snapshots/u);
  assert.deepEqual(client.calls[1]?.values, [document.id]);

  const directClient = new ScriptedClient([{
    rowCount: 1,
    rows: [{ catalogSnapshotSealed: false }]
  }]);
  assert.equal(await catalogSnapshotSealedAfterDocumentLock(directClient, document.id), false);
});
