# Deterministic readers and the Rockingest AI sidecar

The approved design of 4 December 2026 gives an unattended guide import two independently operable services. Rockingest captures the ordinary PDF upload or URL, runs deterministic readers, and publishes what it can establish for each sector. The sidecar follows the resulting evidence and holds. The qualification target includes both services. The same importer must also pass its deterministic tests with the sidecar stopped.

## What crosses the boundary

| Component | Reads | May write |
| --- | --- | --- |
| Rockingest | Immutable originals, versioned readers, its import ledger, owner acknowledgements | Source observations, coverage, holds, sealed RockSuite Climb deliveries and reconciled receipts |
| Read-only sidecar | Edition-scoped hold, coverage and evidence APIs using a read-only identity | Its own append-only observations, proposals, review queue, cursor, alarms and audit history |
| Delivery worker, enabled in a later stage | Checked proposals, exact cited source bytes and current owner revision | Marked proposals through the normal Rockingest approval, seal, delivery and receipt path |
| Reader engineer | Minimized reproducer, applicable reader code and published interfaces | A branch confined to deterministic readers and their reader tests |
| Independent checker | Frozen baseline and candidate, all independent references, unmeasured views and owner readback | Comparison reports and a signed promotion decision bound to the exact candidate and input set |

The sidecar has no production database credentials, admin engine token, source volume mount, deployment key or permission to write an original. Its read identity is rejected on mutation routes. The engineer cannot edit owner contracts, the user's rules, verifiers, the independent test harness, references, promotion configuration or release credentials. Enforce those permissions in the API, job sandbox and branch promotion service. A prompt asking an agent to respect them provides no access control.

The importer makes zero runtime model calls. The sidecar uses Rockingest's commissioned provider routing with Claude and OpenAI at equal priority, subscriptions before API accounts, and Grok as last resort. A changed provider or model must pass a canary that exercises both vision and structured output. Record provider, model, route, canary identity, input digests, cost and elapsed time. Apply bounded concurrency and retry budgets outside the importer. Pausing the sidecar for WABP leaves ordinary imports running and holds accumulating.

## Import, coverage and review

1. As each sector is read, account for every table column and cell, caption, photo, printed number and numbered photo appearance. A coverage entry binds the source location and byte digest to a field or appearance, a documented ignore rule with its reason, or an exact hold. Inventory the originals independently of the reader's output so a skipped row or an unfamiliar heading remains visible.
2. Compare the inventory with the source facts and the current Rockexplorer record. A recognized but dropped style, a missing pitch, or a photo absent from the published climb opens a hold even if that climb already has a receipt. A finished job cannot establish source coverage by itself.
3. Review all new formats and low-confidence readings and take a reproducible random sample of ordinary output. Record selection reasons, sampling population and seed, including items the model declines to read. A confirmed error opens a hold and a linked engineering item with the original assertion and its replacement evidence.
4. Key holds by the edition, sector, source subject or numbered appearance, issue kind and original evidence location. Keep first seen, last attempt, next eligible attempt, last progress, evidence, reader and owner revisions, and the complete sequence of dispositions. Report unassigned, never attempted, overdue, repeatedly failing and disputed holds by age. Alarm on an overdue unclaimed hold or stalled progress. A restart, retry or source-reader upgrade must preserve its age and history. One sector's hold must leave the other sectors eligible.

## Proposing a reading and reconciling it

A proposal names the hold, source edition, field, proposed value or abstention, original page or photo, crop or text span, and evidence digest. A checker reopens those bytes. It checks the source identity, numeral, grade against its table, caption placement, and geometry against the printed ink wherever such a check exists. An image attached to the wrong climb fails even if the image itself is valid. Conflicting source readings remain visible. A model's confidence cannot release a hold.

Eligible AI-originated values carry the owner's field-level `unverified` mark through the sealed payload, owner contribution, current record, RockDB and RockDev. Use the existing review requirement where applicable. A field the owner cannot represent with a mark stays held. A route can belong to a cliff that lacks a map pin when source evidence establishes that cliff. Uncertain containment or coordinates cannot be manufactured to complete a delivery. An independently grounded climb may be delivered with its drawing pending. A failed ink check leaves that line pending and disqualifies the climb from full-source visual verification.

The deployed owner at `ab73af8a` still rejects an explicit pending line. Its own validator accepted a previously received Espinhaço pitch with two drawings, then returned `climb_processing_not_allowed` when the checker added a pending-line declaration. It returned the same refusal with both drawings removed. Of the 14 Espinhaço climbs awaiting a first receipt, nine had only a line hold, one also lacked a photograph and four lacked a supported rock identity. Preserve each hold until its source evidence or an independently qualified owner capability resolves it. [Original accepted pitch, two refusals and counts](evidence/sidecar-marked-delivery-preflight-2026-12-04.json).

Replays use stable evidence and idempotency identities. Reconcile a lost acknowledgement with the owner's accepted revision before issuing another delivery. When a later deterministic reader independently reproduces a marked value, recheck both inputs and the current contribution, then clear the mark through a versioned owner operation. Disagreement keeps both readings, opens a review hold, and preserves the visible assertion and its history. Human corrections and other sources' contributions retain their authority.

## Reader engineering and promotion

GPT-6.2-Astra at max reasoning establishes the failure, freezes examples and independently checks the result. GPT-6.2-Sol at high reasoning implements the reader change on a separate branch. The candidate declares the formats, hold kinds and source dependencies it can affect. An accepted affected set selects the editions and sectors to re-read. Recompute the content of affected records and photo preparations before queueing a revision. A different reader build by itself does not change a climb.

The independent checker must prove all four conditions for each proposed promotion.

- Every previously verified climb retains its verified fields, physical context, photos and lines.
- The target holds clear on the original evidence under the existing independent checks.
- The baseline-to-candidate comparison reveals zero new holds anywhere in the evaluation corpus.
- The checker inspects a diff of old and new readings on unmeasured views, including changed geometry, newly asserted absences and lost coverage. An unexplained change holds the branch.

Keep the baseline, candidate hash, full comparison and decision. Submit a PR only after independent verification. Enable automatic promotion only after reviewed decisions establish a track record and qualification authorizes that stage. Keep the engineer's ability to propose separate from the checker's ability to accept.

## Rollout and acceptance

| Stage | Required evidence |
| --- | --- |
| Read-only | Consume real parked holds and independently inventory published items. For Baía, Espinhaço and Ravina, withhold reference answers from the proposer. Score against frozen reference versions by source and hold kind. Publish totals for eligible, attempted, correct, wrong, abstained, missing reference and failed deterministic check. Report accuracy among attempts and resolution against all independently scored holds. Include citation, attachment and pixel-grounding errors. |
| Marked delivery | Verify the installed producer switch `DOUBTS_MARKED`, the effective climbing-owner flag `CLIMBING_UNVERIFIED_READINGS`, and the same marked value on both app surfaces. Exercise refusal, pending drawings, restart after owner acceptance, duplicate submission, agreement and disagreement on a private receiver. |
| Engineering PRs | Prove branch isolation, independent baseline and candidate comparisons, change-scoped re-reading, and zero content revisions on a no-op. Retain the reviewed promotion history before granting automatic promotion. |
| Frozen release | Freeze both builds, reader library, model routes, canaries, references and starting state. Exercise ordinary upload and URL intake. Verify all 102 Espinhaço guidebook climbs by current owner receipt, rock, fields, source photos and drawings. Three independently referenced complete frozen sources must finish in the same 48 elapsed hours with zero engineering interventions. |

Sidecar proposals and marked deliveries performed by the frozen product count as product behaviour. WABP handoffs add zero engineering interventions and consume elapsed time. Reader promotions are disabled throughout the window. An operator who repairs the import or its independent checker after intake invalidates that attempt's unattended claim. Production automatic imports stay retired until qualification and a separate rollout authorization.

On 4 December 2026 the deployed Rockingest producer had `DOUBTS_MARKED = True`. The Rockexplorer **climbing** owner had `CLIMBING_UNVERIFIED_READINGS` enabled. RockDB and RockDev both served builds containing the reading badge and its reason. [Installed revisions, flag and browser asset digests](evidence/sidecar-deployed-marking-capabilities-2026-12-04.json).

The first private marked delivery established how those builds handle a revision that requires human review. The owner accepted Factor Solar's cited description as revision 2 and preserved the public record's previous blank description. RockDev's panel rendered the new sentence and its field-level badge. RockDB's panel rendered the accepted public version. Both desktop and phone showed this distinction. Preserve separate evidence for owner receipt, pending review and the value each audience saw. The public marked-delivery gate remains open. [Owner receipt, four browser observations and source citation](evidence/sidecar-first-marked-owner-receipt-2026-12-04.json).

After the owner accepted that revision, the producer recovered its original receipt and the observer reconciled its saved offer. Both reported pending human review. The observer retained the first observation time and made zero additional model calls. A second ordinary upload exposed a different failure. The sidecar picked Ritual Inicial’s missing description while the inventory was changing. Both evidence reads expired before inference. The refreshed inventory then classified the question as complete and the missing description received no further attempt. [Two private source histories and exact owner receipt](evidence/sidecar-retained-mark-and-reader-gate-2026-12-04.json).

The independent reader checker compares a declared reader branch with the baseline across the trusted source corpus. Its first version allowed three regressions. The revised checker rejected a newly missing photograph, required inspection when a caption moved to another numbered route on an unmeasured photo, and required the missing ledger item when an edition’s unresolved count rose. A separately proven target clearance passed. The retained 102-row Espinhaço ledger alone supplied insufficient evidence to promote a reader. The checker has issued zero reader promotions. [Checker contract](../workers/guide_observer/ENGINEERING_GATE.md). [Independent trials on both versions](evidence/sidecar-retained-mark-and-reader-gate-2026-12-04.json).

The private Baía worker subsequently recovered a marked delivery after an actual process death. The sidecar kept the original failed model output, reopened the cited PDF text and photo, and recorded a separate deterministic reading with the original attempt ID. The owner and the restarted worker agreed on the delivery ID, revision, receipt and sealed payload digest. RockDev displayed the original source words with the unverified mark. RockDB kept the public description empty pending review. [Supervised recovery and application readback](evidence/sidecar-baia-managed-marked-recovery-2026-12-04.json).

The reader engineering coordinator accounted for all 64 active holds in the frozen Ravina sector. Repeated sweeps retained the first observation times and produced zero additional events. Concurrent workers claimed different evidence groups. A real two-route candidate reached the independent checker. The checker refused its file scope and the publisher created zero branches or pull requests. The ordinary comparison separately found newly exposed access and map prerequisites. [Hold accounting and real candidate refusal](evidence/sidecar-ravina-reader-engineering-check-2026-12-04.json).

The read-only observer at `16d16456` discovered all 15 unresolved physical-parent holds during an ordinary private Ravina upload while source-wide capture was open. An independent client recovered a 12-cell table row, a full-frame preview of the 3,711 × 2,750 original and a byte-identical historical plate. Earlier candidates saw zero items on this same input. The read-only test made zero model calls. [Ravina observer trials](evidence/sidecar-ordinary-ravina-observer-2026-12-04.json).

The first live Ravina proposal run used the commissioned OpenAI subscription. The native client passed a new image and structured-output canary. Four blinded table questions passed independent checks against the exact captured row and column. The six automatically selected holds yielded three abstentions, two partial numeral readings and one invalid appearance reading. All six remained open. The 84-case pilot had 79 questions still unattempted and one physical-parent abstention without an independent answer. [Native attempts and independent score](evidence/sidecar-ravina-first-native-pilot-2026-12-04.json).

The first three-source accounting check matched 2,424 Espinhaço table cells, 384 Ravina table cells and all 487 captured Baía text lines to their originals. It also checked the published gallery placements in both languages and all 66 embedded Baía object frames. Espinhaço exposed a defect in the coverage report. A regenerated inventory block identifier hid matches to current readings even when the native page, pagination state, DOM path and row agreed. The three-photo archive used for this check contains a subset of the original gallery images. [Independent source comparisons](evidence/sidecar-three-source-capture-accounting-2026-12-04.json).

The corrected capture report tied 1,039 Espinhaço cells per language to current import facts. The checker reopened the publisher datasets for each route identity and compared each cited literal. Across both languages, 172 cells still lacked a unique reading and 22 printed question-mark grades retained their uncertainty. Ravina had 158 Portuguese and 140 English cell matches. On Baía the same check exposed broken paragraph boundaries and a project-only entry missing from semantic review. These measurements added zero owner receipts. [Bilingual field bindings and original-photo controls](evidence/sidecar-verified-bilingual-field-bindings-2026-12-04.json).

The next live trial used the production-commissioned subscription in isolation. The sidecar received questions scoped to a source, climb and field. Its answers carried their own page, row or original-photo citations. The independent checker reopened the cited bytes and verified the provider receipt for each attempt. Of 63 questions with independently known positive answers, 56 produced supported readings. The product also checked 37. The six ordinary selections produced one checked literal, one abstention, two missing-evidence holds and two invalid outputs. [Source editions, per-kind results and native attempt evidence](evidence/sidecar-three-source-native-qualification-2026-12-04.json).

| Source and question | Independently supported | Also checked by the product |
| --- | ---: | ---: |
| Baía names, grades, descriptions and explicit unnamed entries | 11 of 11 | 11 |
| Espinhaço printed grades, styles and types | 6 of 6 | 6 |
| Espinhaço attributed action photos | 12 of 12 | 0 |
| Moedinhas drawn routes on three photographs | 2 complete and 4 partial of 6 | 0 |
| Ravina modern caption names, grades and types | 20 of 20 | 20 |
| Ravina historical legend rows | 1 of 3 | 0 |
| Ravina historical panel headings | 0 of 4 | 0 |
| Ravina previously established cliff, used as a control | 0 of 1 | 0 |

The same trial recorded five cases requiring more evidence and sixteen without an independent answer. These include four unresolved Moedinhas rocks and fifteen unresolved Ravina cliffs. Two Ravina physical-parent assertions still lack independent support. Four Baía PDF line probes and three Ravina historical line probes had no scoped drawing target. All new drawings remained pending and the trial issued zero owner receipts. [Abstentions, unavailable targets, and per-photo measurements](evidence/sidecar-three-source-native-qualification-2026-12-04.json).

A separate audit checked every Baía description proposed for repair against the PDF, the frozen field reference and the current importer fact. The importer already had all seven right. Five observer passages ended before the final source line, dropping exposure or exit information. Both other passages contained the repeated description “Slab”. A matching fragment cannot authorize a replacement. A second audit on the three capture ledgers found 953 evidence-bearing placements that would wait indefinitely after the first work budget drained. The repaired sidecar admitted all 953 in batches of four or fewer and kept every placement’s original age. [Original passages, queue-drain simulation and test results](evidence/sidecar-three-source-native-qualification-2026-12-04.json).

Changing one website reader previously queued fresh discovery for both Ravina and Espinhaço. With scoped reader admission, the same three ordinary uploads retained their original job IDs, timestamps and attempt counts. The two website jobs reported which previous reader they needed. The Baía PDF could still run with its installed reader. A frozen run must retain the matching worker for any outstanding work. [Ordinary replay and 48 tests with private PostgreSQL](evidence/sidecar-scoped-reader-admission-2026-12-04.json).

On the full Espinhaço URL edition, the observer initially offered source images for 25 of the 43 gallery placements. Reading the registered 17-photo supplement brought that to 42. A publisher-supplied 873 × 617 rendition recovered the remaining historical sketch. The observer identifies it as a rendition and retains the missing-original hold. The checker reopened all 51 captured image files and compared the served pixels in both languages. [Full-gallery comparison on the original URL intake](evidence/sidecar-espinhaco-complete-gallery-2026-12-04.json).
