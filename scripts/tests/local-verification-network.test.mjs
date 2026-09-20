import test from "node:test";
import assert from "node:assert/strict";
import { verificationNetworkEnvironment } from "../../ops/local-release/checks.mjs";

test("release checks use an explicitly configured private test subnet", () => {
  assert.deepEqual(verificationNetworkEnvironment(undefined), { ROCKINGEST_TEST_NETWORK_SUBNET: "" });
  for (const subnet of ["10.253.92.0/28", "172.20.1.16/28", "192.168.200.240/28"]) {
    assert.deepEqual(verificationNetworkEnvironment(subnet), { ROCKINGEST_TEST_NETWORK_SUBNET: subnet });
  }
});

test("release checks reject public, malformed, oversized, and misaligned test subnets", () => {
  for (const subnet of ["8.8.8.0/28", "127.0.0.0/28", "172.32.0.0/28", "10.0.0.0/8",
    "10.253.92.1/28", "10.253.999.0/28", "10.253.92.0/28 --attachable", "", null, 28]) {
    assert.throws(() => verificationNetworkEnvironment(subnet), /private \/28/u);
  }
});
