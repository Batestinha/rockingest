import assert from "node:assert/strict";
import test from "node:test";
import { reconcileImmutableTag } from "../lib/immutable-tag-publication.mjs";

const expectedDigest = `sha256:${"a".repeat(64)}`;
const otherDigest = `sha256:${"b".repeat(64)}`;
const immutableTag = `ghcr.io/batestinha/rockingest-api:rockingest-${"c".repeat(40)}`;

function inspection(status, stdout = "", stderr = "", error) {
  return { status, stdout, stderr, error };
}

test("reuses an immutable tag only when its digest is already exact", () => {
  let inspections = 0;
  let publications = 0;
  const digest = reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => {
      inspections += 1;
      return inspection(0, `${expectedDigest}\n`);
    },
    publishTag: () => {
      publications += 1;
    },
  });

  assert.equal(digest, expectedDigest);
  assert.equal(inspections, 1);
  assert.equal(publications, 0);
});

test("publishes a proven-absent tag and verifies its final digest", () => {
  const results = [
    inspection(1, "", "manifest unknown"),
    inspection(0, expectedDigest),
  ];
  let publications = 0;
  const digest = reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => results.shift(),
    publishTag: () => {
      publications += 1;
    },
  });

  assert.equal(digest, expectedDigest);
  assert.equal(publications, 1);
  assert.equal(results.length, 0);
});

test("refuses to overwrite an immutable tag with a different digest", () => {
  let publications = 0;
  assert.throws(() => reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => inspection(0, otherDigest),
    publishTag: () => {
      publications += 1;
    },
  }), /already exists with a different digest; refusing overwrite/u);
  assert.equal(publications, 0);
});

test("rejects an ambiguous preflight instead of treating it as absence", () => {
  let publications = 0;
  assert.throws(() => reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => inspection(1, "", "unauthorized: authentication required"),
    publishTag: () => {
      publications += 1;
    },
  }), /could not prove .* is absent/u);
  assert.equal(publications, 0);
});

test("rejects an interrupted preflight even when its output resembles absence", () => {
  assert.throws(() => reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => inspection(null, "", "manifest unknown"),
    publishTag: () => assert.fail("an interrupted inspection must not permit publication"),
  }), /could not prove .* is absent/u);
});

test("rejects a digest change after publishing a proven-absent tag", () => {
  const results = [
    inspection(1, "", "name unknown"),
    inspection(0, otherDigest),
  ];
  let publications = 0;
  assert.throws(() => reconcileImmutableTag({
    immutableTag,
    expectedDigest,
    role: "api",
    inspectTag: () => results.shift(),
    publishTag: () => {
      publications += 1;
    },
  }), /api registry digest changed/u);
  assert.equal(publications, 1);
});
