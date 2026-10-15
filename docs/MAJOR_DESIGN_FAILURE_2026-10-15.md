# Major design failure in unattended Rockingest ingestion

**Classification: major design failure. Status: open. Impact: blocks functional qualification of unattended ingestion.**

Rockingest's promised outcome is correct, source-grounded facts ready for human review after a source is added, with the application owning extraction, verification, recovery and technical remediation. Cabo da Roca currently requires repeated engineering intervention and spends nearly all recorded processing time on corrections and verification while completing very little new work. This is an architecture and effectiveness failure, not an acceptable consequence of having no source-level deadline.

The user explicitly requested this escalation on 15 October 2026. GitHub Issues is disabled in the private repository, so this escalation is maintained as a repository change for review. Required remediation must address end-to-end convergence and useful throughput, in addition to individual defects.

**Measured impact**

The audited window was **2026-10-15 16:20:42–19:20:42 UTC**. These are historical measurements, not a claim about the live counters at issue creation.

| Measure | Observed result |
|---|---:|
| Cabo fully verified pages | 13 → 15 out of 1,323 constructed pages |
| Cabo facts ready for human review | 258 → 402 |
| Native agent calls started | 96 |
| New extraction drafts completed | 19 |
| Drafts rejected by evidence/structural checks | 15 |
| Additional drafts rejected by their first AI verification | 3 |
| Drafts accepted on their first AI verification | 1 |
| Recorded execution time | 108.2 minutes |
| New extraction time | 6.7 minutes |
| Correction time | 35.6 minutes |
| Verification time | 65.8 minutes |
| Calls on one Espinhaço constructed page | 55: 29 corrections and 26 verifications |
| Recorded time attributable to those calls | 87.5 minutes |

Correction and verification account for approximately **94% of recorded execution time**. The remaining wall time includes interruptions, deployment holds and queueing; it must not all be attributed to a single cause without evidence. All 96 recorded provider attempts had returned successfully by the diagnostic read. Request success did not establish semantic correctness.

The 1,323-page denominator includes both English and Portuguese constructed editions. The principal costly page contains two dense Espinhaço topo images. Its 55 calls cover multiple subdivisions and correction chains, rather than 55 identical requests. Page completion also requires all applicable work to finish, so accepted subdivisions do not necessarily increment the completed-page count. Neither distinction explains away the poor overall completion rate.

Baía's existing 20-page run was reported complete with 1,407 ready facts. That result does not prove Cabo's correctness or an intervention-free end-to-end workflow.

**Observed design faults and required corrective work**

1. **Low first-pass acceptance creates a growing repair load.** The 19 fresh drafts used the configured GPT-6 Luna extractor; 18 failed either evidence checks or their first AI review. Failures included unsupported identity citations, context attributes copied onto the wrong target, incorrect field meanings and duplicate references. Model/task assignments, evidence packaging and context must be evaluated together against native, source-grounded cases. Changing a model alone is not proven to solve the problem. Any model changes remain versioned and explicitly authorized; existing attempts must retain their pinned inputs and routing.

2. **Small correction batches incur broad repeated review.** The recovery prompt permits at most six new or changed attributes per call, while the next semantic review assesses coverage of the whole target region. Dense visual evidence therefore accumulates rounds about grades, route ownership, circles, crosses and connecting lines. Introduce stable, source-backed feature and relationship identities, dependency-aware corrections and reuse of verified work. Retain full coverage checks at appropriate completion boundaries.

3. **Recovery lacks a sufficiently effective measure of convergence.** Current repeat detection hashes candidate content and issue text, keeps a short history, subdivides work and rotates configured models. Changed wording or partial edits can leave the same underlying defect unresolved. At the maximum subdivision depth, delayed corrections continue. Track unresolved evidence/relationship obligations by stable identity, measure resolved obligations and regressions, and change the native recovery strategy when it makes no substantive progress. Preserve unfinished work and ambiguity; do not discard evidence or declare success to terminate a loop.

4. **Scheduling fairness by job count permits costly repair work to dominate.** Fresh work receives turns, but expensive repair/review pairs occupy most execution time. Scheduling must account for measured processing cost and provide progress across source pages while respecting real dependencies and shared-host admission. A difficult topo must not consume nearly all productive capacity indefinitely.

5. **Semantic acceptance has also admitted incorrect relationships.** A native accepted review created a duplicate Bloco Superior container across pages; a subsequently deployed consistency check automatically withheld 45 affected facts and queued native repair. This demonstrates that accepted reviews and passing regression tests alone are insufficient evidence of correct completion. Establish consistent, evidence-backed identities across text, images, repeated headings and source versions, while preserving actual source disagreements.

6. **Progress reporting must distinguish activity from completion.** Expose useful completed coverage, new extraction, correction/review effort, recurring unresolved findings, reopened facts and external waiting separately. Shared-host interruptions and engineering deployments contributed downtime, but the execution-time distribution independently demonstrates a pipeline problem.

These mechanisms are grounded in the inspected engine code: `recovery.py::CHECKPOINT_RULES`, `workflows.py::schedule_repair` and `split_visual_work`, `db.py::fresh_extraction_due` and `schedule_next`, `provider.py::invoke`, and `review_feedback.py`. Their relative causal contribution beyond the reported measurements must be verified through controlled native runs.

**Closure requires all of the following**

- [ ] A revised ingestion/recovery design explicitly addresses the faults above, with measurable progress and regression criteria defined before qualification.
- [ ] Rockingest's own configured agents fully process **both Baía do Mexilhoeiro and Cabo da Roca** into correct, source-grounded, review-ready facts without engineering or operator processing actions during the qualification run. Preserve the existing originals, receipts and human decisions; use an isolated fresh qualification run where needed.
- [ ] Quality checks cover source-wide containment and identity, complete meaningful text attributes, access/hazards/history, topo lines and map relationships, evidence alignment, and genuine uncertainty/conflicts. Include Baía's area introduction, Boulder S containment and Alicate de Crimpar's Boulder C/line 3 mapping, plus Cabo's Moedinhas, Bloco Superior and dense Espinhaço evidence.
- [ ] Native recovery drills demonstrate substantive progress through repeated semantic errors, conflicting interpretations and worker interruptions. Recurring failures trigger an effective alternate strategy automatically, with no fabricated facts, engineer-authored agent outputs, discarded coverage or automatic human approvals.
- [ ] A dense-page fairness drill shows other source pages continue to advance. Report complete source coverage, first-pass acceptance, review/correction time, repeated findings, useful completion per active hour and external waiting against the audited baseline. A faster partial subset is insufficient for closure.
- [ ] Current-state evidence proves required automatic work is finished for both sources and their review surfaces remain usable. Human fact approval remains a separate authenticated action.

The existing failure to complete is the escalation. Unit-test counts, healthy services, successful provider calls, a larger ready-fact count, or deployment of another patch cannot close it by themselves. No source-level deadline or arbitrary retry limit is being introduced as a substitute for completion.

**Evidence and current operating state**

The portable [measurement summary](evidence/rockingest-major-design-failure-2026-10-15.json) accompanies this report. Detailed evidence is retained on the development host under:
`/home/sidecar/rockingest-ingestion-supervision-20261014-audit/`

- `throughput-diagnosis-20261015T1920.json` — summary, SHA-256 `e13eb2f679058bfe7583be8237e9fc74234bafb83da3c709a00fa00326caa750`.
- `throughput-20261015T1920.json` — bounded read-only attempt, outcome and execution-time audit, SHA-256 `9438361d5ec6fa093dc231a3fa84634b2636233e8d6e430c8812b17098d4f139`.
- `cross-page-identity-live-qualified.json` — automatic withholding of the 45 incorrectly accepted facts and queued native repair.
- `native-duplicate-reference-input.json` — actual Moedinhas duplicate-declaration failure.
- `supervision-pause-20261015T1920.json` — pause and pending-release record.

At the 2026-10-15 19:26 UTC deployment check, engine release `4b20b61d3b7e` remained active. Qualified update `3d89ca3a21b7` was imported and staged but not activated. Its 59 passing checks address ambiguous amendments and withheld-fact repair priority; they do not qualify a remedy for this overall design failure.

The user's autonomous supervision goal is **paused**. This escalation does not resume it or change application processing, model assignments, approvals, shared-host policy or deployments. Corrective work must preserve immutable evidence and existing approvals, keep website PDFs subject to explicit selection, retain `https://cabodaroca.pt/` as the website base, and proceed without rollbacks.
