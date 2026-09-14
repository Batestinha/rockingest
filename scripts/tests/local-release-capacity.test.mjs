import test from "node:test";
import assert from "node:assert/strict";
import { validateReleaseCapacity } from "../lib/local-release-capacity.mjs";
const GiB = 1024 ** 3;
const observation = { stateFree: 30 * GiB, bulkFree: 1000 * GiB, retainedBytes: 20 * GiB,
  policy: { verifiedReleases: 10, minimumDays: 30, minimumFreeGiB: 30, maximumGiB: 128 }, stateMinimumGiB: 15 };
test("release storage reserves room for the build and retained rollback artifacts", () => {
  assert.equal(validateReleaseCapacity(observation).retainVerifiedReleases, 10);
});
test("capacity exhaustion defers without evicting retained evidence", () => {
  for (const changed of [{ stateFree: 26 * GiB }, { bulkFree: 41 * GiB }, { retainedBytes: 117 * GiB }]) {
    assert.throws(() => validateReleaseCapacity({ ...observation, ...changed }), error => error.exitCode === 75);
  }
  assert.throws(() => validateReleaseCapacity({ ...observation, policy: { ...observation.policy, minimumDays: 0 } }));
  assert.throws(() => validateReleaseCapacity({ ...observation, retainedBytes: Number.NaN }));
});
