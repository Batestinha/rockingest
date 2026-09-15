import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { CandidatePayloadSchema } from "@topomare/rockingest-core";
import { z } from "zod";
import {
  CatalogProposalApiClient,
  CatalogPublicationError,
  CatalogPublicationService,
  catalogPublicationInternals,
  type DbClient
} from "./catalogPublication.js";
import {
  TopomareBrowserError,
  type TopomareBrowserRequestContext,
  TopomareBrowserUpstream
} from "./topomareBrowser.js";

const finalStampProposalId = "11111111-1111-4111-8111-111111111111";
const finalDecisionId = "22222222-2222-4222-8222-222222222222";
const candidateId = "33333333-3333-4333-8333-333333333333";
const ingestionRunId = "44444444-4444-4444-8444-444444444444";
const sourceDocumentId = "55555555-5555-4555-8555-555555555555";
const sourcePageId = "66666666-6666-4666-8666-666666666666";
const finalReviewerId = "77777777-7777-4777-8777-777777777777";
const submittedByUserId = finalReviewerId;
const differentAuthorizedUserId = "88888888-8888-4888-8888-888888888888";
const snapshotId = "99999999-9999-4999-8999-999999999999";
const centralProposalId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const webSnapshotId = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const webSourceId = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
const webSourceCheckId = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const webSnapshotPageId = "ffffffff-ffff-4fff-8fff-ffffffffffff";
const webPageVersionId = "abababab-abab-4bab-8bab-abababababab";
const sourceSha256 = "b".repeat(64);
const browserContext: TopomareBrowserRequestContext = {
  host: "rockingest.topomare.de",
  expectedOrigin: "https://rockingest.topomare.de",
  origin: "https://rockingest.topomare.de",
  cookie: "__Host-topomare-session=session-token; __Host-topomare-csrf=csrf-token",
  csrf: "csrf-token",
  browserAuthorizationPresent: false
};

function topomareUpstream(fetcher: typeof fetch, provider: "platform" | "rockdb"): TopomareBrowserUpstream {
  return new TopomareBrowserUpstream({
    provider,
    origin: provider === "platform" ? "https://platform.topomare.test" : "https://rockdb.topomare.test",
    browserOrigins: ["https://rockingest.topomare.de"],
    fetcher
  });
}

function catalogClient(fetcher: typeof fetch): CatalogProposalApiClient {
  return new CatalogProposalApiClient(
    topomareUpstream(fetcher, "platform"),
    topomareUpstream(fetcher, "rockdb")
  );
}

function submissionAuthorization(userId = submittedByUserId): Response {
  return new Response(JSON.stringify({
    schemaVersion: 1,
    authorized: true,
    applicationKey: "climbing-ingest",
    permissionKey: "climbing_ingest.submit",
    accountStatus: "ACTIVE",
    topomareUserId: userId
  }), { status: 200, headers: { "content-type": "application/json" } });
}

function browserSession(userId = submittedByUserId): Response {
  return new Response(JSON.stringify({
    authenticated: true,
    user: { id: userId, displayName: "Catalog reviewer" }
  }), { status: 200, headers: { "content-type": "application/json" } });
}

const reviewedArea = CandidatePayloadSchema.parse({
  entityType: "area",
  name: {
    value: "Serra Azul",
    citation: {
      sourceDocumentId,
      sourcePageId,
      pageNumber: 12,
      sourceText: "Serra Azul"
    }
  }
});

function finalStampRow(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    finalStampProposalId,
    proposalStatus: "applied",
    finalizedAt: "2026-08-17T12:00:00.000000Z",
    finalReviewerId,
    proposedDecision: {
      candidateId,
      decision: "approved",
      rationale: "The cited heading exactly matches the reviewed area.",
      checkedCitations: true,
      riskClass: "low",
      requiresHuman: false
    },
    safetyReport: {},
    finalDecisionId,
    finalDecision: "approved",
    finalDecisionEditedPayload: null,
    finalDecisionNotes: "Human final stamp.",
    candidateId,
    ingestionRunId,
    sourceDocumentId,
    sourcePageId,
    entityType: "area",
    rawPayload: reviewedArea,
    normalizedPayload: {
      extractionSource: "deterministic",
      parserVersion: "worker-heuristic-v2"
    },
    sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 12, sourceText: "Serra Azul" }],
    candidateReviewState: "approved",
    documentFilename: "serra-azul.pdf",
    documentMediaType: "application/pdf",
    documentSha256: sourceSha256,
    documentStoragePath: "/storage/source/serra-azul.pdf",
    documentSourceRights: "personal_use",
    documentSourceKind: "file_upload",
    documentCapturedAt: "2026-07-31T08:30:00.000000Z",
    documentCreatedAt: "2026-08-01T09:00:00.000000Z",
    documentMetadata: {},
    webSnapshot: null,
    webSnapshotPage: null,
    pageNumber: 12,
    pageText: "Serra Azul\nBouldering",
    pageArtifact: { parserVersion: "worker-heuristic-v2", warnings: [] },
    artifacts: [{
      id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
      artifactType: "page_parse",
      extractorName: "deterministic",
      extractorVersion: "worker-heuristic-v2",
      payload: { page: 12, regions: ["heading"] },
      confidence: 0.94,
      createdAt: new Date("2026-08-01T09:01:00.000Z")
    }],
    ...overrides
  };
}

class PublicationDb implements DbClient {
  calls: Array<{ statement: string; values: unknown[] }> = [];
  snapshot: Record<string, unknown> | null = null;
  receipt: Record<string, unknown> | null = null;
  released = false;

  async query(statement: string, values: unknown[] = []) {
    this.calls.push({ statement, values });
    if (statement === "BEGIN" || statement === "COMMIT" || statement === "ROLLBACK") {
      return { rowCount: null, rows: [] };
    }
    if (statement.includes("pg_advisory_lock") || statement.includes("pg_advisory_unlock")) {
      return { rowCount: 1, rows: [{ locked: true }] };
    }
    if (statement.includes("FROM catalog_proposal_snapshots s")) {
      return this.snapshot
        ? { rowCount: 1, rows: [{ ...this.snapshot, ...(this.receipt ?? {}) }] }
        : { rowCount: 0, rows: [] };
    }
    if (statement.includes("FROM codex_candidate_decision_proposals p")) {
      return { rowCount: 1, rows: [finalStampRow()] };
    }
    if (statement.includes("INSERT INTO catalog_proposal_snapshots")) {
      this.snapshot = {
        snapshotId,
        finalStampProposalId: values[0],
        finalDecisionId: values[1],
        candidateId: values[2],
        ingestionRunId: values[3],
        sourcePageId: values[4],
        sourceDocumentId: values[5],
        sourceDocumentKind: values[6],
        sourceDocumentSha256: values[7],
        sourceDocumentCapturedAt: values[8],
        webSnapshotId: values[9],
        webSnapshotManifestSha256: values[10],
        webSnapshotArchiveSha256: values[11],
        webSnapshotPageId: values[12],
        webPageVersionId: values[13],
        submittedByUserId: values[14],
        sourceVersion: values[15],
        idempotencyKey: values[16],
        envelope: JSON.parse(values[17] as string),
        envelopeCanonicalJson: values[18],
        envelopeSha256: values[19],
        evidence: JSON.parse(values[20] as string),
        evidenceCanonicalJson: values[21],
        evidenceSha256: values[22],
        centralProposalId: null,
        centralState: null,
        centralPayloadSha256: null,
        centralCreated: null
      };
      return { rowCount: 1, rows: [{ snapshotId }] };
    }
    if (statement.includes("INSERT INTO catalog_proposal_submission_receipts")) {
      this.receipt = {
        centralProposalId: values[1],
        centralState: values[2],
        centralPayloadSha256: values[3],
        centralCreated: values[4]
      };
      return { rowCount: 1, rows: [] };
    }
    if (statement.includes("INSERT INTO catalog_proposal_audit_events")) {
      return { rowCount: 1, rows: [] };
    }
    throw new Error(`Unexpected SQL in test: ${statement}`);
  }

  release(): void {
    this.released = true;
  }
}

describe("climbing ingest Catalog publication", () => {
  it("seals raw, normalized and edited table conditions without promoting a variant into the scalar grade", async () => {
    const tableContext = {
      subsector: "North wall", style: "Deep water solo", type: "Traverse",
      gradeVariants: [
        { columnIndex: 1, header: "Grade wet", rawValue: "6A+", grade: "6A+" },
        { columnIndex: 2, header: "Grade dry", rawValue: "7A", grade: "7A" },
        { columnIndex: 3, header: "Source repeat", rawValue: "=" }
      ]
    };
    const rawPayload = { entityType: "boulder_problem", name: { value: "North Face" }, tableContext };
    const editedPayload = { ...rawPayload, name: { value: "North Face (reviewed spelling)" } };
    const normalizedPayload = { extractionSource: "deterministic", tableContext };
    const publication = await catalogPublicationInternals.buildPublication(
      { query: async () => ({ rowCount: 1, rows: [finalStampRow({ entityType: "boulder_problem", rawPayload, normalizedPayload,
        finalDecision: "edited", candidateReviewState: "edited", finalDecisionEditedPayload: editedPayload })] }) },
      finalStampProposalId, { selection: { visibility: "MEMBERS", boulderCatalogEntityId: sourceDocumentId } }, submittedByUserId
    );
    const db = new PublicationDb();
    const sealed = await catalogPublicationInternals.sealSnapshot(db, publication, submittedByUserId);
    const candidate = sealed.evidence.candidate;
    const reviewedPayload = CandidatePayloadSchema.parse(candidate.reviewedPayload);
    assert.ok(reviewedPayload.entityType === "boulder_problem");
    assert.deepEqual(candidate.rawPayload, rawPayload);
    assert.deepEqual(candidate.normalizedPayload, normalizedPayload);
    assert.deepEqual(reviewedPayload.tableContext, tableContext);
    assert.deepEqual(reviewedPayload.name, editedPayload.name);
    assert.equal("grade" in reviewedPayload, false);
    assert.equal("gradeValue" in sealed.envelope.changes[0]!, false);
    assert.equal("tableContext" in sealed.envelope.changes[0]!, false);
    assert.equal(sealed.evidenceSha256, catalogPublicationInternals.sha256(sealed.evidence));
    assert.deepEqual(JSON.parse(sealed.evidenceCanonicalJson).candidate.reviewedPayload.tableContext, tableContext);
  });

  it("derives Catalog changes from reviewed values and rejects unsupported coercions", () => {
    const area = catalogPublicationInternals.catalogChange(candidateId, reviewedArea, {
      visibility: "MEMBERS"
    });
    assert.deepEqual(area, {
      entityKind: "PLACE",
      localRef: `candidate:${candidateId}`,
      placeKind: "AREA",
      name: "Serra Azul",
      aliases: [],
      visibility: "MEMBERS"
    });

    const sportRoute = CandidatePayloadSchema.parse({
      entityType: "sport_route",
      name: { value: "Linha do Sol" },
      grade: { value: "6c" }
    });
    assert.throws(
      () => catalogPublicationInternals.catalogChange(candidateId, sportRoute, { visibility: "PRIVATE" }),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "unsupported_entity_type"
    );
  });

  it("requires hierarchy mappings and derives boulder-problem facts from the reviewed payload", () => {
    const problem = CandidatePayloadSchema.parse({
      entityType: "boulder_problem",
      name: { value: "Moon Board" },
      grade: { value: "7A" },
      description: { value: "Start matched on the rail." }
    });
    assert.throws(
      () => catalogPublicationInternals.catalogChange(candidateId, problem, { visibility: "PUBLIC" }),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "invalid_mapping"
    );
    assert.deepEqual(
      catalogPublicationInternals.catalogChange(candidateId, problem, {
        visibility: "PUBLIC",
        boulderCatalogEntityId: sourceDocumentId
      }),
      {
        entityKind: "PROBLEM",
        localRef: `candidate:${candidateId}`,
        boulder: { kind: "CATALOG", catalogEntityId: sourceDocumentId },
        name: "Moon Board",
        gradeSystem: "font_boulder",
        gradeValue: "7A",
        description: "Start matched on the rail.",
        visibility: "PUBLIC"
      }
    );
  });

  it("sends one exact authenticated envelope and rejects non-contract receipts", async () => {
    const requests: Array<{ input: string | URL | Request; init?: RequestInit }> = [];
    const fetcher: typeof fetch = async (input, init) => {
      requests.push({ input, ...(init ? { init } : {}) });
      if (String(input).endsWith("/v1/auth/session")) {
        return browserSession();
      }
      if (String(input).endsWith("/v1/integrations/climbing-ingest/submission-authorization")) {
        return submissionAuthorization();
      }
      const envelope = JSON.parse(String(init?.body));
      return new Response(JSON.stringify({
        id: centralProposalId,
        state: "SUBMITTED",
        payloadSha256: catalogPublicationInternals.sha256(envelope),
        created: true
      }), { status: 201, headers: { "content-type": "application/json" } });
    };
    const client = catalogClient(fetcher);
    const publication = await catalogPublicationInternals.buildPublication(
      { query: async () => ({ rowCount: 1, rows: [finalStampRow()] }) },
      finalStampProposalId,
      { selection: { visibility: "MEMBERS" } },
      submittedByUserId
    );
    const authorized = await client.authorizeSubmission(browserContext);
    assert.equal(authorized.topomareUserId, submittedByUserId);
    const response = await client.submit(publication.envelope, browserContext);
    assert.equal(response.id, centralProposalId);
    assert.equal(String(requests[0]?.input), "https://platform.topomare.test/v1/auth/session");
    assert.equal(requests[0]?.init?.method, "GET");
    assert.equal(String(requests[1]?.input), "https://platform.topomare.test/v1/integrations/climbing-ingest/submission-authorization");
    assert.equal(String(requests[2]?.input), "https://rockdb.topomare.test/v1/catalog/proposals");
    const submittedHeaders = new Headers(requests[2]?.init?.headers);
    assert.equal(submittedHeaders.get("authorization"), null);
    assert.equal(submittedHeaders.get("host"), browserContext.host);
    assert.equal(submittedHeaders.get("origin"), browserContext.origin);
    assert.equal(submittedHeaders.get("cookie"), browserContext.cookie);
    assert.equal(submittedHeaders.get("x-topomare-csrf"), browserContext.csrf);
    assert.equal(JSON.parse(String(requests[2]?.init?.body)).sourceSystem, "CLIMBING_INGEST");
    assert.equal(
      JSON.parse(String(requests[2]?.init?.body)).provenance[0].observedAt,
      "2026-07-31T08:30:00.000000Z"
    );
    await assert.rejects(
      () => client.submit(publication.envelope, { ...browserContext, browserAuthorizationPresent: true }),
      (error: unknown) => error instanceof TopomareBrowserError
        && error.code === "browser_authorization_forbidden"
    );
    const invalidReceipt = catalogClient(async () => (
      new Response(JSON.stringify({ id: centralProposalId, state: "UNKNOWN" }), {
        status: 201,
        headers: { "content-type": "application/json" }
      })
    ));
    await assert.rejects(
      () => invalidReceipt.submit(publication.envelope, browserContext),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "central_response_invalid"
    );
    assert.throws(() => new TopomareBrowserUpstream({
      provider: "rockdb",
      origin: "http://api.topomare.test",
      browserOrigins: ["https://rockingest.topomare.de"],
      fetcher
    }));
    assert.throws(() => new TopomareBrowserUpstream({
      provider: "rockdb",
      origin: "https://api.topomare.test/path",
      browserOrigins: ["https://rockingest.topomare.de"],
      fetcher
    }));
  });

  it("allows the public Central mapping only for an exact locally receipted replay", async () => {
    const publication = await catalogPublicationInternals.buildPublication(
      { query: async () => ({ rowCount: 1, rows: [finalStampRow()] }) },
      finalStampProposalId,
      { selection: { visibility: "MEMBERS" } },
      submittedByUserId
    );
    const queries: Array<{ statement: string; values: unknown[] }> = [];
    let released = false;
    let receipted = true;
    const service = new CatalogPublicationService({
      async connect() {
        return {
          async query(statement: string, values: unknown[] = []) {
            queries.push({ statement, values });
            return { rowCount: receipted ? 1 : 0, rows: receipted ? [{ exists: 1 }] : [] };
          },
          release() { released = true; }
        };
      }
    }, catalogClient(async (input) => {
      if (String(input).endsWith("/v1/auth/session")) return browserSession();
      assert.match(String(input), /submission-authorization$/u);
      return submissionAuthorization();
    }));

    assert.equal(
      await service.exactReceiptedReplayBody(publication.envelope, browserContext),
      catalogPublicationInternals.canonicalJson(publication.envelope)
    );
    assert.equal(released, true);
    assert.match(queries[0]?.statement ?? "", /JOIN catalog_proposal_submission_receipts/u);
    assert.equal(queries[0]?.values[0], submittedByUserId);
    assert.equal(queries[0]?.values[1], publication.envelope.idempotencyKey);
    assert.equal(queries[0]?.values[3], catalogPublicationInternals.canonicalJson(publication.envelope));

    receipted = false;
    assert.equal(await service.exactReceiptedReplayBody(publication.envelope, browserContext), null);
    assert.equal(
      await service.exactReceiptedReplayBody({
        ...publication.envelope,
        submittedByUserId: differentAuthorizedUserId
      }, browserContext),
      null
    );
  });

  it("seals exact monitored-web capture, manifest, archive, and page-version provenance", async () => {
    const capturedAt = "2026-08-14T10:11:12.123456Z";
    const publication = await catalogPublicationInternals.buildPublication(
      {
        query: async () => ({
          rowCount: 1,
          rows: [finalStampRow({
            documentFilename: "serra-azul-web-snapshot.tar.zst",
            documentMediaType: "application/vnd.topomare.web-snapshot+tar+zstd",
            documentSourceKind: "web_snapshot",
            documentCapturedAt: capturedAt,
            documentCreatedAt: "2026-08-14T10:12:00.000000Z",
            webSnapshot: {
              id: webSnapshotId,
              webSourceId,
              webSourceCheckId,
              status: "completed",
              manifestSha256: "a".repeat(64),
              archiveSha256: sourceSha256,
              capturedAt,
              metadata: {
                schemaVersion: "climbing-web-snapshot-v1",
                canonicalUrl: "https://example.test/serra-azul"
              }
            },
            webSnapshotPage: {
              id: webSnapshotPageId,
              webPageVersionId,
              pageKey: "https://example.test/serra-azul",
              sourceUrl: "https://example.test/serra-azul",
              sourceTitle: "Serra Azul",
              contentSha256: "c".repeat(64),
              semanticSha256: "d".repeat(64),
              changeFingerprintSha256: "e".repeat(64),
              capturedAt
            }
          })]
        })
      },
      finalStampProposalId,
      { selection: { visibility: "MEMBERS" } },
      submittedByUserId
    );

    assert.equal(publication.envelope.provenance[0]?.observedAt, capturedAt);
    const citation = JSON.parse(publication.envelope.provenance[0]?.citation ?? "null") as Record<string, unknown>;
    assert.equal(citation.sourceKind, "web_snapshot");
    assert.equal(citation.webSnapshotId, webSnapshotId);
    assert.equal(citation.webSnapshotManifestSha256, "a".repeat(64));
    assert.equal(citation.webSnapshotArchiveSha256, sourceSha256);
    assert.equal(citation.webSnapshotPageId, webSnapshotPageId);
    assert.equal(citation.webPageVersionId, webPageVersionId);
    assert.equal((publication.evidence.webSnapshot as Record<string, unknown>).archiveSha256, sourceSha256);
    assert.equal((publication.evidence.webSnapshotPage as Record<string, unknown>).contentSha256, "c".repeat(64));
    assert.equal(publication.sourceBinding.webSnapshotId, webSnapshotId);

    await assert.rejects(
      () => catalogPublicationInternals.buildPublication(
        {
          query: async () => ({
            rowCount: 1,
            rows: [finalStampRow({
              documentSourceKind: "web_snapshot",
              webSnapshot: {
                id: webSnapshotId,
                webSourceId,
                webSourceCheckId,
                status: "completed",
                manifestSha256: "a".repeat(64),
                archiveSha256: "f".repeat(64),
                capturedAt: "2026-07-31T08:30:00.000000Z",
                metadata: {}
              },
              webSnapshotPage: null
            })]
          })
        },
        finalStampProposalId,
        { selection: { visibility: "MEMBERS" } },
        submittedByUserId
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "not_finalized"
    );
  });

  it("seals source evidence once, records two audit events, and replays idempotently", async () => {
    const db = new PublicationDb();
    let centralCalls = 0;
    let authorizationCalls = 0;
    const fetcher: typeof fetch = async (input, init) => {
      if (String(input).endsWith("/v1/auth/session")) {
        return browserSession();
      }
      if (String(input).endsWith("/v1/integrations/climbing-ingest/submission-authorization")) {
        authorizationCalls += 1;
        return submissionAuthorization();
      }
      centralCalls += 1;
      const envelope = JSON.parse(String(init?.body));
      return new Response(JSON.stringify({
        id: centralProposalId,
        state: "SUBMITTED",
        payloadSha256: catalogPublicationInternals.sha256(envelope),
        created: centralCalls === 1
      }), { status: centralCalls === 1 ? 201 : 200, headers: { "content-type": "application/json" } });
    };
    const service = new CatalogPublicationService(
      { connect: async () => db },
      catalogClient(fetcher)
    );
    const body = { selection: { visibility: "MEMBERS" } };
    const created = await service.submit(finalStampProposalId, body, browserContext);
    const replayed = await service.submit(finalStampProposalId, body, browserContext);

    assert.equal(created.replayed, false);
    assert.equal(replayed.replayed, true);
    assert.equal(created.snapshotId, snapshotId);
    assert.equal(replayed.centralProposalId, centralProposalId);
    assert.equal(centralCalls, 2);
    assert.equal(authorizationCalls, 2);
    assert.equal(db.calls.filter((call) => call.statement.includes("pg_advisory_lock")).length, 2);
    assert.equal(db.calls.filter((call) => call.statement.includes("INSERT INTO catalog_proposal_snapshots")).length, 1);
    assert.equal(db.calls.filter((call) => call.statement.includes("INSERT INTO catalog_proposal_submission_receipts")).length, 1);
    assert.equal(db.calls.filter((call) => call.statement.includes("INSERT INTO catalog_proposal_audit_events")).length, 2);
    assert.equal(db.released, true);

    assert.ok(db.snapshot);
    const sealedSnapshot = structuredClone(db.snapshot);
    const corruptions: Array<(snapshot: Record<string, unknown>) => void> = [
      (snapshot) => { snapshot.evidenceSha256 = "f".repeat(64); },
      (snapshot) => { snapshot.finalStampProposalId = sourceDocumentId; },
      (snapshot) => { snapshot.candidateId = sourceDocumentId; },
      (snapshot) => { snapshot.sourcePageId = sourceDocumentId; },
      (snapshot) => { snapshot.envelopeCanonicalJson = `${String(snapshot.envelopeCanonicalJson)} `; }
    ];
    for (const corrupt of corruptions) {
      db.snapshot = structuredClone(sealedSnapshot);
      corrupt(db.snapshot);
      await assert.rejects(
        () => service.submit(finalStampProposalId, body, browserContext),
        (error: unknown) => error instanceof CatalogPublicationError && error.code === "snapshot_conflict"
      );
    }
    assert.equal(centralCalls, 2);
    assert.equal(authorizationCalls, 2 + corruptions.length);
  });

  it("authenticates and authorizes centrally before connecting to or sealing the local database", async () => {
    let connections = 0;
    const serviceForStatus = (status: number) => new CatalogPublicationService(
        {
          connect: async () => {
            connections += 1;
            return new PublicationDb();
          }
        },
        catalogClient(async () => (
          new Response(JSON.stringify({ error: status === 401 ? "unauthorized" : "permission_denied" }), {
            status,
            headers: { "content-type": "application/json" }
          })
        ))
      );

    await assert.rejects(
      () => serviceForStatus(401).submit(
        finalStampProposalId,
        { selection: { visibility: "MEMBERS" } },
        browserContext
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "authentication_required"
    );
    await assert.rejects(
      () => serviceForStatus(403).submit(
        finalStampProposalId,
        { selection: { visibility: "MEMBERS" } },
        browserContext
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "permission_denied"
    );
    assert.equal(connections, 0);

    const crossCheckService = new CatalogPublicationService(
      {
        connect: async () => {
          connections += 1;
          return new PublicationDb();
        }
      },
      catalogClient(async (input) => (
        String(input).endsWith("/v1/auth/session")
          ? browserSession()
          : submissionAuthorization()
      ))
    );
    await assert.rejects(
      () => crossCheckService.submit(
        finalStampProposalId,
        { selection: { visibility: "MEMBERS" } },
        browserContext,
        differentAuthorizedUserId
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "central_response_invalid"
    );
    assert.equal(connections, 0);

    await assert.rejects(
      () => serviceForStatus(403).submit(
        finalStampProposalId,
        { submittedByUserId, selection: { visibility: "MEMBERS" } },
        browserContext
      ),
      (error: unknown) => error instanceof z.ZodError
    );
    assert.equal(connections, 0);
  });

  it("fails closed when the Final Stamp is incomplete or belongs to another human", async () => {
    await assert.rejects(
      () => catalogPublicationInternals.buildPublication(
        { query: async () => ({ rowCount: 1, rows: [finalStampRow({ finalizedAt: null })] }) },
        finalStampProposalId,
        { selection: { visibility: "PRIVATE" } },
        submittedByUserId
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "not_finalized"
    );

    await assert.rejects(
      () => catalogPublicationInternals.buildPublication(
        { query: async () => ({ rowCount: 1, rows: [finalStampRow()] }) },
        finalStampProposalId,
        { selection: { visibility: "PRIVATE" } },
        differentAuthorizedUserId
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "permission_denied"
    );
  });

  it("refuses to seal a source whose immutable original bytes were deleted", async () => {
    for (const originalDeletedAt of ["2026-08-18T12:00:00Z", null]) {
      await assert.rejects(
        () => catalogPublicationInternals.buildPublication(
          {
            query: async () => ({
              rowCount: 1,
              rows: [finalStampRow({
                documentMetadata: { originalDeletedAt }
              })]
            })
          },
          finalStampProposalId,
          { selection: { visibility: "PRIVATE" } },
          submittedByUserId
        ),
        (error: unknown) => error instanceof CatalogPublicationError && error.code === "not_finalized"
      );
    }
  });

  it("keeps the sealed retry evidence without recording a receipt when the central payload digest differs", async () => {
    const db = new PublicationDb();
    const service = new CatalogPublicationService(
      { connect: async () => db },
      catalogClient(async (input) => (
        String(input).endsWith("/v1/auth/session")
          ? browserSession()
          : String(input).endsWith("/v1/integrations/climbing-ingest/submission-authorization")
          ? submissionAuthorization()
          : new Response(JSON.stringify({
              id: centralProposalId,
              state: "SUBMITTED",
              payloadSha256: "c".repeat(64),
              created: true
            }), { status: 201, headers: { "content-type": "application/json" } })
      ))
    );
    await assert.rejects(
      () => service.submit(
        finalStampProposalId,
        { selection: { visibility: "MEMBERS" } },
        browserContext
      ),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "central_response_invalid"
    );
    assert.ok(db.snapshot);
    assert.equal(db.receipt, null);
    assert.equal(db.calls.filter((call) => call.statement.includes("INSERT INTO catalog_proposal_snapshots")).length, 1);
    assert.equal(db.calls.filter((call) => call.statement.includes("INSERT INTO catalog_proposal_submission_receipts")).length, 0);
  });
});
