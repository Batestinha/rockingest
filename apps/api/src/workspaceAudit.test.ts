import assert from "node:assert/strict";
import test from "node:test";
import { recordWorkspaceAuditEvent } from "./workspaceAudit.js";

test("records only the opaque Platform UUID and bounded resource details", async () => {
  const calls: Array<{ statement: string; values: unknown[] }> = [];
  const event = await recordWorkspaceAuditEvent({
    async query(statement: string, values: unknown[] = []) {
      calls.push({ statement, values });
      return {
        rowCount: 1,
        rows: [{ id: "event", topomareUserId: values[0], action: values[1] }]
      };
    }
  }, {
    actor: {
      topomareUserId: "11111111-1111-4111-8111-111111111111",
      displayName: "Mutable Platform name"
    },
    action: "document.reingest",
    resourceType: "source_document",
    resourceId: "22222222-2222-4222-8222-222222222222",
    details: { runId: "33333333-3333-4333-8333-333333333333" }
  });

  assert.equal(event.topomareUserId, "11111111-1111-4111-8111-111111111111");
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0]?.values, [
    "11111111-1111-4111-8111-111111111111",
    "document.reingest",
    "source_document",
    "22222222-2222-4222-8222-222222222222",
    { runId: "33333333-3333-4333-8333-333333333333" }
  ]);
  assert.doesNotMatch(JSON.stringify(calls[0]?.values), /Mutable Platform name/u);
});

test("rejects secret-shaped audit detail keys before issuing SQL", async () => {
  let queried = false;
  await assert.rejects(recordWorkspaceAuditEvent({
    async query() {
      queried = true;
      return { rowCount: 0, rows: [] };
    }
  }, {
    actor: {
      topomareUserId: "11111111-1111-4111-8111-111111111111",
      displayName: "Editor"
    },
    action: "runtime.setting.update",
    resourceType: "runtime_setting",
    resourceId: "automation.safeModeEnabled",
    details: { refreshToken: "must-not-persist" }
  }), /sensitive key/u);
  assert.equal(queried, false);
});

test("rejects oversized audit details", async () => {
  await assert.rejects(recordWorkspaceAuditEvent({
    async query() {
      return { rowCount: 0, rows: [] };
    }
  }, {
    actor: {
      topomareUserId: "11111111-1111-4111-8111-111111111111",
      displayName: "Editor"
    },
    action: "campaign.update",
    resourceType: "training_campaign",
    resourceId: "11111111-1111-4111-8111-111111111111",
    details: { note: "x".repeat(8_100) }
  }), /bounded payload size/u);
});
