import { it } from "node:test";
import assert from "node:assert/strict";
import { createActivityProvider } from "./activity-provider-runtime.js";
import { activityPage } from "./activity-contract.js";
it("activity telemetry is read-only, private, bounded, and redacts provider failures", async () => {
  const token = "activity-test-only-credential-1234567890";
  let calls = 0;
  const server = createActivityProvider(async (q) => {
    calls++;
    if (q.q === "fail") throw new Error("private credential");
    return activityPage("climbing-ingest", [], q);
  }, token);
  try {
    assert.equal(
      (
        await server.inject({
          method: "POST",
          url: "/v1/activity/query",
          payload: {},
        })
      ).statusCode,
      401,
    );
    assert.equal(calls, 0);
    const headers = { authorization: "Bearer " + token };
    assert.equal(
      (
        await server.inject({
          method: "POST",
          url: "/v1/activity/query",
          headers,
          payload: { limit: 101 },
        })
      ).statusCode,
      400,
    );
    assert.equal(
      (
        await server.inject({
          method: "POST",
          url: "/v1/activity/retry",
          headers,
          payload: {},
        })
      ).statusCode,
      404,
    );
    const failure = await server.inject({
      method: "POST",
      url: "/v1/activity/query",
      headers,
      payload: { q: "fail" },
    });
    assert.equal(failure.statusCode, 503);
    assert.deepEqual(failure.json(), { error: "activity_unavailable" });
    const result = await server.inject({
      method: "POST",
      url: "/v1/activity/query",
      headers,
      payload: {},
    });
    assert.equal(result.statusCode, 200);
    assert.equal(result.headers["cache-control"], "no-store");
  } finally {
    await server.close();
  }
});
