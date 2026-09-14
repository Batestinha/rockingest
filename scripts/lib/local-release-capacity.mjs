import { requireValue } from "./local-release-contract.mjs";

export function validateReleaseCapacity({ stateFree, bulkFree, retainedBytes, policy, stateMinimumGiB, reserveGiB = 12 }) {
  const GiB = 1024 ** 3;
  requireValue(policy?.verifiedReleases === 10 && policy.minimumDays === 30 && policy.minimumFreeGiB >= 30 &&
    policy.maximumGiB >= 64 && policy.maximumGiB <= 256 && Number.isInteger(stateMinimumGiB) && stateMinimumGiB >= 15 &&
    [stateFree, bulkFree, retainedBytes].every(value => Number.isSafeInteger(value) && value >= 0) &&
    Number.isInteger(reserveGiB) && reserveGiB >= 0 && reserveGiB <= 16,
  "invalid release storage policy or observation");
  if (stateFree < (stateMinimumGiB + reserveGiB) * GiB || bulkFree < (policy.minimumFreeGiB + reserveGiB) * GiB ||
    retainedBytes + reserveGiB * GiB > policy.maximumGiB * GiB) {
    const error = new Error("local release deferred: storage reserve or retained-artifact capacity reached");
    error.exitCode = 75; throw error;
  }
  return { stateFree, bulkFree, retainedBytes, maximumBytes: policy.maximumGiB * GiB,
    retainVerifiedReleases: policy.verifiedReleases, minimumDays: policy.minimumDays,
    atCapacity: "defer; preserve signed source, rollback images and encrypted backups" };
}
