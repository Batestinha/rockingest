# Major design failure in unattended Rockingest ingestion

**Rockingest never demonstrated unattended ingestion of the three complete sources. Rockingest retired the scheduler and recovery system on 28 November 2026.**

In October, the system repeatedly needed engineering intervention on Cabo da Roca. In the November 28 observation, seven engine releases addressed stalls. Between 16:43 and 20:17 UTC the delivery ledger recorded one update and zero first-time climb deliveries. The formal 48-hour qualification never started. Rockingest removed the dispatcher and recovery loops, stopped its production workers, and kept the source evidence and delivery receipts available for review. The requirement for a replacement is recorded in the [complete-source qualification procedure](UNATTENDED_QUALIFICATION.md).

The October 15 escalation recorded how little source material reached verified completion and how often engineers had to intervene.

**Measured impact**

The audited window was **2026-10-15 16:20:42–19:20:42 UTC**.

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

Correction and verification accounted for approximately **94% of recorded execution time**. Interruptions, deployment holds and queueing also contributed to elapsed time. All 96 provider calls had returned successfully by the time of the audit.

The 1,323 constructed pages included English and Portuguese editions. The 55 calls on the Espinhaço page covered two dense topo images, several subdivisions and multiple correction chains. The page counter advanced only after all applicable work had finished. Baía's separate 20-page run reported 1,407 ready facts. Neither observation established complete, correct imports into Rockexplorer.

**Observed design faults**

1. **First-pass acceptance was low.** Of 19 fresh drafts from the configured GPT-6 Luna extractor, 18 failed evidence checks or their first AI review. Findings included unsupported identity citations, attributes assigned to the wrong target, incorrect field meanings and duplicate references.
2. **Small corrections triggered broad reviews.** Each correction could change at most six attributes. The next review reassessed coverage across the whole target region. Dense pages accumulated repeated rounds over grades, route ownership, circles, crosses and connecting lines.
3. **Recovery kept repeating unresolved work.** The engine compared hashes of candidate content and issue text, kept a short history, subdivided work and rotated models. A wording change could conceal a recurring defect. Delayed corrections continued even at the maximum subdivision depth.
4. **Job counts hid the cost of repair.** Fresh work received turns, but repair and verification consumed most of the measured execution time. One Espinhaço page accounted for 87.5 minutes.
5. **Accepted reviews admitted incorrect relationships.** One accepted review duplicated Bloco Superior across pages. A subsequent consistency check withheld 45 affected facts and queued them for repair.
6. **Status reports overstated progress.** Healthy services, completed calls and deployed fixes showed activity. The reports provided no proof that the outstanding climbs had reached Rockexplorer.

The October audit traced these behaviors to `recovery.py`, `workflows.py`, `db.py`, `provider.py` and `review_feedback.py` in the engine revision examined. The audit did not isolate the contribution of each mechanism.

**Acceptance criteria recorded in October**

These were the checks the team set for closing the escalation. They remained open when the design was retired.

- [ ] A revised ingestion/recovery design explicitly addresses the faults above, with measurable progress and regression criteria defined before qualification.
- [ ] Rockingest's own configured agents fully process **both Baía do Mexilhoeiro and Cabo da Roca** into correct, source-grounded, review-ready facts without engineering or operator processing actions during the qualification run. Preserve the existing originals, receipts and human decisions; use an isolated fresh qualification run where needed.
- [ ] Quality checks cover source-wide containment and identity, complete meaningful text attributes, access/hazards/history, topo lines and map relationships, evidence alignment, and genuine uncertainty/conflicts. Include Baía's area introduction, Boulder S containment and Alicate de Crimpar's Boulder C/line 3 mapping, plus Cabo's Moedinhas, Bloco Superior and dense Espinhaço evidence.
- [ ] Native recovery drills demonstrate substantive progress through repeated semantic errors, conflicting interpretations and worker interruptions. Recurring failures trigger an effective alternate strategy automatically, with no fabricated facts, engineer-authored agent outputs, discarded coverage or automatic human approvals.
- [ ] A dense-page fairness drill shows other source pages continue to advance. Report complete source coverage, first-pass acceptance, review/correction time, repeated findings, useful completion per active hour and external waiting against the audited baseline. A faster partial subset is insufficient for closure.
- [ ] Current-state evidence proves required automatic work is finished for both sources and their review surfaces remain usable. Human fact approval remains a separate authenticated action.

The escalation stayed open because the system failed to complete the sources. Deployments, healthy services, successful API calls and increases in ready facts never established that outcome.

**Evidence and October operating state**

The audit stored detailed evidence on the development host and included a portable [measurement summary](evidence/rockingest-major-design-failure-2026-10-15.json). The evidence directory was
`/home/sidecar/rockingest-ingestion-supervision-20261014-audit/`

- `throughput-diagnosis-20261015T1920.json` — summary, SHA-256 `e13eb2f679058bfe7583be8237e9fc74234bafb83da3c709a00fa00326caa750`.
- `throughput-20261015T1920.json` — bounded read-only attempt, outcome and execution-time audit, SHA-256 `9438361d5ec6fa093dc231a3fa84634b2636233e8d6e430c8812b17098d4f139`.
- `cross-page-identity-live-qualified.json` — automatic withholding of the 45 incorrectly accepted facts and queued native repair.
- `native-duplicate-reference-input.json` — actual Moedinhas duplicate-declaration failure.
- `supervision-pause-20261015T1920.json` — pause and pending-release record.

At the 2026-10-15 19:26 UTC deployment check, engine release `4b20b61d3b7e` remained active. Qualified update `3d89ca3a21b7` was imported and staged but not activated. Its 59 passing checks covered ambiguous amendments and withheld-fact repair priority. The complete-source requirement remained open.

At the October 15 handoff, the user's autonomous supervision goal was **paused**. The escalation recorded the instructions to preserve evidence and approvals, require explicit website PDF selection, keep `https://cabodaroca.pt/` as the website base, and proceed without rollbacks.

## Baía foreground trial

On 28 November 2026 an isolated foreground import of the frozen 20-page Baía do
Mexilhoeiro PDF delivered **0 of 140 numbered climbs**. An independent process
read Rockexplorer's source snapshot before and after. RockDB verified the
3,903,375-byte original. The references covered 34 rocks, 64 photographs and
142 numbered line appearances. Two climbs appeared in two photographs each.

The first attempt found 531 verified fields and approved zero. Baía had no
recorded uploader or previous human reviewer. After Platform issued its
Rockingest service identity, the same 531 fields received automatic approval.
In a fresh engine database with additional rock relationships and locality
evidence, two grants sealed 759 decisions. The assembly used 747 distinct
approved revisions and produced 140 candidates. No candidate had a verified
photograph and line ready for delivery. The delivery queue stayed empty.

The independent comparison matched 100 of 142 line appearances. It found 36
incorrect traces, one incorrect number position and five missing lines.
On page 3, panel 4, the reader identified *Alicate de Crimpar*, problem C3,
and grade 6c+. Its line deviated by 111.9 pixels from the hand trace. Native
ink registration reduced the deviation to 110.0 pixels. The tolerance was
10 pixels in a 578 × 820 page. The trial stopped there. The cold foreground
command took 13.3 seconds and made zero model-provider calls. Production
processing stayed retired and the 48-hour qualification did not start.
[Measured trial record](evidence/baia-foreground-2026-11-28.json).

The reader and scorer ran in separate containers. The reader mounted only
the PDF and its output. It used the native RockDB archive, the Rockexplorer
climbing API, the isolated Platform issuer and a fresh Rockingest database
marked `rockingest.qualification=foreground` in automatic mode. The
scorer could read the frozen reference, the original and the run output.
The following commands show the two entry points with their container mount
paths. The source guard, TLS trust and private peer credentials came from
the isolated environment.

```sh
python -B /qualification/foreground_boulder_guide.py \
  --pdf /input/guide.pdf \
  --sha256 e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c \
  --source-id fe13bb30-d4b7-4f3f-b0af-f509c8c2888e \
  --version-id baf30c71-889f-43f1-a72f-315940e8bf79 --output /out/fresh-01

python -B /judge/compare_foreground_guide.py \
  --gold /judge/gold/baia-inventory-20261128.json --fields /judge/gold/baia.jsonl \
  --pdf /readings/evidence-fresh/sha256/e9/e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c \
  --origin https://owner:8443 --ca /run/qa/owner-ca --token /run/qa/producer \
  --run /readings/fresh-01 --output /scored/cold.json
```

### First published climb

In a second isolated run Rockexplorer accepted *Espártaco*, C′1, 6b+, while
the importer held C3's crossed line. Its first photograph was a crop of the
rendered sheet. A comparison with the embedded source JPEG caught the error.
Rockingest corrected the attachment and submitted a new revision. The receiver
kept the climb incomplete until RockDev replayed the line in Drawpile and
published the drawing. An independent client then read the complete climb and
both photograph files. It matched the parent, grade and original JPEG, found
zero remaining yellow pixels at 1,293 marked pixels and measured a maximum
line error of 2.98 page pixels against a tolerance of 10. The first complete
snapshot contained one of 140 numbered climbs. The 48-hour qualification had
not started. [Owner and photograph measurements](evidence/baia-first-published-2026-11-28.json).

### Crossed lines, partial delivery and lost acknowledgements

On 29 November, Rockexplorer published *Alicate de Crimpar*, C3, 6c+.
The corrected centreline deviated by 1.97 page pixels from the frozen hand
trace. On the published PNG the greatest distance to the rendered ink was
4.57 pixels. As the other lines arrived, Rockexplorer changed its per-photo
display number from 1 to 3. Both numbered drawings linked to the same owner
climb and printed C3. Replaying the old wrong line held C3 while C1, C2 and
C4 passed on the same photograph.

A separate test interrupted the foreground process after the receiver accepted
a new climb and before the sender committed its receipt. The sender's outbox
still showed pending. A restart fetched the exact receipt, issued zero POSTs
and left one owner record. The independent map check found all 34 printed
rock letters across the two sheets. [Recovery and publication measurements](evidence/baia-foreground-recovery-2026-11-29.json).

At a 47-entry checkpoint, Rockexplorer reported 37 complete climbs. Ten other
entries had independently verified missing names and published photographs.
The October field reference matched 46. It had appended the page 13 heading
to the description of *Traseiro* on page 12. The user approved a new reference
version for future runs. It matched all 47 entries on the identical snapshot.
At that point 93 numbered climbs were still missing, the named inline variant
had not arrived, and the formal three-source run had not started.
[Scores under both reference versions](evidence/baia-reference-correction-2026-11-29.json).

### Shared starts and finishes

The first trace of O5 ended at a junction 85.9 page pixels from the end of O7.
The guide said they shared their exit. A second reading made O6 and O7
identical even though their routes split above their common start. The
foreground importer held that photograph. The revised reader followed both
branches through the junctions and retained the documented shared sections.

Rockexplorer subsequently published *Hipertensão* and *Monofobia* as routes
1 and 2 on their photograph. They linked to H′8 and H′9 in the guide.
Both coloured paths followed the shared finish on the published PNG within
6.06 page pixels. At the measured checkpoint, 98 of 140 numbered entries
matched the owner checks, 39 were missing and 3 had discrepancies. The
independent source check matched 133 of 142 photographed line appearances.
The full-source and three-source objectives remained open.
[Published pair and checkpoint scores](evidence/baia-full-route-checkpoint-2026-11-29.json).

### Corrections to published drawings

Rockexplorer published exactly one *Eclipse Solar*, O4. Its description
retained “Drop-off or exit to the top right.” The published PNG reached
within 0.50 page pixels of the top-right endpoint. The greatest distance from
the hand trace to the rendered ink was 4.47 pixels against a limit of ten.
[Eclipse Solar photo evidence](evidence/baia-eclipse-solar-2026-11-29.json).

The guide showed P14 sharing its start with P13 and its finish with P10.
Rockexplorer stored the corrected P14 path within 2.26 page pixels of the
reference. RockDev had acknowledged the correction as already drawn and
kept the older native recording. Its published lower anchor missed the
source by 28.13 pixels. Ink from the neighbouring route covered the shared
section on the composite and hid the error from a colour-only check.
[Original publication and discrepancy](evidence/baia-p14-stale-publication-2026-11-29.json).

The isolated RockDev importer subsequently carried the corrected geometry
through its native photo-replacement workflow. The previous revision stayed
in the drawing history. The same P14 climb ID retained the guide's genuine
name omission. In the new published PNG the lower anchor was within 1.50
page pixels of the expected position and the whole route was within 4.47
pixels of the hand trace. Rockexplorer's per-photo numbering placed labels
at the lowest ink. On descending traverses such as E2 and K6, the low point
was partway along the route. [Corrected P14 publication](evidence/baia-p14-corrected-publication-2026-11-29.json).

At 02:07 UTC on 29 November the isolated receiver held 133 of 140 numbered
climbs and the named stand-start variant *Americanóide*, 7B+, linked to
*Portuguesóide*. The guide provided no separate line for the variant.
Rockexplorer retained the source omission and its assessment. The
independent comparison matched 130 numbered records. Seven were missing
and three differed from the frozen reference. The source reader matched
137 of 142 line appearances. Production automation remained retired and the
three-source qualification had not started.
[Owner comparison, source discrepancies and variant receipt](evidence/baia-published-routes-checkpoint-2026-11-29.json).

The user later approved five new measurements from the embedded original
photos. The old reference stopped B3, J1 and J4 at or near their numbers.
The guide described a common starting hold for each pair and showed the
continuous lower stem. The A′2 reference extended beyond the final yellow
dash. The M2 marker denoted the end of the line while the comparison
measured its numeral. Under the corrected reference the same source reading
matched all 142 line appearances. The previous reference matched 137.
The same Rockexplorer snapshot moved from 130 to 133 matching numbered
entries. Both scores recorded seven missing entries. No import occurred
between those two measurements. [Reference hashes, snapshot hash and both scores](evidence/baia-five-photo-corrections-2026-11-29.json).

### Native brush endpoints and map positions

The next published-photo comparison inspected the original, the cleaned
background and RockDev's delivered PNG for each of 142 appearances. It passed
139 of the 140 numbered climbs. The independent checker also read the
attributed brush recording and positive native-layer pixel count for every
appearance. This let it identify a climb's own ink on photos where siblings
shared a colour.

The two checks both found Q4. Its stored vector was within 3.01 page pixels
of the hand trace. Its last dash ended in a gap, putting the printed end
10.02 pixels from visible ink. RockDev corrected the native brush and compared
the recordings on all 64 prepared photos. Thirty-nine needed a different
recording. The republished Q4 kept its climb ID and per-photo number. Its
maximum error was 4.93 pixels against the original ten-pixel tolerance.

The two original guide maps also provided a check on published rock
locations. The page and figure copies matched their source images. In a
comparison using the printed scale bar, north arrow and named coordinates,
boulders A, B and F on page 2 lay outside their reported uncertainty.
The earlier importer had inferred scale from the distance between printed
captions. [Measured Q4 revisions and three map findings](evidence/baia-native-endpoint-correction-2026-11-29.json).

The revised map reader measured the scale bar and north arrow, then placed
each labelled boulder relative to the named printed coordinates. Rockexplorer
accepted 141 revisions during the 15-minute 59-second run. The receiver
already held those 141 entries at its start. The largest difference from
the map was 7.54 metres on page 2 and 2.48 metres on page 13. All 34
boulders fell within their reported uncertainty and retained the printed
layout. Both sectors and the area had the matching map page and figure.

The independent comparison matched all 140 numbered records with zero missing,
duplicate, incorrect or unexpected entries. It verified 118 complete entries,
22 source name omissions and one additional named variant without a separate
line. All 142 native line appearances matched both the rendered ink and the
recording attributable to that climb. The access, parking, approach, safety
and restriction checks passed. No model-provider calls were made. Production
automation remained retired at this checkpoint. [Comparison by climb, drawing and boulder](evidence/baia-full-receiver-comparison-2026-11-29.json).

### Empty-start Baía trials

The first trial started with empty source and receiver stores. Its test setup
omitted the automatic-mode settings row. The importer stopped after 19 seconds
and delivered zero climbs.

The second trial started with automatic mode enabled and all 13 checked
counts at zero across the five services. Rockexplorer acknowledged 137 of
141 climbs in 15 minutes 33 seconds. Two acknowledgements from related climbs
had opened new evidence checks. Rockingest left the name check for P14 and
the line check for Americanóide unfinished. The envelopes for Tintin and
Logical Progression referred to earlier revisions of their shared region.
The receiver rejected both.

The isolated Drawpile server had also started without its service account.
At the repair, Rockexplorer had acknowledged 116 climbs and RockDev had
published zero native drawing revisions. Engineering restored the account
through Drawpile's service API. The existing retry queue subsequently
provisioned drawings. Both trials failed unattended acceptance.
[Starting counts, missing climbs, intervention and receipt hashes](evidence/baia-empty-start-failures-2026-11-29.json).

On replay, Rockingest executed the new evidence checks after the related
climbs arrived and rebuilt the refused envelopes against the current region.
Rockexplorer acknowledged all four missing climbs and 111 revisions to
previously received climbs. The isolated drawing service finished the
pending publications. After 31 minutes 58 seconds the independent comparison
matched all 140 numbered climbs, the named variant, 142 native line
appearances and 34 boulder locations. This recovery began with 137 entries
and included the earlier service repair. [Recovered climbs and publication evidence](evidence/baia-assisted-receiver-recovery-2026-11-29.json).

The next run began at 04:23 UTC on 29 November. Rockexplorer returned zero
source records and imports. Thirteen counts across five services were zero,
the archives contained no files, and the drawing service already had its
account and policy. One foreground command ran for 45 minutes 22 seconds.
Rockexplorer accepted 141 deliveries from 143 submissions. It rejected two
stale revisions, and the importer rebuilt both against current owner state.
Sixteen native drawing commands also failed on their first attempt and
succeeded on retry under their original keys. The operator made read-only
checks after intake. All 16 peer containers, engine settings, source code
and drawing service controls matched their starting observations. The run
made zero model-provider calls. [Run receipt and recovered conflicts](evidence/baia-empty-receiver-run-2026-11-29.json).

At 05:09 UTC an independent comparison found the 140 numbered climbs and
the named variant at the receiver, with zero missing, duplicate, incorrect
or unexpected entries. Of the numbered climbs, 118 were complete and the
original omitted the names of 22. The guide described the variant without
drawing a separate line. The comparison matched all 142 line appearances to
the published images and to the brush strokes attributed to each climb. It
also checked all 34 boulders on the two maps and the guide's access and
safety information. Production scheduling remained retired and the formal
three-source qualification had not started. [Full comparison](evidence/baia-empty-receiver-comparison-2026-11-29.json).
