# Rockingest

Rockingest is part of **RockSuite**, the collective name for Rockingest,
Rockexplorer, RockDev and RockDB. RockSuite has no separate repository.
The [RockSuite climbing model and delivery contract](docs/rocksuite-climb-delivery.md)
defines the agreed change to producer-owned climb assembly and one-climb imports,
including the distinction between genuine omissions and unfinished processing.
**Raw Facts** stay inside Rockingest. The delivery contract requires Rockingest to
assemble and validate each **RockSuite Climb** in the **RockSuite Language**
before sending it to Rockexplorer.

## Major design failure in unattended ingestion

**Rockingest retired its scheduler and recovery system on 28 November 2026.**
The engine repeatedly requeued blocked work on Cabo da Roca without getting it
through to delivery. Between 16:43 and 20:17 UTC, seven engine releases addressed
individual stalls. Across all sources, Rockingest updated one previously imported
climb and delivered zero new climbs. The formal 48-hour run never started.
See the [major design failure escalation](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md).

The retirement removed the workflow dispatcher, retry and recovery loops, and
inference workers from the production service. Automatic imports stopped.
The read-only workspace retained the original captures, review history, and
delivery receipts.

On 4 December, the replacement imported Baía from a fresh PDF upload,
recovered from two deliberate process crashes and passed all 141 climbs
without intervention. A separate Espinhaço URL trial on the retained private
receiver reached 87 of 102 guidebook climbs. At the end, 21 had a current
comparison for every numbered appearance. The three-source qualification
window had yet to start. Production automatic imports stayed retired.
[Baía recovery test](docs/evidence/baia-cold-unattended-pdf-recovery-2026-12-04.json)
and [Espinhaço receiver and replay](docs/evidence/cabo-espinhaco-87-receipts-and-current-native-comparisons-2026-12-04.json).

On 2 December, isolated imports of the frozen Cabo website raised Espinhaço
from **44 to 51 of 102 guidebook climbs**, plus 14 separately counted pitch
records. Bloco Superior 2–3 and Baieta 1–5 passed on a receiver with earlier
preparations and again on an empty receiver. The independent scorer checked
each printed grade, physical parent, stored route, rendered PNG and native
stroke. All 87 earlier stored traces survived. Five used a refreshed
background and passed a fresh publication check on each receiver.

The source ledger recorded 172 expected photo appearances for the 102
entries. Main Espinhaço still lacked 19 climbs and Moedinhas lacked 22.
The successful empty run followed a failed attempt that delivered zero
records when two isolated services exited. Production imports remained
retired and the formal three-guide trial did not start.
[Receiver scores, failed attempts and remaining climbs](docs/evidence/cabo-espinhaco-entry-delivery-2026-12-02.json).

The next isolated Espinhaço intake used the same sealed website and measured
both panoramas against the original photographs. Corredor 8 and Guantanamo
passed both published drawings and their source grades. Corredor 8 retained
its tentative estimate and Guantanamo retained `7c+`. Rockingest traced
the first four pitches of Cavalgar o tigre on one panorama and held the
route because it could not verify the fifth pitch. Nómadas do vento reached
Rockexplorer with one of its two expected drawings.

Six Moedinhas warm-up problems then passed their stored geometry, rendered
drawings and native recordings. Their names, grades and exact boulder
location were unknown in the guide. The isolated receiver reached **60 of
102 guidebook climbs**, plus 14 pitch records. All 94 earlier stored traces
kept their geometry, and all 27 drawings on the refreshed panorama passed
again. The first attempt required an isolated RockDev render repair. Production
imports remained retired and the formal three-guide trial did not start.
[Espinhaço and Moedinhas receiver evidence](docs/evidence/cabo-espinhaco-main-face-2026-12-02.json).

The next isolated import raised Espinhaço from **60 to 65 of 102 guidebook
climbs received** and from **15 to 17 checked on every expected view**.
The unnamed Moedinhas #9 kept its printed grade of `7C` and passed on both
visible photos. Boulder da Baieta (#6) also passed. Its record preserved the
disagreement between the catalogue’s `6b` and the photograph’s `V`.
Shanideom reached Rockexplorer and passed on the left photo. The other two
photos still had unresolved forks. Canto do cisne and Coxos do oeste
received their first receipts and passed the published PNG and native stroke
checks. Their receiver records still lacked their source grades.

All 105 earlier stored traces kept their geometry. An identical HTTP replay
added zero delivery revisions. The 14 pitch records remained separate.
Of the 37 guidebook climbs still without receipts, 30 had an explicit line
hold and seven awaited identification of the physical rock. Production
automatic imports remained retired.
[Five receiver receipts, publication checks and evidence for each remaining climb](docs/evidence/cabo-espinhaco-receipt-recovery-2026-12-02.json).

The next isolated intake raised Espinhaço from **65 to 69 of 102 guidebook
climbs received** and from **17 to 20 checked on every expected view**.
At Vale de Ordes, 3000 lagos, Turbo escalador and Tecto mania each passed
against the original photograph, the published PNG and the native stroke.
The description sheet and photograph placed all three on one unnamed slab.
Turbo escalador kept its grade dispute. The sheet printed `6a` and the
catalogue and photograph gave `V+`, so its published grade stayed unset.

Mundo de sombras earned the fourth new receipt. Its close-up passed, and
the receiver gained the missing grades for Canto do cisne (`6c`) and Coxos
do oeste (`6b`). A second panorama showed uncaptioned routes on the Perdido
face. All 13 entries still needed a match or evidence of absence on that
photo. Moedinhas #12 and #13 stayed open because the guide showed them on
the same face but left its identity among the existing boulders unresolved.

All 65 earlier deliveries, 17 full passes and 111 stored traces survived.
Repeating identical intake preserved all 429 receiver revisions and every
view result. The 14 pitch records remained separate. Production automatic
imports stayed retired.
[Climb receipts, source comparisons and retained publication evidence](docs/evidence/cabo-espinhaco-rocks-and-sheets-2026-12-02.json).

On 3 December the isolated receiver reached **72 of 102 Espinhaço guidebook
climbs delivered** and **24 checked on every expected view**. At Bloco Superior,
Palacete (#4) and Palácio da lua (#5) each kept their own numbered start and
the entire green finish they shared. The red line for Aresta sem nome (#1)
met the green station used by Fendinha and Diedro. Its record kept the grade
unset and cited both the table’s `6a+` and the photo’s `6a`. The named cliff
kept its documented location omission.

All six Bloco routes passed on the same published PNG and on their individual
native brush recordings. É balente! (#6) already had a receipt and earned
its first full pass. The run preserved all 115 earlier drawing geometries.
Repeating the URL registration and both uploads preserved all 435 delivery
revisions and every view result. The run made zero model-provider calls.

Thirty guidebook climbs still lacked receipts, 16 in the main Espinhaço
subsector and 14 in Moedinhas. For Moedinhas #2.1 and #3.2, the reader measured
a four-way crossing in one photo. In the next, the three-way junction belonged
to a network containing 15 numbered markers. Neither view established a
unique finish. The third photo’s printed-number inventory placed both routes
outside that view. Production automatic imports stayed retired.
[Bloco route receipts, published drawing measurements and Moedinhas source checks](docs/evidence/cabo-espinhaco-station-contact-2026-12-03.json).

The next isolated intake reached **74 of 102 guidebook climbs delivered** and
**25 checked on every expected view**. The historical photograph in gallery
slot 43 contained a ten-route key. The reader matched seven names to the
catalogue and retained the printed historical grades with their own source
citations. Mancha branca (#8) earned its first receipt and passed on all four
photos. Its first comparison left the full count at 24. A second reference
followed the green ink on the three modern photos and included the wide
photo’s filled rappel station. Both comparisons used the same nine-pixel
tolerance per 1,000 pixels of width. Transatlântica (#4) earned its first
receipt and passed on its featured photo. Its two panoramas and the historical view remained open. Cuba livre
(#15) still lacked a receipt. The scan showed two possible continuations at
a crossing, and the panoramas did not establish the full route.

During that run, three RockDev drawing jobs finished one revision behind
the requested presentation. Once those jobs finished, the render queue had
no work scheduled for the missing revision. The repaired renderer queued
the three drawings and Rockexplorer published the new presentation. All
24 earlier full passes, 118 drawing geometries and 14 pitch records survived.
Repeating the URL registration and both uploads left the owner’s 500 delivery
revisions intact. The run made zero provider calls. Production automatic
imports remained retired.
[Historical key, source crops and receiver results](docs/evidence/cabo-espinhaco-embedded-legend-2026-12-03.json).

The next Espinhaço intake reached **76 of 102 guidebook climbs delivered**
and **27 verified on every expected photo**. Telefuncken (#28, 7b) and
Espuma branca (#29, 6a) each earned a receipt and passed on photos 6 and 7.
Their green lines left the same lower station along different paths. The
reader followed each printed number to its own upper station. On the first
intake, JPEG compression obscured enough ink on photo 6 that the cleaner
held both drawings. The repaired cleaner reproduced the receiver JPEG byte
for byte from the original and verified the thin strokes in the original
pixels. Across the four published drawings, the largest ink error was 5.05
pixels per 1,000 pixels of width, within the limit of 9.

The repeat registration and both uploads preserved all 539 delivery revisions.
The qualification made zero model calls. All 25 earlier full passes, 123
stored drawing geometries and 14 pitch records survived. Production automatic
imports remained retired. Cuba livre (variante, #15.a) still lacked a receipt.
Both photos connected its marked foot to the intermediate belay. The close
photo also connected that belay to Telefuncken. On the wide photo, the reader
still found two possible upper stations.
[Station measurements, receiver comparisons and replay](docs/evidence/cabo-espinhaco-station-branches-2026-12-03.json).

The frozen Espinhaço importer then tried Ravina do Abrigo through ordinary
URL intake on an empty isolated receiver. It identified all 16 catalogue
climbs and delivered zero. The job stopped after 31 seconds because all 16
climbs lacked a resolved physical rock and location. Fifteen also lacked a
verified line. The one accepted source trace was Linha de tiro (#1) on the
modern panorama. The importer recorded that panorama's 16 expected
appearances and missed all 19 on the two historical sketches. The run made
zero model calls.

The initial fixture had a write-permission error in the archive extraction
directory. A fresh engine database and corrected fixture produced the
measured result with the same reader and immutable source. The archived
inputs contained all three gallery images. This transfer measured processing
from the sealed archive. Production automatic imports remained retired.
[Frozen inventory and first-pass scorecard](docs/evidence/cabo-ravina-first-pass-2026-12-03.json).

The normal Baía upload also reached Rockexplorer. All 140 numbered climbs
and one named variant passed, along with 142 published illustrations and
34 boulder locations. The isolated run needed owner and gateway repairs and
recovery of two stale drawing requests. It also exposed 20 repeated Cabo
sector readings and 142 redundant per-stroke render requests on 64 photos.
[Baía comparison and host-load measurements](docs/evidence/baia-normal-intake-2026-12-02.json).

On 29 November, a single foreground command imported the whole Baía guide
into an empty, isolated Rockexplorer in 45 minutes 22 seconds. It delivered
140 numbered climbs and one named variant without operator intervention
after intake. The independent comparison matched 142 published line
appearances and all 34 boulder locations. Production automatic imports
remained off. Cabo da Roca and the held-out guide still lacked qualifying
deliveries, and the three-source run had not started.
[Empty-start run receipt](docs/evidence/baia-empty-receiver-run-2026-11-29.json)
and [comparison by climb and photograph](docs/evidence/baia-empty-receiver-comparison-2026-11-29.json).

The subsequent Cabo da Roca trial failed at Espinhaço. Rockexplorer received
five of 102 source climbs. All five routes on the Força na Verga photograph
passed the independent drawing check. Their largest brush-centre deviation
was 6.66 pixels against a 9-pixel tolerance. Three routes retained the guide’s
explicitly missing names. The other 97 climbs had no receiver record.
The trial used engineering interventions, and production imports remained off.
[Espinhaço receiver results](docs/evidence/cabo-espinhaco-foreground-2026-11-29.json).

A deterministic photo reader delivered a sixth Espinhaço climb on a fresh
receiver. For *Moedinhas* #1, the center drawing passed on the rendered PNG and
the native Drawpile recording. The left drawing was missing. The five prior
climbs passed again, and the eight-climb milestone failed. The foreground
import made zero model calls. [Moedinhas trial evidence](docs/evidence/cabo-moedinhas-parser-2026-11-29.json).

The next trial verified *Logicamente ilógica* (#22, 7a+) on both Espinhaço
panoramas. An empty Rockexplorer received 18 of 102 climbs, including 12 of
the 30 previously held solely for a drawing. Six climbs passed independent
checks on every expected view. The import used fixed OCR and image processing
and made zero model-provider calls. The full sector and the three-source
unattended release gate still required qualification.
[Panorama trial and published drawings](docs/evidence/cabo-espinhaco-panorama-2026-11-29.json).

The multipitch trial delivered 20 of 102 Espinhaço climbs and 11 separate
pitch records to an empty Rockexplorer. Imaginária retained all three grades
in order, including the aid and free alternatives. Two of its three photos
reached the receiver, and one passed every check. Lunática received no
receipt. The six earlier verified climbs and all 142 Baía photo appearances
passed again. The deterministic import made zero model calls. The two-route
milestone failed and production scheduling stayed retired.
[Multipitch trial and original-photo comparisons](docs/evidence/cabo-espinhaco-multipitch-2026-11-29.json).

On 30 November the Espinhaço multipitch recheck passed. A fresh Rockexplorer
received 22 of 102 climbs. Imaginária and Lunática each passed on photos
6, 7 and 8, including all three ordered pitch drawings, the published PNGs
and the native recordings. That brought the independently verified count
from six climbs to eight. The separate Miradouro test failed. Only photo 7
arrived, its line exceeded tolerance, and its pitch sequence was incomplete.
The deterministic run made zero model calls. Production scheduling stayed retired.
[Receiver results and retained evidence](docs/evidence/cabo-espinhaco-multipitch-2026-11-30.json).

The next Espinhaço trial raised the number of received climbs from 22 to
29 of 102. The number verified on every source photo stayed at eight.
Five of the eleven selected climbs reached Rockexplorer, all on Sector
Perdido. Each delivered line missed its frozen reference. Sérgio Bruno 1's
three source traces met tolerance, but six red symbols held up the shared
photo. Bloco Superior had an approach trail without a confirmed wall point.
The two-face milestone failed. All 142 Baía photo checks passed again, and
the import made zero model calls.
[Eleven-climb receiver score](docs/evidence/cabo-espinhaco-caption-faces-2026-11-30.json).

The isolated Baía foreground trial on 28 November delivered zero of 140
numbered climbs to Rockexplorer. Platform issued the automatic approvals, but
Rockingest could not verify all the printed topo lines or deliver the photographs.
The trial stopped on *Alicate de Crimpar*. Its line still deviated by 110 pixels
after native repair against a 10-pixel tolerance.
[Measured Baía trial](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md#baía-foreground-trial).

A later isolated run delivered *Espártaco*, C′1, 6b+. Rockexplorer marked
the climb complete after RockDev published its drawing. An independent read
matched the original photograph and measured 2.98 pixels of line error against
the 10-pixel tolerance. At that checkpoint 139 numbered climbs were still
missing. [First published climb](docs/evidence/baia-first-published-2026-11-28.json).

On 29 November the foreground importer delivered the corrected C3 line and
recovered a real owner acknowledgement after a process crash. An independent
comparison matched 47 of the 140 numbered entries at one checkpoint. Of those
47, ten had no name in the original guide. Production automation remained
retired and the three-source qualification had not started.
[Crossed lines and delivery recovery](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md#crossed-lines-partial-delivery-and-lost-acknowledgements).

The full-route comparison later matched 98 of 140 numbered Baía entries in
Rockexplorer. On the published photograph, *Monofobia* and *Hipertensão* both
followed the guide's shared finish. [Shared-route measurements](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md#shared-starts-and-finishes).

Rockexplorer later received 133 of the 140 numbered climbs and the named
variant *Americanóide*. At 02:07 UTC, 130 numbered entries matched the owner
checks. Seven were missing and three disagreed with the reference. *Eclipse
Solar* retained its optional drop-off in the description and had one published
line to the top right. A correction to P14 initially left stale ink on the
published photograph. A native redrawing brought its lower anchor within
1.50 page pixels of the guide. [Publication and recovery measurements](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md#corrections-to-published-drawings).

Five user-approved photo-reference corrections raised the independent source
score from 137 to 142 of 142 line appearances. The same Rockexplorer snapshot
matched 133 of 140 numbered climbs under the corrected reference. Seven
were still missing. [Both scores on the same inputs](docs/evidence/baia-five-photo-corrections-2026-11-29.json).

Rockexplorer subsequently received all 140 numbered climbs and the named
variant. In the first settled photo comparison, 139 numbered climbs passed.
On Q4, the last native dash ended 10.02 page pixels from the printed route.
A new drawing on the same climb reduced that distance to 4.93 pixels.
The first check of the two original maps also found three boulders outside
their reported positional uncertainty. [Photo and map measurements](docs/evidence/baia-native-endpoint-correction-2026-11-29.json).

After the importer read the scale and north arrow on each original map,
Rockexplorer accepted all 141 corrected deliveries. An independent client
matched all 140 numbered climbs, the named variant, 142 published line
appearances and all 34 approximate boulder locations. This isolated run
started with 141 imports already present. [Full receiver comparison](docs/evidence/baia-full-receiver-comparison-2026-11-29.json).

The next two trials used empty stores. The first stopped in 19 seconds
because automatic mode was missing from the test setup. The second delivered
137 of 141 entries in 15 minutes 33 seconds. Two source checks remained
pending and two submissions used stale region revisions. Drawpile needed its
service account restored during the trial. [Empty-start results](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md#empty-start-baía-trials).

## Product promise

The agreed qualification required all three frozen sources to reach complete,
independently checked Rockexplorer imports within 48 hours, without engineering
intervention. The retired system never demonstrated that result. The same
criterion applies to a replacement. [Unattended ingestion qualification](docs/UNATTENDED_QUALIFICATION.md).

Rockexplorer owns authoritative climbing state. Rockingest never creates a second
authoritative catalogue or writes another application's SQL. Versioned approved-source intake is distinct from
the preserved strict V1 proposal boundary. Platform alone owns users, sessions,
roles, grants and exact approved-delivery authorizations.

## Historical source and fact workflow

Before retirement, the workspace grouped sources as Ready for review, Processing
or Approved. Uploads and URLs entered capture, extraction and verification. URLs
defaulted to a 30-day monitoring interval. The engine assigned categories from
captured content, accepted human corrections and queued follow-up verification.
It carried verified approvals across unchanged versions and recorded decisions
against the source evidence. Facility sources had separate weekly checks.
The [pre-retirement workflow description](https://github.com/Batestinha/rockingest/blob/99cee7f86e18bdc2cb945105b3db204db9afb6a0/README.md)
recorded the detailed behavior and exceptions.

The workspace and archive retained source editions, originals, page images,
review decisions, and delivery receipts. A historical Processing label recorded
where work stopped. Resuming automation or submitting a new source returns
`410 ingestion_scheduler_retired` from the engine.

## Trust flow

1. File upload or bounded web capture stores immutable source evidence.
2. Deterministic parsers create cited candidates, never truth.
3. Provider-neutral controllers add and verify candidate evidence.
4. A human decides exact facts using an authenticated Platform browser session.
5. Rockingest seals canonical JSON, source bindings, evidence hashes and the
   actual approver; Platform authorizes that exact delivery.
6. A machine transports only the immutable approved payload. RockDB verifies
   current Platform authority, Rockingest's native approval proof and its own
   source-copy receipts, then appends an intake receipt.
7. RockDB curators own matching, linking and canonical publication. Historical
   strict V1 proposals retain their existing contract and provenance.

Services cannot supply human approval, and browser request bodies cannot supply
identity. Access, closure, approach, parking,
hazard, and other safety-sensitive facts always remain explicit review items.

## Browser boundary V3

The public gateway exposes only static application assets, Platform auth plus
the four strict `review`, `operate`, `submit`, and `configure` projections, and
the `/api/workspace/v1` façade. Raw internal, historical review, Catalog, and
model-administration routes return 404 at the gateway.

Every workspace request freshly verifies the exact Platform session and
permission projection. The UUIDs must match. Mutations require canonical Host
and Origin, the exact session cookie, a matching CSRF cookie/header, and no
browser `Authorization` header. Mutation bodies cannot supply identity fields;
audit attribution comes only from Platform.

## Historical provider runtime

The retired workers selected provider accounts from the configured task routing
and recorded the model, settings, account and receipt for each attempt. Access
checks and retry decisions had separate records. Settings retained the
configuration and recorded usage. [Task routing and evidence rules](docs/TASK_ROUTING.md).

## Production and rollout

[`ops/production/compose.yaml`](ops/production/compose.yaml) is the state-host
production Compose input. The direct release command stages a clean `main`
commit and builds only the image roles named for that change. It retains
completed images, source bundles, and migration checkpoints, so a failed
activation can resume without repeating completed builds. See
[Direct releases](docs/DIRECT_RELEASES.md) for the exact commands.

The database and evidence remain in persistent storage. A schema or database
access change uses `--migrate`, which saves a verified database dump before
running append-only migrations. A failed activation restores the prior Compose
environment and images; applied migrations are never reversed.

The former release authority, signed seven-image inventory, registry
publication, and restricted GitHub deploy path are retired. The host profile selects where backup restoration runs. The local
Restic repository and off-host backups protect persistent data.

See [the operations runbook](docs/OPERATIONS.md),
[architecture](docs/architecture.md), and
[ownership inventory](docs/ownership-inventory.md) for runtime details.

## Repository layout

- `apps/api` — capture, review, workspace façade, proposal, operations, and
  monitoring API, exact approved-fact delivery and private provider broker client.
- `apps/web` — Ant Design/Lucide Sources, fact review and Settings UI.
- `packages/core` — candidate and extraction schemas.
- `workers/ingestion` — parsing, review, campaigns, and queue controllers.
- `workers/web_capture` — bounded SSR capture and immutable snapshots.
- `workers/auto_patch` — isolated parser-improvement image.
- `db/migrations` — append-only Rockingest workflow schema.
- `ops/production` — production Compose, launchers, and units.
- `ops/direct-release` — resumable targeted build and deployment.
- `ops/integration` — Platform-owned route, egress, and alert declarations.

## Development and checks

Copy [`.env.example`](.env.example), provide five pairwise-distinct URL-safe
database passwords, point the development controllers at a disposable ChatGPT
auth directory, and use only the development Compose file:

```bash
cp .env.example .env
npm install
docker compose -f compose.development.yaml up --build
```

Useful host-safe checks are:

```bash
npm --workspace @topomare/rockingest-api run typecheck
npm --workspace @topomare/rockingest-web run typecheck
node --test scripts/tests/*.test.mjs
python3 -m py_compile workers/ingestion/src/climbing_ingest_worker/*.py
```

Database, Docker, restore, browser-runtime, and image-boundary tests require
appropriate isolated infrastructure. Direct release snapshots and completed
images are retained for reuse; production evidence is never cleanup material.

Before another soak, run the complete [stack qualification suite](docs/STACK_QUALIFICATION.md).
Only its successful `--phase all` receipt qualifies a source snapshot. A clean
queue, passing unit tests or an individual browser check is insufficient.

## Shared display preferences

Theme and interface language are shared with the Hub and its other child apps
in the same browser. Each app can change either setting. The default is dark
mode and Portuguese, independent of the operating system or browser language.
The presentation-only `topomare-ui-preferences-v1` cookie is scoped to the Hub
hostname; children are deployed directly under that hostname. It contains no
identity or authorization data. Visible tabs refresh within 1.5 seconds and
background tabs refresh on focus. React pages keep their forms and drafts.
Interface translations preserve user-entered names, messages, and evidence.
Unknown extension metadata falls back to English.
