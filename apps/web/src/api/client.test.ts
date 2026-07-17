import assert from "node:assert/strict";
import test from "node:test";
import { parserGapsPath, parserGapStatusPath } from "./client";

test("builds parser gap list URLs with safe defaults", () => {
  assert.equal(parserGapsPath(), "/api/parser-gaps?status=eligible");
  assert.equal(parserGapsPath({ status: "all", limit: 200 }), "/api/parser-gaps?status=all&limit=200");
});

test("builds parser gap status update URLs with encoded ids", () => {
  assert.equal(
    parserGapStatusPath("213c8f9e-56b4-44f4-a5fa-5e1e6aaaafde"),
    "/api/parser-gaps/213c8f9e-56b4-44f4-a5fa-5e1e6aaaafde/status"
  );
});
