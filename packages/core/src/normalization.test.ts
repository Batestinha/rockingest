import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  normalizeAspectDegrees,
  normalizeFontGrade,
  normalizeFrenchSportGrade,
  normalizeLengthMeters
} from "./normalization.js";

describe("grade normalization", () => {
  it("normalizes French sport grades", () => {
    assert.deepEqual(normalizeFrenchSportGrade(" 6B+ "), {
      kind: "grade",
      raw: " 6B+ ",
      system: "french_sport",
      normalized: "6b+",
      confidence: 0.98
    });
  });

  it("normalizes Font boulder grades", () => {
    assert.deepEqual(normalizeFontGrade("font 7a+"), {
      kind: "grade",
      raw: "font 7a+",
      system: "font_boulder",
      normalized: "7A+",
      confidence: 0.98
    });
  });
});

describe("field normalization", () => {
  it("normalizes metric and imperial lengths", () => {
    assert.deepEqual(normalizeLengthMeters("25m"), {
      raw: "25m",
      meters: 25,
      confidence: 0.9
    });
    assert.deepEqual(normalizeLengthMeters("100 ft"), {
      raw: "100 ft",
      meters: 30.48,
      confidence: 0.9
    });
  });

  it("normalizes aspects", () => {
    assert.deepEqual(normalizeAspectDegrees("SW"), {
      raw: "SW",
      degrees: 225,
      confidence: 0.95
    });
    assert.deepEqual(normalizeAspectDegrees("270"), {
      raw: "270",
      degrees: 270,
      confidence: 0.85
    });
  });
});

