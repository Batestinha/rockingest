import test from "node:test";
import assert from "node:assert/strict";
import { assertActivationOwner, assertRollbackHead } from "../lib/release-activation.mjs";

const previous = { releaseSetId: "before", services: [{ name: "rockingest", source: "a" }, { name: "wabp", source: "w1" }] };
const target = { releaseSetId: "after", services: [{ name: "rockingest", source: "b" }, { name: "wabp", source: "w1" }] };
test("activation resumes only its exact previous or target coordinated set", () => {
  assert.equal(assertActivationOwner(structuredClone(previous), previous, target), "previous");
  assert.equal(assertActivationOwner(structuredClone(target), previous, target), "target");
  for (const changed of [
    { ...target, releaseSetId: "later" },
    { ...target, services: [...target.services.slice(0, 1), { name: "wabp", source: "w2" }] },
    { ...previous, services: target.services },
  ]) assert.throws(() => assertActivationOwner(changed, previous, target), /coordinated release changed/);
});
test("rollback checks canonical ownership before any runtime change", () => {
  assertRollbackHead("candidate", "candidate");
  assertRollbackHead("revert", "candidate", "revert");
  assert.throws(() => assertRollbackHead("newer", "candidate", "revert"), /newer canonical/);
});
