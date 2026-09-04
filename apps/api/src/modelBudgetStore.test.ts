import assert from "node:assert/strict";
import { test } from "node:test";
import { lisbonPeriodStarts } from "./modelBudgetStore.js";

test("budget periods follow Europe/Lisbon calendar boundaries", () => {
  assert.deepEqual(lisbonPeriodStarts(new Date("2026-03-29T00:30:00Z")), {
    day: "2026-03-29",
    month: "2026-03-01"
  });
  assert.deepEqual(lisbonPeriodStarts(new Date("2026-03-29T23:30:00Z")), {
    day: "2026-03-30",
    month: "2026-03-01"
  });
  assert.deepEqual(lisbonPeriodStarts(new Date("2026-10-31T23:30:00Z")), {
    day: "2026-10-31",
    month: "2026-10-01"
  });
});
