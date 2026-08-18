import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ingestApi,
  SessionSchema,
  SubmissionAuthorizationSchema
} from "./api.js";

const proposalId = "11111111-1111-4111-8111-111111111111";
const snapshotId = "22222222-2222-4222-8222-222222222222";
const centralProposalId = "33333333-3333-4333-8333-333333333333";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("browser API boundary", () => {
  it("strictly validates the session and ACTIVE submission projection", () => {
    expect(SessionSchema.parse({
      authenticated: true,
      user: { id: proposalId, displayName: "Reviewer" }
    }).user.id).toBe(proposalId);
    expect(SubmissionAuthorizationSchema.parse({
      schemaVersion: 1,
      authorized: true,
      applicationKey: "climbing-ingest",
      permissionKey: "climbing_ingest.submit",
      topomareUserId: proposalId,
      accountStatus: "ACTIVE"
    }).topomareUserId).toBe(proposalId);
    expect(() => SubmissionAuthorizationSchema.parse({
      schemaVersion: 1,
      authorized: true,
      applicationKey: "climbing-ingest",
      permissionKey: "climbing_ingest.submit",
      topomareUserId: proposalId,
      accountStatus: "SUSPENDED"
    })).toThrow();
  });

  it("submits only same-origin credentials with the readable CSRF cookie", async () => {
    vi.stubGlobal("document", { cookie: "other=x; __Host-topomare-csrf=csrf%20value" });
    let capturedUrl: RequestInfo | URL | undefined;
    let capturedInit: RequestInit | undefined;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      capturedUrl = input;
      capturedInit = init;
      return new Response(JSON.stringify({
        snapshotId,
        centralProposalId,
        centralState: "SUBMITTED",
        envelopeSha256: "a".repeat(64),
        replayed: false
      }), { status: 201, headers: { "content-type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetcher);

    await ingestApi.submit(proposalId, { visibility: "MEMBERS" });

    expect(fetcher).toHaveBeenCalledOnce();
    expect(capturedUrl).toBe(`/api/review/catalog-proposals/${proposalId}/submit`);
    expect(capturedInit).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: {
        "content-type": "application/json",
        "x-topomare-csrf": "csrf value"
      }
    });
    expect(capturedInit?.headers).not.toHaveProperty("authorization");
  });

  it("fails closed when the CSRF cookie is duplicated", async () => {
    vi.stubGlobal("document", {
      cookie: "__Host-topomare-csrf=one; __Host-topomare-csrf=two"
    });
    vi.stubGlobal("fetch", vi.fn());

    await expect(ingestApi.submit(proposalId, { visibility: "PRIVATE" }))
      .rejects.toMatchObject({ code: "csrf_cookie_missing", status: 403 });
    expect(fetch).not.toHaveBeenCalled();
  });
});
