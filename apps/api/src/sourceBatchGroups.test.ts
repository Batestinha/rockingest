import assert from "node:assert/strict";
import test from "node:test";
import { validateFactGroups } from "./sourceBatchGroups.js";

test("cross-page child stays with its required source parent", () => {
  const facts = [
    { id: "area", payload: { name: "Area" } },
    { id: "route", payload: { name: "Route", parent: { kind: "SOURCE", localRef: "area" } } }
  ];
  assert.deepEqual(validateFactGroups(facts, [{ id: "one", memberIds: ["area", "route"] }]), []);
  assert.deepEqual(validateFactGroups(facts, [
    { id: "one", memberIds: ["area"] }, { id: "two", memberIds: ["route"] }
  ]), ["split_parent_reference"]);
  assert.deepEqual(validateFactGroups(facts, [{ id: "one", memberIds: ["route"] }]),
    ["incomplete_facts", "split_parent_reference"]);
});

test("duplicate, missing and unknown facts block a batch", () => {
  const facts = [{ id: "first", payload: {} }, { id: "second", payload: {} }];
  assert.deepEqual(validateFactGroups(facts, [
    { id: "one", memberIds: ["first", "first", "unknown"] }
  ]), ["duplicate_fact", "unknown_fact", "incomplete_facts"]);
});

test("a complete group still rejects cyclic parent references",()=>{
  const facts=[
    {id:"first",payload:{parent:{kind:"SOURCE",localRef:"second"}}},
    {id:"second",payload:{parent:{kind:"SOURCE",localRef:"first"}}}
  ];
  assert.deepEqual(validateFactGroups(facts,[{id:"one",memberIds:["first","second"]}]),
    ["cyclic_parent_reference"]);
});
