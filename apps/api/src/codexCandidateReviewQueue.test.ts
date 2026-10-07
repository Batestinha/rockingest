import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { QueryResultRow } from "pg";
import {
  assertExactCandidateDecisionCoverage,
  enqueueEligibleCandidateReviewJobs
} from "./codexCandidateReviewQueue.js";

describe("Codex candidate-review continuation", () => {
  it("queues bounded successor jobs for every run with later unreviewed candidates", async () => {
    let statement = "";
    let values: unknown[] | undefined;
    const database = {
      async query<Row extends QueryResultRow>(sql: string, parameters?: unknown[]) {
        statement = sql;
        values = parameters;
        return {
          rows: [
            { id: "11111111-1111-1111-1111-111111111111" },
            { id: "22222222-2222-2222-2222-222222222222" }
          ] as unknown as Row[],
          rowCount: 2
        };
      }
    };

    const ids = await enqueueEligibleCandidateReviewJobs(database, 25);

    assert.equal(ids.length, 2);
    assert.deepEqual(values, [25]);
    assert.match(statement, /r\.status = 'completed'/u);
    assert.match(statement, /c\.review_state = 'pending'/u);
    assert.match(statement, /codex_candidate_decision_proposals/u);
    assert.match(statement, /count\(\*\) FROM codex_candidate_decision_proposals prior[\s\S]*= 1/u);
    assert.match(statement, /prior\.requested_decision = 'edited'/u);
    assert.match(statement, /Codex edited payload failed candidate schema validation:/u);
    assert.match(statement, /live_job\.state IN \('queued', 'running', 'rate_limited'\)/u);
    assert.match(statement, /LIMIT \$1/u);
    assert.doesNotMatch(statement, /daily|quota|budget|cost/iu);
  });

  it("rejects an unbounded reconciliation batch", async () => {
    const database = {
      async query<Row extends QueryResultRow>() {
        return { rows: [] as Row[], rowCount: 0 };
      }
    };
    await assert.rejects(() => enqueueEligibleCandidateReviewJobs(database, 101), /between 1 and 100/u);
  });

  it("requires exactly one model decision for every candidate in the chunk", () => {
    const candidates = [{ id: "candidate-a" }, { id: "candidate-b" }];
    assert.doesNotThrow(() => assertExactCandidateDecisionCoverage(
      [{ candidateId: "candidate-b" }, { candidateId: "candidate-a" }],
      candidates
    ));
    assert.throws(
      () => assertExactCandidateDecisionCoverage([{ candidateId: "candidate-a" }], candidates),
      /exactly one decision/u
    );
    assert.throws(
      () => assertExactCandidateDecisionCoverage(
        [{ candidateId: "candidate-a" }, { candidateId: "candidate-a" }],
        candidates
      ),
      /duplicate/u
    );
    assert.throws(
      () => assertExactCandidateDecisionCoverage(
        [{ candidateId: "candidate-a" }, { candidateId: "candidate-c" }],
        candidates
      ),
      /exactly one decision/u
    );
  });
});
