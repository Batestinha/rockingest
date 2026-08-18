import assert from "node:assert/strict";
import test from "node:test";
import { findOrCreateReviewer } from "./reviewers.js";

test("uses the opaque Topomare user UUID as the immutable browser reviewer identity", async () => {
  const topomareUserId = "11111111-1111-4111-8111-111111111111";
  const calls: Array<{ statement: string; values: unknown[] }> = [];
  const reviewer = await findOrCreateReviewer({
    async query(statement: string, values: unknown[] = []) {
      calls.push({ statement, values });
      return {
        rowCount: 1,
        rows: [{ id: topomareUserId, displayName: "Mutable display name", email: null }]
      };
    }
  }, {
    reviewerName: "Mutable display name",
    topomareUserId
  });

  assert.equal(reviewer.id, topomareUserId);
  assert.equal(calls.length, 1);
  assert.match(calls[0]?.statement ?? "", /INSERT INTO reviewers \(id, display_name, email\)/u);
  assert.match(calls[0]?.statement ?? "", /ON CONFLICT \(id\) DO UPDATE/u);
  assert.deepEqual(calls[0]?.values, [topomareUserId, "Mutable display name", null]);
});
