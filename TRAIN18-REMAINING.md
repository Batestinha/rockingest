# Train 18: remaining work before e7's batch QA (2026-11-22 morning)

Branch `fix/train18-20261122`, head `03c1a0a1` (on de9de603). Rebase onto main `3460acdf` (hotfix 17a) first:
`climb_release.py` is byte-identical in both, so only that file's add/add needs `git checkout --theirs`.

## Quality's commits (cherry-pick if pushed with tests + parity by ~08:00Z; else train 19)
- ~~(a) placeholder-parent keep~~ DROPPED (e7 21:35: W2 was not a live bug; 16h fixed it).
- A deploy-triggered re-judge (<= 3 completions/min, paused on an I/O streak), if ready by 08:00.
- Per-move approvals for context_parent_changed (audit rows the guard reads, digest-pinned; no new table): R1/R2's ~61 verified climbs.
- Already in: 4a98dae8 (same-name containers), 0b4fca32 (16k.1 book guard). The Forca na Verga unnamed-route settle comes when ready.

## Done (pushed)
- 58bb5f42: climb_release ranking (within source, preparation order, p5 tier); retry_at consistency in 6 map dispatchers; stale wait codes cleared on ENQUEUED-only units.
- 6692d705: DOCX read as an archive (check_archive limits, streamed images, text-only page reads).
- c393ba6a: slow maintenance step log `maintenance step <label> took <s> s` (INFO, >= 2 s).
- fe392d4a + 46f4bd03: Grok runtime note (read_file only; exact image files; no shell or Python).
- 03c1a0a1: MAXIMUM = WORKERS documented as the sandbox boundary.

## To build (rulings: sidecar-e7, 2026-11-21)
1. **Unanswered hold, one pattern for two kinds** (e7 ruling (b), quality agreed):
   - Bound: N = 5 failed provider calls (agent_attempts failed/partial; `inference_*` / `host_*` waits never count) for `climb_topo_verify` → receipt `{verified: null, unanswered: <code>, failedCalls}` + audit. Coordinate checks keep train 17's bound of 3 and their `{printed: null, unanswered}` receipt.
   - Climb completion holds the climbs: blocker `topo_verification_unanswered` / `coordinate_check_unanswered`, in the `awaiting_unverified_marking` family, listed in b9's rule-held tally.
   - Release: automatically, marked unverified, when DOUBTS_MARKED goes live (task #39).
   - Re-open: an unanswered settle re-opens on a routing-epoch change (a provider returns), so a Grok-only streak is not final.
   - Sketch / non-photograph topos keep the 11-20 rule (delivered as the guide's original illustration).
   - Tests: an unanswered receipt holds; a re-opened check releases on a real answer; the tally lists both codes.
   - Send quality the exact receipt and blocker shapes before QA.
2. **Grok sandbox hardening** (defense in depth):
   - Explicit read denies `/tmp/**`, `/usr/**`, `/home/**`, `/app/**`, `/var/**` (plus {home}, /etc, /run, /proc); move the client's prompt file into the call directory so the only allow is `Read({cwd}/**)`.
   - Remove each call's temp subscription home at call end (check `disposable_codex_directory`; else add it), with a test.
   - Probe calls in the QA image: a sibling `/tmp/agent-subscription-*`, `/usr/local/bin/python3.12` and `/app` refused by policy; the call's own inputs and images still read.
3. **Release tier + aged-lift share** (e7, 20:14): climb_release units dispatch at `RELEASE_PRIORITY = 4` (above aged lifts at p5) in extract_priority/media_priority; the aged-lift cap becomes <= 25% of the last hour's provider calls, min 1 per 30 min (16k's 30/h assumed ~125 starts/h; real ~30 AI calls/h).
4. **Answer-count ranking** (e7, 20:18): keep p3 for the single-blocker release set; p4 for units whose climbs need <= 2 remaining AI answers, ranked by climbs released / answers still needed (FHM Eden: approach + guidebook_map -> 27 climbs). Answers needed per climb = open AI units of its current blocking requirements; cached with the 120-s release set.
5. **First reads vs the long-call guard** (proposed 20:40): `choose()` applies hold_long before the floors, so `understand` (expected ~780 s) waits while the guard holds. Let the first-read floor bypass the guard for ONE long first read at a time (no other long call running). APPROVED (e7 20:45). Test: with one long first read running, a second long first read waits; short work still flows on the other seat.
6. **Unit-wake hysteresis** (e7 20:50): interpretation-unit completions (unit:format/review/repair_interpretation dominate the wake counters) re-complete settled climbs (imported/delivered) with unchanged inputs (Cabo ada1c8bc >= 4x/h). Skip a unit wake for a settled climb completed < 15 min ago unless its dependency digest changed; <= 1 unit-wake per climb per 15 min otherwise; count as wake key `skipped:recent`. Explicit subject/asset/sector wakes stay immediate.
7. **recheck_pending dedupe** (e7 20:50): climb_recovery dedupes on model-written `reason` prose, which varies per claim, so fc192d75 wrote 15 audits in 16 min. Dedupe on (resource, code, sha256 of sorted [element, pageIds]); keep the prose in the first audit.
8. **Aged-unit interpretation floor** (proposed 21:00, awaiting e7): a short interpretation unit (expected <= 300 s) eligible > 24 h that holds >= 1 climb (root_value held_any >= 1) gets one pick per scheduling pass, oldest first. Case: Cabo review 87496f74 (Forca na Verga recheck), value 1.43 vs Cabo's top roots 30-45, eligible since 11-20 05:39. Cabo has 418 reviews + 221 repairs > 24 h; only the climb-holding short ones qualify.
9. **Release-set definition FIX** (e7 21:00): the climb_release set (a requirement lists the unit) released nothing (21/27 p3 units answered, 0 climbs) because a container-map requirement lists hundreds of units. Use answers still needed = open units across a climb's blocking, unsatisfied requirements: p3 = exactly 1, p4 = 2..5 ranked by climbs / answers. Replace climb_release.RELEASED_SQL accordingly (tonight's operator selector: /tmp/sidecar-31-p3-release.py).
10. **(MOVED TO TRAIN 19, e7 21:35: 18 is full)** **No-open-unit blockers** (e7 21:00, re-request result 21:28): re-request 1787332 released 0 of 235; re-judging keeps the same blocker. Not a missing wake: (i) a blocking requirement with NO open unit must create its unit or settle visibly (pending_work / unfinished_media / unfinished_subject cases); (ii) verdict blockers (climb_inventory_mismatch / rock_conflict / identity_doubt) go into the hold-until-marked family with a reason. Census per requirement kind first; then the code path that owes each unit.
11. **Awaiting-publication climbs count as held** (e7/quality 21:00): a root's predicted registered climbs awaiting its publication count in root_value credit (Cabo 258), within the shared floor budget.
12. **One fairness budget** (e7 21:00): aged lift, source floor, first-read floor and aged-unit floor together <= 25% of the last hour's provider calls (min 1 per 30 min). Test: 30 calls/h -> floors <= 8.
13. **Retraction candidates timeout** (e7 21:08): CANDIDATES_SQL filters facts on field IN (protection,gear,hazard) without NOT superseded/NOT removed, so the partial facts_version_field_active index can't apply; nested loop scans every fact of the version per candidate (statement timeouts 17:54 + 21:04, both restart waves). Fix (e7 caution): a retraction often exists BECAUSE a delivered value was superseded, so first check whether CANDIDATES_SQL must see superseded/removed facts; if yes, plain (version_id, field) index CONCURRENTLY (read-only benchmark first, off-peak); if only current facts, the predicate. Prove with a parity of the candidate list, old vs new, read-only on live Cabo: identical rows; step gets the 120-s maintenance statement_timeout; consecutive-failure counter per maintenance step with an alert at 3 in a row.
14. **Long-call allowance counts usable seats** (21:10): 17b let one long call run when no other long call ran, but during the Grok renewal window (calls serialize to one) a 15-min understand took the only seat (20:54:26-21:08:49, nothing else started). Allow a long call only when >= 2 seats are usable (seat_capacity / renewal exclusive key). Test: one usable seat + long candidate -> waits; two -> goes.
15. **Call durations per provider** (21:25): root_value.durations is a 7-day median per (version, kind), almost all Grok, so understand stays "779 s" while OpenAI's take 1.2-2.5 min (6 first reads 21:13-21:21) and the guard still runs them one at a time. Key durations by provider/model (the routed one), falling back to kind when a provider has < 5 samples.
16. **Technical-held root re-opens once on a routing-epoch change** (e7 21:50): a root held only after technical failures (agent_incomplete_output, provider errors) re-opens ONCE when the routing epoch changes. Tests: held under epoch X (Grok-only) with current Y -> re-opens once; held under Y -> stays held; a second technical failure after the re-open -> held again, no loop. First case: Penoita 6aeaa45e (held:repeated_recovery_plan 19:44); verify after deploy.
17. **Container-map digest (quality's fix, TOP item if parity by 08:00)**: dependency over every member's fact revisions moves constantly (Mito & Meca 52 questions / 8 digests); digest only map-relevant evidence or keep the latest answer when only non-map facts changed.
18. Optional if time: the general N = 5 bound for `climb_assess` / `climb_verify_absence` (each consumer decides; e7 approved the direction).
