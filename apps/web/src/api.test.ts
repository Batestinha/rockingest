import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ConfigurationAuthorizationSchema,
  FinalStampMutationSchema,
  ingestApi,
  OperationAuthorizationSchema,
  ReviewProposalSchema,
  ReviewAuthorizationSchema,
  SessionSchema,
  SubmissionAuthorizationSchema,
  ViewAuthorizationSchema
} from "./api.js";

const proposalId = "11111111-1111-4111-8111-111111111111";
const snapshotId = "22222222-2222-4222-8222-222222222222";
const centralProposalId = "33333333-3333-4333-8333-333333333333";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("browser API boundary", () => {
  it('binds account deletion to an exact confirmation, revision and CSRF token',async()=>{
    vi.stubGlobal('document',{cookie:'__Host-topomare-csrf=csrf'});
    const fetch=vi.fn(async()=>new Response(JSON.stringify({id:proposalId,state:'removed',revision:8}),{status:200}));vi.stubGlobal('fetch',fetch);
    await ingestApi.removeAgentConnection(proposalId,7);
    expect(fetch).toHaveBeenCalledWith(`/api/workspace/v1/agent-connections/${proposalId}`,expect.objectContaining({method:'DELETE',
      headers:expect.objectContaining({'x-topomare-csrf':'csrf'}),body:JSON.stringify({expectedRevision:7,confirmConnectionId:proposalId})}));
  });
  it("strictly validates a persisted immutable Catalog receipt", () => {
    const receipt = ReviewProposalSchema.shape.submissionReceipt.parse({
      snapshotId,
      centralProposalId,
      centralState: "SUBMITTED",
      envelopeSha256: "a".repeat(64),
      centralPayloadSha256: "a".repeat(64),
      centralCreated: true,
      submittedAt: "2026-09-07T10:00:00.000Z"
    });

    expect(receipt?.centralProposalId).toBe(centralProposalId);
    expect(() => ReviewProposalSchema.shape.submissionReceipt.parse({
      ...receipt,
      centralPayloadSha256: "not-a-digest"
    })).toThrow();
  });

  it("strictly validates the Final Stamp transition used by the review handoff", () => {
    expect(FinalStampMutationSchema.parse({
      proposalId,
      action: "approve",
      result: { status: "applied", appliedDecision: "approved", decisionId: snapshotId }
    }).action).toBe("approve");
    expect(FinalStampMutationSchema.parse({
      proposalId,
      action: "refuse",
      refusalAction: "abort",
      decisionId: snapshotId,
      appliedDecision: "rejected"
    }).action).toBe("refuse");
    expect(() => FinalStampMutationSchema.parse({
      proposalId,
      action: "approve",
      result: { status: "proposed" }
    })).toThrow();
  });

  it("strictly validates the session and all ACTIVE V3 authorization projections", () => {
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
    for (const [schema, permissionKey] of [
      [ViewAuthorizationSchema, "climbing_ingest.view"],
      [ReviewAuthorizationSchema, "climbing_ingest.review"],
      [OperationAuthorizationSchema, "climbing_ingest.operate"],
      [ConfigurationAuthorizationSchema, "climbing_ingest.configure"]
    ] as const) {
      expect(schema.parse({
        schemaVersion: 1,
        authorized: true,
        applicationKey: "climbing-ingest",
        permissionKey,
        topomareUserId: proposalId,
        accountStatus: "ACTIVE"
      }).topomareUserId).toBe(proposalId);
    }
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
    expect(capturedUrl).toBe(`/api/workspace/v1/review/proposals/${proposalId}/submit`);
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

  it("uses CSRF-protected POST commands for disconnect and login cancellation",async()=>{
    vi.stubGlobal('document',{cookie:'__Host-topomare-csrf=csrf'});
    const calls:Array<{url:string;method:string|undefined}>=[];
    vi.stubGlobal('fetch',vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
      calls.push({url:String(input),method:init?.method});
      const body=String(input).endsWith('/disconnect')?{id:proposalId,state:'disconnected',revision:2}:{state:'cancelled'};
      return new Response(JSON.stringify(body),{status:200,headers:{'content-type':'application/json'}});
    }));
    await ingestApi.disconnectAgentConnection(proposalId,1);
    await ingestApi.cancelAgentLogin(proposalId,snapshotId);
    expect(calls).toEqual([
      {url:`/api/workspace/v1/agent-connections/${proposalId}/disconnect`,method:'POST'},
      {url:`/api/workspace/v1/agent-connections/${proposalId}/login/${snapshotId}/cancel`,method:'POST'}]);
    expect(fetch).toHaveBeenCalledWith(expect.anything(),expect.objectContaining({headers:expect.objectContaining({'x-topomare-csrf':'csrf'})}));
  });
});
