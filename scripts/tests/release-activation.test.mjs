import test from "node:test";
import assert from "node:assert/strict";
import { assertActivationOwner, assertPreparedActivationRebase, assertRollbackHead } from "../lib/release-activation.mjs";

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
test("prepared activation rebases only unrelated coordinated service changes", () => {
  const before = { releaseSetId: "before", services: [
    { name: "rockingest", source: { commit: "old" }, images: ["old"] },
    { name: "wabp", source: { commit: "w1" } },
  ] };
  const target = { releaseSetId: "candidate", services: [
    { name: "rockingest", source: { commit: "candidate" }, images: ["new"] },
    { name: "wabp", source: { commit: "w1" } },
  ] };
  const current = { releaseSetId: "new-global", services: [
    structuredClone(before.services[0]), { name: "wabp", source: { commit: "w2" } },
  ] };
  assert.equal(assertPreparedActivationRebase(current, before, target, "candidate"), true);
  const cases = [
    [{ ...current, services: [{ ...current.services[0], images: ["other"] }, current.services[1]] }, before, target, "candidate"],
    [current, before, { ...target, services: [target.services[0], { name: "wabp", source: { commit: "tampered" } }] }, "candidate"],
    [current, before, target, "different-candidate"],
  ];
  for (const values of cases) assert.throws(() => assertPreparedActivationRebase(...values));
});
