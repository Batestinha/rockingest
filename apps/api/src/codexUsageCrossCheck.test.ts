import assert from "node:assert/strict";
import test from "node:test";
import { parseCodexJsonlUsage } from "./codexUsageCrossCheck.js";

test("Codex JSONL terminal usage is parsed for an independent meter cross-check", () => {
  const usage = parseCodexJsonlUsage([
    JSON.stringify({ type: "thread.started", thread_id: "thread" }),
    JSON.stringify({ type: "turn.completed", usage: {
      input_tokens: 120,
      cached_input_tokens: 20,
      output_tokens: 30
    } })
  ].join("\n"));
  assert.deepEqual(usage, { inputTokens: 120, cachedInputTokens: 20, outputTokens: 30 });
});

test("Codex JSONL usage fails closed on malformed or impossible terminal data", () => {
  assert.equal(parseCodexJsonlUsage("not-json"), null);
  assert.equal(parseCodexJsonlUsage(JSON.stringify({
    type: "turn.completed",
    usage: { input_tokens: 2, cached_input_tokens: 3, output_tokens: 1 }
  })), null);
  assert.equal(parseCodexJsonlUsage(JSON.stringify({ type: "turn.started" })), null);
});
