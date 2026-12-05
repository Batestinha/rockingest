# Deterministic readers and the Rockingest AI sidecar

The approved design of 4 December 2026 gives an unattended guide import two independently operable services. Rockingest captures the ordinary PDF upload or URL, runs deterministic readers, and publishes what it can establish for each sector. The sidecar follows the resulting evidence and holds. The qualification target includes both services. The same importer must also pass its deterministic tests with the sidecar stopped.

## What crosses the boundary

| Component | Reads | May write |
| --- | --- | --- |
| Rockingest | Immutable originals, versioned readers, its import ledger, owner acknowledgements | Source observations, coverage, holds, sealed RockSuite Climb deliveries and reconciled receipts |
| Read-only sidecar | Edition-scoped hold, coverage and evidence APIs using a read-only identity | Its own append-only observations, proposals, review queue, cursor, alarms and audit history |
| Delivery worker, enabled in a later stage | Checked proposals, exact cited source bytes and current owner revision | Marked proposals through the normal Rockingest approval, seal, delivery and receipt path |
| Reader engineer | Historical Rockingest source, ordinary tests, scoped logs, held source evidence and authorized read-only database projections | A private branch for deterministic readers, assembly, photo and evidence handling, or delivery mapping |
| Independent checker | Frozen baseline and candidate, all independent references, unmeasured views and owner readback | Comparison reports and a signed promotion decision bound to the exact candidate and input set |

The sidecar has no production database credentials, admin engine token, source volume mount, deployment key or permission to write an original. Its read identity is rejected on mutation routes. The engineer cannot edit owner contracts, the user's rules, verifiers, the independent test harness, references, promotion configuration or release credentials. Enforce those permissions in the API, job sandbox and branch promotion service. A prompt asking an agent to respect them provides no access control.

On 5 December the user authorized the external engineering team to change and release the owner contract and its consumers. The internal engineer diagnoses across Rockingest. A benchmark can justify extending its write access to another part of the reading and assembly path. The checker, gate, verifiers, frozen references, Rockexplorer rules and owner contract are protected. The internal engineer files a proposal when a repair belongs there or in a different repository. Each external contract rule requires a regression test, documentation in the affected repository and a change record on the shared board. Both apps and the Rockingest bundle must understand a new shape before the owner admits it. Record the deployed digests and rollback path for each step.

The approved public states cover a climb whose source line is still being processed and a cited, unverified reading awaiting human review. A climb with an unresolved line must say so. A proposed route placement must identify an existing cliff and keep its mark on every public representation, including maps. The cliff may lack a map pin. Every place still requires its proper container. The release check must exercise these states through both applications using the actual public record.

The importer makes zero runtime model calls. The sidecar uses Rockingest's commissioned provider routing with Claude and OpenAI at equal priority, subscriptions before API accounts, and Grok as last resort. A changed provider or model must pass a canary that exercises both vision and structured output. Record provider, model, route, canary identity, input digests, cost and elapsed time. Apply bounded concurrency and retry budgets outside the importer. Pausing the sidecar for WABP leaves ordinary imports running and holds accumulating.

A controller refusal before dispatch can leave another commissioned route eligible within the same request and daily budget. A subscription limit or a reserved attempt with an unconfirmed outcome ends the request. The reservation still counts against the daily cap. The observer retains the original age, last attempt and evidence digests in `providerLivenessAlarm`. An unconfirmed attempt requires reconciliation before the question can be issued again. A proposal that could never start because a canary used the last daily slot follows the existing budget deferral. The original unanswered *Gendarme* attempt produced exactly one alarm when replayed alongside the successful and ineligible Ravina cases. [Native attempt, scope and alarm replay](evidence/sidecar-ravina-unanswered-native-alarm-2026-12-04.json).

## Import, coverage and review

1. As each sector is read, account for every table column and cell, caption, photo, printed number and numbered photo appearance. A coverage entry binds the source location and byte digest to a field or appearance, a documented ignore rule with its reason, or an exact hold. Inventory the originals independently of the reader's output so a skipped row or an unfamiliar heading remains visible.
2. Compare the inventory with the source facts and the current Rockexplorer record. A recognized but dropped style, a missing pitch, or a photo absent from the published climb opens a hold even if that climb already has a receipt. A finished job cannot establish source coverage by itself.
3. Review all new formats and low-confidence readings and take a reproducible random sample of ordinary output. Record selection reasons, sampling population and seed, including items the model declines to read. A confirmed error opens a hold and a linked engineering item with the original assertion and its replacement evidence.
4. Key holds by the edition, sector, source subject or numbered appearance, issue kind and original evidence location. Keep first seen, last attempt, next eligible attempt, last progress, evidence, reader and owner revisions, and the complete sequence of dispositions. Report unassigned, never attempted, overdue, repeatedly failing and disputed holds by age. Alarm on an overdue unclaimed hold or stalled progress. A restart, retry or source-reader upgrade must preserve its age and history. One sector's hold must leave the other sectors eligible.

A numbered PDF can fail before the reader has identified a sector or climb. The observer reads the archived edition’s terminal layout job during section discovery and records an edition-level hold. Its evidence handle opens the captured text or image for a specific page. A technical section containing no entries keeps the hold open. On the 102-page Albarracín source, the scoped client reopened eight pieces of evidence and the engineering ledger retained one item across restart. [Independent archive, HTTP and restart checks](evidence/heldout-albarracin-ordinary-intake-baseline-2026-12-04.json).

The first scanned-table repair learned from one released Albarracín page and was tested against the other 101 pages. On those withheld pages, the checker identified 399 matching printed rows, 350 exact names and 352 exact grades. It also found 49 name mismatches and 18 readings without an exact printed identity in the registered inventory. All of these readings stayed outside the geographic inventory. The underlying source and each row’s location on the page remain available for review. [Seven chapter references and the blind score](evidence/heldout-albarracin-single-page-training-and-blind-table-transfer-2026-12-04.json).

The ordinary `--status` report now distinguishes source and edition scope, current output/capture/comparison completeness, current unresolved or disputed questions, historical or refreshing unresolved questions, and recorded attempt age. A newly discovered edition with no sector output remains in the census. The proposal scheduler excludes historical inventory bindings before its bounded oldest-hold selection; old observations and attempts are preserved. Neither a warm retained snapshot nor zero attempted work is an independent acceptance verdict.

## Proposing a reading and reconciling it

A proposal names the hold, source edition, field, proposed value or abstention, original page or photo, crop or text span, and evidence digest. A checker reopens those bytes. It checks the source identity, numeral, grade against its table, caption placement, and geometry against the printed ink wherever such a check exists. An image attached to the wrong climb fails even if the image itself is valid. Conflicting source readings remain visible. A model's confidence cannot release a hold.

For a numbered website panel, the local printed list can support a marked association with an independently established named cliff when the publisher row and printed number and name match. The association retains the exact original photo and title, key row and numeral regions. It supplies neither a drawing nor a position. A missing original or mismatched panel holds that row. Verified associations from the same edition remain unchanged.

A deterministic reader may independently establish a named physical cliff from two different numbered, locally confined routes on one titled publisher sheet. One sheet is not two independent originals for geographical absence. A separate Rules 9 pending-location path reopens the elected current route-parent and cliff-name revisions, exact bilingual publisher row/panel, verified native appearance receipt and complete sector originals; it keeps the cliff and route spatially unknown and rejects any competing positional evidence. This is pending work, not a verified omission or an AI-only unmarked claim. The signed read-only location packet assigns that sheet one evidence role; native observations cannot settle owner absence by themselves.

A source line can be optically verified while the independent clean-background check still holds its photograph. For such a currently verified historical panel with a specific cleanup hold, the pending line is scoped to the exact full original and Catalog receipt, retains the verified trace and cleanup evidence, and states that photograph cleanup is still needed before display. It never publishes that uncleaned panel as a verified drawing. An independently approved drawing on another original remains unchanged. The pending assessment and each pending line retain their ordinary owner capability/replay gates.

A locally printed multipitch grade can disagree with the publisher’s website table or photo caption. When the bound photo legend supplies explicit numbered grades and lengths and the table gives a different comparable grade sequence, `printed_panel_grade_discrepancy` opens engineering work. The observer retains the original photo and row region, the literal length and grades, and separate citations for the website table and caption. The conflicting source readings remain visible and the effective grade stays unset while the disagreement is unresolved. For an independently established local historical panel, the same hold retains a uniquely parsed single-span grade including its uncertainty and printed length, the underlying optical readings, and separate website table and caption citations. A malformed alternative OCR read is not another vote; a single-span printed row does not establish the whole route’s pitch count or normalize its historical grade.

Eligible AI-originated values carry the owner's field-level `unverified` mark through the sealed payload, owner contribution, current record, RockDB and RockDev. Use the existing review requirement where applicable. A field the owner cannot represent with a mark stays held. A route can belong to a cliff that lacks a map pin when source evidence establishes that cliff. Uncertain containment or coordinates cannot be manufactured to complete a delivery. An independently grounded climb may be delivered with its drawing pending. A failed ink check leaves that line pending and disqualifies the climb from full-source visual verification.

On 4 December, owner `ab73af8a` rejected an explicit pending line. Its validator accepted a previously received Espinhaço pitch with two drawings, then returned `climb_processing_not_allowed` when the checker added a pending-line declaration. It returned the same refusal with both drawings removed. Of the 14 Espinhaço climbs awaiting a first receipt on that cut, nine had only a line hold, one also lacked a photograph and four lacked a supported rock identity. [Original accepted pitch, two refusals and counts](evidence/sidecar-marked-delivery-preflight-2026-12-04.json).

On 5 December, Rockexplorer released its 2.15.1 contract. Its reader reproduced 145 existing owner states, 868 historical receipts and every recorded pitch count in a 25-climb multipitch sample. Rockingest and the owner have separate release stages. The owner can accept new states only after both apps and the producer understand them. At the staging readback, production still ran owner `1d29d415` and engine `badfeae2`. The two compiled apps passed all eight marked-cliff and pending-assessment checks. On both phones the test moved the camera to the known boulder and verified that its pin appeared while the unpositioned route and cliff stayed unpinned. [Package, browser and production readbacks](evidence/reader-first-staging-and-settled-ravina-engineering-2026-12-05.json).

Replays use stable evidence and idempotency identities. Reconcile a lost acknowledgement with the owner's accepted revision before issuing another delivery. When a later deterministic reader independently reproduces a marked value, recheck both inputs and the current contribution, then clear the mark through a versioned owner operation. Disagreement keeps both readings, opens a review hold, and preserves the visible assertion and its history. Human corrections and other sources' contributions retain their authority.

## Reader engineering and promotion

Give each new eligible hold to the internal engineer first. Keep its original age, the source edition, the observed symptom and the exact code that produced it. If waiting would stall qualification, the external engineer can make the repair and retain the before-state for a subsequent blind attempt. For each attempt, preserve what the engineer could read, its diagnosis, its candidate branch or proposal, the independent decision and the reason it stopped. Record missing evidence, unreachable code, narrow task framing, model failure and checker error separately when evidence establishes the cause.

A historical benchmark runs the internal engineer against the code and evidence available before the repair. The external fix and independent expectations stay with the checker. An engineer can solve the case with a different implementation. Count a pass when the checker confirms both the diagnosis and the repair under the applicable promotion rules. Record the author of the original fix independently of later benchmark passes. A broad change requires fresh ordinary baseline and candidate runs on Baía, Espinhaço and Ravina, with actual receiver readback. The checker compares verified fields, target holds, new holds and all changed unmeasured views. A successful old benchmark cannot promote its historical patch into the current release.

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

The deployed owner’s validator refused an unverified mark on both `parentId` and `climb[rockId]`, including with marking enabled. It accepted the control contribution with the existing physical cliff. A supported mark on location text describes that text alone. An AI-only assignment of a climb to its photographed cliff therefore stays held under the field-marking rule. The current public projection also retains the previously accepted description while a marked revision awaits human review. [Owner rules, a retained marked description and public and editor projections](evidence/sidecar-ravina-physical-surface-2026-12-04.json).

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

On the same edition, the reviewer compared the archived publisher evidence with two sets of accepted owner records. It found 68 missing styles, 68 missing route types, two missing printed grades and five missing action photos in the earlier records. The later records contained all 143. The reviewer caught 14 of the 20 known Adventure omissions. Six lacked a unique binding between the publisher row and the climb. On the later records 1,914 comparisons remained unverified. When two sources disagreed on a pitch reading, the observer preserved its original hold age and raised the overdue alarm. [Source coverage, accepted records and hold migration](evidence/sidecar-espinhaco-acknowledged-sector-review-2026-12-04.json).

The next reviewer caught all 20 known Adventure omissions on those same historical deliveries. Six more climbs could be bound to their publisher rows after the checker accounted for a route’s child pitches and browser whitespace in a different column. It identified 76 missing styles, 76 missing route types, two printed grades and five action photos. Each of the 159 findings resolved against a later accepted payload. The comparison covered 76 earlier and 88 later guidebook receipts. On the later deliveries, 377 comparisons matched and 1,892 still lacked verification. [Publisher cells and both sets of accepted payloads](evidence/sidecar-espinhaco-receipted-classification-review-2026-12-04.json).

When a visual canary used the last daily call, the old broker left the waiting proposal in a terminal state. The revised broker records when an unpaid request can resume. A worker restart preserved the original request, source evidence and hold age. The combined worker and broker resumed once after UTC rollover under a controlled provider. In a separate ordinary Ravina selection test, a counting peer reopened evidence for 256 requests across 24 fields. All 64 source holds retained their age. [Exact inputs, prior failure and recovery tests](evidence/sidecar-ravina-selection-and-budget-recovery-2026-12-04.json).

The Ravina sidecar reread six historical photo questions using a separately commissioned image-only contract. Four panel headings matched both the preregistered text and its location on the photograph. Of the three numbered legend entries, one retained its earlier supported reading and two proposed boxes extended outside the cited row. All seven questions still required independent product review. [Native attempts, replay and frozen image checks](evidence/sidecar-ravina-historical-image-contract-2026-12-04.json).

The engineering dispatcher recovered 48 Ravina items when their missing source profile became available. Restarting the process preserved the work request and the first-seen dates. The separate review service rejected a submitted two-climb branch that changed files outside the permitted reader set. This trial exercised dispatch and rejection. It made zero native engineering calls and promoted zero branches. [Work journal and independent review decision](evidence/sidecar-supervised-reader-engineering-2026-12-04.json).

The Ravina importer subsequently attached the placemark topo and sector overview to the existing edition. It issued current assessment questions for the location of *Linha de tiro* and the sector map image. The read-only HTTP feed reopened the two publisher pages, the linked KML, all six image sources and the scope manifest for each question. Repeat uploads preserved both component identities and the earlier Baía delivery history. The owner still held zero Ravina climb receipts. [Ordinary replay and signed original readbacks](evidence/sidecar-ravina-authenticated-sector-capture-2026-12-04.json).

The next read-only trial exposed a break between the importer and the sidecar. The importer knew which supplement supplied two photographs, but the signed feed dropped that provenance. After the repair the checker reopened the same nine original bodies and matched both images to their uploaded supplement and publisher URLs. The commissioned model then classified nine of nine sources correctly for the named cliff’s location and nine of nine for the sector map image. The two questions shared the same originals. Neither yielded an individual position or a geographic map image. The authenticated owner ledger held zero Ravina climb receipts. [Signed evidence, original-source scores and receiver ledger](evidence/sidecar-ravina-native-website-assessments-2026-12-04.json).

The physical-surface study then supplied each eligible route’s full photograph and checked trace to the commissioned model. One of two questions returned a correct visual observation. A missing provider response left the second question open. Replaying all three outcomes, including the incomplete-trace control, used zero further calls. Source-supported cliff identity, missing coordinates and permission to publish each require their own checks. [Native responses and exact owner state](evidence/sidecar-ravina-physical-sheet-and-sector-2026-12-04.json).

The engineering consumer and broker can bind a campaign to its provider, model and reasoning effort. On 4 December the two available OpenAI subscriptions returned six and two models through their authenticated native catalogues. Both omitted the required GPT-6.2-Sol. The deployed parser-repair policy selected GPT-6.1-Sol. The private check reported the unavailable campaign engineer and launched zero model turns. This session’s separately provided GPT-6.2-Sol implementation subagents continued the engineering bouts. [Exact route and current subscription observations](evidence/sidecar-pinned-engineer-admission-2026-12-04.json).

On 5 December the private Ravina broker ran its vision canary and one ordinary engineering request on a commissioned GPT-6.1-Sol subscription at high reasoning. The broker rejected the response. It kept the original hold, age, event and native receipt. It created zero branches. A changed response contract now offers the model only the work identifiers, evidence, reader paths and baseline digests in that request. The broker checks each combination and records a specific refusal when it can identify the defect. A single reconsideration of a settled invalid response requires the original receipt, the same reopened evidence and a fresh canary. The checker exercised the contract on Ravina’s five evidence references and seven allowed readers. [Native outcome and independent protocol checks](evidence/reader-first-staging-and-settled-ravina-engineering-2026-12-05.json).

### Explicit anonymous physical face study (review only)

A source-supported unnamed cliff is not a sector name and does not require an
invented proper name. The source must identify a distinct physical rock; the
mere presence of a route row or parked line does not establish that identity.
The ordinary website physical-parent proposal still requires its existing
evidence. A separate commissioned, opt-in study can compare a numbered rock
region without asserting a parent, accepting an anonymous identity, clearing
an engineering hold, drawing a route, or claiming known or absent coordinates.

The study asks the dedicated scoped observer endpoint
`/guide-observer/v1/editions/{source}/{edition}/sections/{inventory}/anonymous-face-study/{subject}`
for one **current held** subject. It requires a uniquely bound native
publisher row, the actually cited original placement, and at least one
separately bound current visible numbered peer on that same original. Up to
five such rows and three distinct full-frame publisher originals are retained.
An additional same-sector original is **context**, not a route appearance or a
second independently attributed view. Both source and publisher-object
identities must remain distinct; translations, renditions, or crops are not
additional originals. The explicit study is separately callable; its immutable strategy/question
is also used by the separately opt-in ordinary observer described below. It
has no owner-attestation path. The source evidence endpoint rechecks the exact
inventory and question and reopens archived bytes under its existing
short-lived capability.

An explicitly omitted climb name can be represented as null, rather than
turning a publisher question mark into a proper name. This requires the
current source-name omission proof and exactly matched, re-opened native
publisher rows from both captured languages for the same publisher row ID,
both literally printing the omission. The alternate row remains a separate
signed text reference. In a retained shared-photographed-face observation, the
study can select comparison originals from the recorded existing-rock
alternative roster instead of unrelated sector photographs. A comparison
group label is only a coverage selector, not a physical identity. Every
candidate occurrence remains listed, including unselected views. The
comparison images are review context: the model cannot add a second
numbered occurrence on one where the source did not bind the target labels.
A singleton with a current source physical-identity hold returns
`anonymous_face_single_number_existing_identity_unresolved` without native
dispatch. A separately obtained camera view must be genuinely admitted and
source-bound; unrelated article text, image similarity or an unmatched view
must not turn this into proof of a distinct rock.

An offline retained Espinhaço study of the 93-received, 102-entry cut reopened
exact bilingual catalogue bodies and selected native gallery originals. The
two climbs on one common original can now both produce the same pair's
review-only packet (one deliberate native request is sufficient); the
three literal omitted names remain null. Two singleton holds are still
refused. The several comparison photographs are not evidence of
non-duplication, individual coordinates, or a new physical parent. The
small local replay archive is not the live registered original and gives
no current owner or publication claim. See
[evidence of the four retained physical identities](evidence/espinhaco-moedinhas-four-physical-identities-2026-12-05.json).

A native response can abstain or propose one clipped image region, with
individual numeral boxes and source stroke fragments for at least two exact
members, including the held target. Additional views must independently
cite their own numerals/fragments and the same members. Structural checks
reject unknown, duplicated, crossed/out-of-region and inconsistent scopes;
they are not independent optical or physical verification. Candidate
identities are canonical under member/view reordering but are not an owner
key; a different region or a different source question is a different
candidate. Every result preserves the physical-parent and line holds, and a
valid proposed rock has explicit unknown name and unresolved location.
Independent source/optical review and the existing owner evidence contract
remain necessary; this study does not define a new acceptance rule.

The read-only optical audit of a valid anonymous-face proposal uses the exact
signed whole-frame **JPEG rendition** that reached the native model, with
its source and read SHA-256 and actual dimensions re-opened. Model coordinates
0–1000 are normalized separately on each axis: for a frame of width W and
height H, a point (x,y) maps to (xW/1000,yH/1000), not to raw image pixels.
The unchanged optical reader independently locates and corroborates the
printed number. Exactly one verified number must be in the submitted box.
Each interpolated fragment sample must lie on the same connected source
colour component as that number, not on a different number or unrelated
ink, and the cross-section to the independently decoded route must stay
in that paint without crossing bare rock. An independently unresolved
route or shared component remains held.
The original submitted values and measured misses are visible. A successful
fragment is not a verified full-length line or a replacement for any native
source trace that was already checked.

A same-photographed-surface diagnostic may use independently decoded
complete paths and the stock natural-rock texture test on the rendition.
The proposed region's full boundary is not independently measured. Existing
named comparison frames are tested only where there is independently
resolved route-bearing context and the stock source-feature registration
can operate on those natural pixels. Every unselected or unmeasured
comparison remains explicit; a missing overlap does not establish a
different or unique rock. Both the physical identity and the proposal's
full line remain pending. No interpretation from this audit forms an owner
offer. The ordinary signed packet and native response schema are unchanged.

The trusted broker bounds this new deterministic child to the existing
three full-frame JPEGs, original preview byte/dimension limits, at most
64 candidate discs per frame, and 30 seconds, with only bounded evidence
bytes and no provider/owner credentials. Fresh responses retain the
diagnostic in their checks. An already settled, structurally valid result
can append a separate optical review from its exact immutable native
receipt, call and reopened source evidence. No new native attempt is allowed
on this recheck, including if the old journal is absent. The original result
remains unmodified. The normal observer rechecks a current eligible retained
result once (bounded transient retries only), appends the read-only
observation to ordinary exported records, and preserves every hold age and
native attempt count. The explicit study CLI accepts
--recheck-attempt with the exact prior native attempt ID, existing expected
key and normal scoped broker credentials instead of --dispatch. It refuses
a changed scope or missing attempt and cannot create a new charge.


Operator (scoped observer credentials and separate normal commissioned broker,
private study budget only; no direct database access by the client):

```sh
python -m rockingest_guide_observer.anonymous_face_study \
  --feed-origin "$FEED_ORIGIN" --feed-token-file "$FEED_TOKEN_FILE" \
  --source "$SOURCE" --edition "$EDITION" --inventory "$INVENTORY" \
  --subject "$SUBJECT"
```

This emits a no-dispatch plan with the exact current question, reopened
evidence digests and immutable proposal key (no credentials). For an
independently approved question, commission the broker using its normal
`canary --website-assessment websiteAnonymousFace` operation and the existing
provider policy, then repeat the same command with
`--dispatch --expected-key "$WITNESSED_KEY" --broker-origin "$BROKER_ORIGIN"
--broker-token-file "$BROKER_TOKEN_FILE"`. The field has a separate visual
and structured-output canary with a distinct negative face; an uncommissioned
request makes no call. The study uses only one current canaried route per
request and the ordinary durable broker journal and budget. A replay of a
settled attempt reopens its evidence and cannot charge again; a changed
question must be deliberately reviewed and authorized separately. Do not
repeat an ambiguous native outcome.

### Interrupted website inventory refresh (engine schema 77)

A reader/evidence upgrade can publish a genuine catalogue preview (stage 0)
before the optical worker has completed. A preview is not the previous reader's
appearance inventory. In ordinary source import progress and observer section
and item listings, `inventoryContinuity.current` always describes the actual
current immutable unit, including reader and source evidence bases. The latest
older optical (stage 1–3) and settled (stage 3) candidates in that exact edition
and section are exposed separately as `retainedOptical` / `retainedSettled`,
with `binding: historical_not_current`. Legacy inventories lack the independent
source evidence basis; their evidence relation is explicitly `unknown`.
A retained immutable candidate is not a claim that it previously held the head.

While a replacement preview awaits optics, the section is `refresh_pending`.
Previously observed holds retain their original age and snapshot; a missing
preview row neither resolves nor verifies a previous hold. The observer does
not dispatch engineering/native work or acknowledged-record comparisons for
this preview. Its capture accounting reports the refresh prerequisite instead
of joining older facts. A new stage 1 or 2 supplies new ordinary optics; prior
publication checks/owner receipts remain separately identified until settlement.
A completed stage 3 resumes current receipt projection. An older duplicate
immutable unit cannot replace a newer current head.

The authenticated ordinary progress endpoint accepts an explicit historical
read: `GET /sources/{sourceId}/import-progress?documentId={exactEditionId}&section={exactSection}&historyInventoryId={retainedId}&offset=0&limit=50`.
It returns only a retained optical/settled ID advertised for that exact
section, with a current ID and bounded historical entries. Dynamic current owner and
verification projections are not attached. A separate `sameEditionAcknowledgments`
list on the historical page, and its corresponding retained count in ordinary
progress, use exact immutable same-edition sealed delivery assembly/subject
identities. They are acknowledgments at the time of reading, not claims about
current preview subjects or a historical owner-head date. This does not grant an observer
capability; its existing current-only evidence/item routes still reject prior
inventory IDs. New capture/edition identities cannot inherit old readings or
owner proof. The history indexes support already-interrupted legacy editions
without rewriting any inventory or rebuilding optics. Schema 77 must be
installed through normal guarded engine migration before serving this version.

### Website printed grade conflict (read-only proposal profile)

`websiteGradeConflict` is independent of the ordinary grade-literal and grade conversion
questions. A current `printed_panel_grade_discrepancy` hold can admit a proposal
only with one exact accepted, receipt-bound source climb with no effective grade,
both publisher table mirrors, both numbered modern captions, the corresponding
modern original, the distinct historical sheet and both its archived caption
placements, and an exact native rectangle crop of the printed legend row. The
normal signed `/coverage` adds the packet; the same current owner receipt, source
subject, edition, inventory, row, original and crop are rechecked on reopening
every capability. Missing, ambiguous or changed originals cannot dispatch.

The native strategy `rockingest.guide-website-grade-conflict.v1` has its own
randomized visual + structured canary `guide-website-grade-conflict-visual-schema-v1`
and immutable question key. It is not authorized by an older generic grade or
map canary. A bounded study enumerates normal coverage, selects the first
eligible returned packet, opens all ten signed references, and either refuses
without spend or admits one commissioned native call. The ordinary worker uses
the same capture/subject question and broker job identity. A replay uses that
journal; a stale receipt or source presentation is not silently substituted.
See `python -m rockingest_guide_observer.grade_conflict_study --help` and the
existing broker `canary --website-assessment websiteGradeConflict` CLI.

The review reports the subtitle **in conflict**, independently scored literal
extraction and unresolved source precedence. Bilingual mirrors are not
independent votes, the crop is not a second original, and commas do not assert
pitch number/order or grade-system conversion. Independent deterministic checks
bind exact known literals to their own cited source; unreadable rows may abstain.
The only proposal is a provisional cited *source reading*; it remains
unverified, effective grade null, hold and pitch uncertainty retained. No owner
mark, offer, delivery or content mutation is issued by this profile; even a
plausible provisional reading requires independent resolution or a future
separately qualified visibly marked contract across both consuming apps before
delivery. A successful visual/native response is not a successful grade resolution.

An uncommissioned grade-conflict profile is a predispatch condition, not a
native attempt: the ordinary worker retains the original job age and restores
its run budget, with a minimum 15-minute cooldown until field commissioning
becomes available. It can continue to other eligible work. Existing ambiguous
native attempts and completed judgments never qualify for this deferral.

#### Grade-conflict visual commissioning v2

The first private grade field canary's provider response was rejected. Its
native digest and usage survived, but the old broker did not retain enough
safe structure to determine which expected field differed. The new synthetic
canary uses an independently randomized visual grade and number, a separate
printed grade label with no dangling row delimiter, and an unambiguous list
of exactly five requested evidence IDs. The production prompt separately
clarifies the captured whole table/caption reading versus a historical row's
field delimiter. Neither the output schema, exact expected answer nor actual
source-evidence audit is weakened.

Canary attempts retain safe synthetic expectations, count/shape diagnostics,
exact-reference match categories, bounded field comparison categories,
known synthetic grade/delimiter alternatives and the original native and
fixture digests. No arbitrary model text, unknown identifiers or account or
guide data is copied into these diagnostics. The new profile is separately
commissioned; cooldowns on its exact predecessor and base route continue to
apply. Its source-question work identity is unchanged, preserving any
existing completed or unconfirmed native job across commissioning upgrades.

### Shared physical-photo scope and immutable website pages

A current website inventory can advertise ordinary anonymous-face review
packets with the read API's explicitly enabled
`ENGINE_GUIDE_OBSERVER_ANONYMOUS_FACE_QUESTIONS` (off by default).
The normal worker schedules the deterministic representative of each exact
publisher-row/photo scope; identical manual-study request identities replay
the existing broker result. All members' ages/holds remain independently
visible, and a native answer is review-only even if it describes a shared
face. No automatic cliff, line, coordinate, mark or owner write follows
from this field. The normal separately commissioned field-specific vision
and structured canary plus provider policy are required.

Website item pages reuse only bounded unsigned indexes in the service process.
Authorization and the current inventory/edition are tested on every request;
a repeatable-read dependency roster covers the current source's facts,
approvals, revocations, publication heads, receipts and proof registrations,
and original file identities. Any relevant change rebuilds normally and
rejects a changed continuation snapshot. The cache neither supplies evidence
authority nor changes the independent checks. If it exceeds the cap, the
stock uncached reading remains authoritative. Transport observations
separate deadline exhaustion from network failure and hold the latest safe
request category/phase/status/timing instead of raw sensitive request data.

### Content-only sibling revisions and source whereabouts evidence

A source-provided whereabouts description cites the matching explicit location
observations and any real context traversed to reach them. Reading another
field on the same subject (a grade scale, historical event, photo, etc.) does
not make that reading evidence for the location. A location reconstructed
from a containing place instead retains its actual relation, spatial and named
context witnesses; it never supplies a climb or cliff coordinate. A previously
sealed revision containing unrelated hint evidence is not silently rewritten:
the normal authenticated receipt lookup resolves its existing key first.
Only an absent receipt allows the ordinary changed-evidence path to supersede
and independently assemble a new payload. Earlier accepted payloads and
receipts retain their exact historic bytes.

Shared path context already accepted with the present gap-aware proof remains
on that proof recipe when a sibling changes another source field. The current
calculation comes from the retained source input and issuer proof, not from
copying the owner's geometry. The producer can reuse the independently
authenticated same-source context revision only when all claim content,
evidence, scope and aliases match; a higher local acknowledged revision is
reused only if its last acknowledged content hash proves the exact candidate
and the active owner contribution still gives the same complete claim.
Changed proof, geometry, evidence, ownership or ambiguity retains ordinary
recalculation/review. This is not a new delivery rule or sidecar promotion
permission.

### Frozen multi-source qualification

An ordinary frozen three-source roster may now bind separately registered
current editions to one immutable aggregate native budget. Source, original,
field and commissioned subscription route admission is enforced before native
work; the same broker journal reserves profile canaries and calls atomically.
An empty approved route roster still provides complete read-only planning,
subject hold accounting and explicit unscored fields. The shared-face ledger
retains distinct held subjects rather than adding up group membership rows.
For newly issued aggregate qualification windows, a reviewed scope may also
explicitly admit an actually commissioned Grok/xAI **subscription** route.
The ordinary broker continues to rank Claude/OpenAI first and xAI last
within the exact admitted routes. Each provider/model/profile needs its own
vision and structured canary; API access, an unknown credential generation
or an unlisted route is not admitted. The stored window digest and prior
calls, caps and source route roster remain immutable: a historical grant
cannot gain a route or budget from this contract extension. Legacy
single-source v1 window admission remains unchanged.
The ordinary finite watch parks once all due work is settled or durably
waiting, without interrupting a native call and without claiming source
completion. Per-source current deterministic matches/mismatches and unscored
reasons complement, not replace, the separately controlled independent
references. See the normal [frozen qualification entry points](../workers/guide_observer/README.md#frozen-multi-source-qualification-private-only).

### Captured linked overview photographs (physical-face observation)

A website's sector catalogue and its route-bearing gallery can be accompanied
by a separate overview on the **same immutable source edition**. The
deterministic reader now reopens a uniquely linked authored section of such an
overview for still-unresolved physical-parent records with an already verified
source trace. It requires two current language placements, the exact native
section link to the corresponding sector, the ordered Wix source collection,
and the exact captured image URL/body. On older frozen inventory versions that
omit the gallery caption metadata, it binds the raw original HTML's physically
rendered image to the same stored native DOM path and unique image asset, then
reads the bound source collection; it does not treat matching names or slugs
as proof by themselves.

The additional reader computes reciprocal, spatially distinct local image
correspondences around the existing trace, excludes coloured ink, printed
numbers/words, and checks robust two-dimensional texture on both sides of the
climbed corridor. The source and comparison frames and correspondence
coordinates are retained; supported corridor coverage is reported separately
from the two endpoints. This permits a genuine **partial physical surface
observation**, not transfer of a route trace, without asserting a false full
route coverage.

This observation is written only to the held inventory appearance. The reader
reopens the current verified trace requirement (same subject/number, slot,
source citation, original body, and geometry hash) and preserves the separate
publisher names/wording even if they differ. It makes no physical-parent
assignment, does not merge or split a rock from a heading, does not create a
coordinate or an omission, does not mark a source review as verified, and does
not alter existing drawing proof or owner eligibility. An unbound or conflicting
capture, missing bytes, duplicate image, unrelated section, or insufficient
registration remains unresolved. The analysis is bounded (eight held
appearances, sixty-four pairs) and runs outside the inventory-write transaction;
a complete scan may be reused under the exact current source/trace/read
generation after all retained comparison and original bytes reopen. An
incomplete scan is never sealed as a completed observation scan or as source
absence.

Focused tests include original legacy-shaped DOM and multilingual conflicting
controls, protected geometry-digest binding, positive partial registration,
unrelated and one-sided surface negatives, and exact cache replays. The optional
retained-source regression exercises these checks against a current four-hold
inventory, 14 separately captured overview photographs in its existing source
archive, and a previously verified geometry roster. It is a local source
observation fixture, not a qualification receipt or deployed behavior.

The optional normal read-only sidecar profile
`websiteRelatedSurfaceIdentity` is a *different* question from the shared
anonymous-face/multi-number profile. It is available only for a genuinely
current, still-held single-number observation with deterministic registered
target-to-peer surface evidence. The source API must re-open the same source
edition, exact current verified trace requirement, both native publisher table
rows and primary gallery placement, the separately captured related overview
image and authored captions in both languages, and the complete bounded
roster of existing documented feature alternatives. Each alternative is
itself tied to a currently retained ordinary source subject/record, exact
authored description or named-gallery caption and its own actual registered
comparison original(s). An old source prose block larger than ordinary
coverage's text cap contributes only the exact verified named subheading
excerpt; no new source claim is inferred by cutting that block. Changed,
crossed, unknown, truncated or absent evidence withholds the packet.

The source side is opt-in:
`ENGINE_GUIDE_OBSERVER_RELATED_SURFACE_QUESTIONS=enabled` on the private
read-only guide-observer API role only. The ordinary signed `/coverage`
roster and `/evidence` capability path expose the field. Authorization,
expiry, current inventory and original byte checks remain those of the
existing source API; no new owner/producer grant is needed. The coverage
packet and the proposal journal identity bind the comparison scope, the
registered observation and all selected native original IDs. A mere current
inventory-pointer change with identical evidence cannot create another
billable broker key; stale capabilities and changed returned evidence are
still refused.

The broker uses its existing finite routed provider policy and its separately
versioned `rockingest.guide-website-related-surface-identity.v1` strategy and
`guide-website-related-surface-identity-canary-v1` visual/structured canary.
It proposes one *existing* enumerated feature only after citing the target
and registered peer and both captions/table rows and the competing feature
citations/photos. It has explicit abstention, strict known candidate/evidence
IDs and no arbitrary owner record payload. All successful native readings
stay review-only and the physical-parent hold remains pending; an existing
verified route trace does not become pending or acquire an invented geometry.
The existing anonymous-face and other broker profiles retain their keys.
Neither this field nor its canary can authorize a parent, coordinates, an
omission, a new unnamed physical entity or delivery.

The stock ordinary operator entrypoints are unchanged; after a normal
deterministic source refresh exposes the exact observation, use the existing
scoped read-only observer state and the normal proposal worker's
`--plan-only --native-field websiteRelatedSurfaceIdentity --once` until
the ordinary current capture plan is complete. No broker credentials or
marked writer are provided for planning. Re-open the planned signed packet and
inspect it independently; a zero-case plan or stale/slow read is a refusal,
not a commissioned case. In a separately authorized finite, non-writing
study, the existing broker CLI
`python -m rockingest_engine.guide_proposal_broker canary --website-assessment websiteRelatedSurfaceIdentity`
commissions the real selected route on this exact distinct schema before a
normal `--native-field websiteRelatedSurfaceIdentity` worker turn. Existing
journal, spend/route cooldowns, scope fence, pause and source evidence
reopening remain mandatory. Never start a new broker database or repeat an
unknown/ambiguous paid call merely because the previous source inventory or
field name changed. A new canary cannot itself qualify source content.

A settled website sector can refresh this one non-authoritative source
observation without re-running unrelated optical, preparation, assembly, or
publication work. The separate foreground
`python -m website_related_surface_refresh --edition ... --section ... --inventory ... --source-job ...`
defaults to a dry read. It reopens the exact current source job and settled
inventory, all eligible held trace requirements, original page/frames and
overview peers. A valid retained full-source optical checkpoint is preferred;
otherwise it reruns the existing bounded reader on only the affected original
frames and checks each complete geometry and bilingual placement against the
native verified requirement. Under `--apply`, the same source/current
scope and requirement receipts must still hold under the ordinary reader
lease. It creates an immutable extension receipt and inventory only when
there is a real observation difference. Every other entry/appearance and the
prior reader and source-evidence bases must remain identical. No native
proposal, model dispatch, owner send, new approval, source fact, or
production automatic-import activation is invoked. The ordinary full
foreground remains responsible for the main source interpretation/publication.
