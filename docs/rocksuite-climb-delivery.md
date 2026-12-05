# RockSuite climbing model and delivery contract

Accepted direction, 2026-11-14. **RockSuite** is the collective name for
Rockingest, Rockexplorer, RockDev and RockDB. It has no separate repository.
The shared climbing model is the **RockSuite Language** for describing climbing.

Rockingest owns the conversion of **Raw Facts** into that language and enforces
the complete delivery contract before anything enters its delivery queue. It
must never deliver Raw Facts. One climb is the unit of import. An unnamed climb with source-supported whereabouts may
be imported with genuinely missing information; this does not permit unfinished
ingestion to be declared complete.

The versioned implementation is described below. Deployment is a separate
cutover: source changes and test results alone do not establish that a running
application has been upgraded.

## Official terminology

| Term | Meaning |
| --- | --- |
| Raw Facts | Source observations and assertions retained inside Rockingest: extracted text, names, grades, coordinates, relationships, photo associations and line observations. They may be structured, verified or human-approved and still be Raw Facts. |
| RockSuite Language | The shared vocabulary, entity definitions, attributes, relationships, uncertainty and validity rules used by all four applications. |
| RockSuite Records | Information assembled into the RockSuite Language, with explicit identities, resolved relationships, available attributes and justified omissions. |
| RockSuite Climb | One identified climb, named or unnamed, with source-supported whereabouts, expressed as RockSuite Records, with the supporting context required for its delivery. This is the import unit. |
| Import Proposal | One RockSuite Climb as Rockingest would import it, assembled from approved Raw Facts and the readings still awaiting a person. It is what a person reviews. It is never delivered as such. |

The conversion is `Raw Facts -> Rockingest assembly and validation -> RockSuite
Climb -> delivery`. A bag of Raw Facts renamed as a climb is not a RockSuite
Climb. Fact approval alone does not perform this conversion. Use these terms in
contracts, code, documentation, logs and user-facing processing states so source
review, assembly, delivery and import counts cannot be confused.

A RockSuite Climb can be complete or genuinely incomplete. In either case its
assembly and required processing must be finished before delivery. Completeness
of available information and completion of ingestion work are separate concepts.

## Responsibilities

| Application | Responsibility |
| --- | --- |
| Rockingest | Capture and interpret sources, assemble RockSuite Climbs, resolve source relationships, attach source media and drawn lines, establish genuine omissions, enforce the shared rules before enqueueing, and deliver only valid RockSuite Climbs. |
| Rockexplorer | Authenticate and check delivered RockSuite Records, maintain permanent identities and authoritative records, preserve provenance and human corrections, and expose the same accepted records to both applications. It does not complete or repair source assembly. |
| RockDev | Edit and enrich those records and provide field, photo and drawing workflows. |
| RockDB | Present and explore those records. |

For imported material, choosing kinds, interpreting headings, arranging parents,
normalising source descriptions and deciding what facts describe one climb are
Rockingest responsibilities. Rockingest must settle and validate the delivered
arrangement itself. A receiver's refusal is not a normal assembly or correction
step. Rockexplorer retains boundary checks and reports identity, revision or
integrity conflicts; that does not transfer producer responsibility to it.
It must not reinterpret Raw Facts, guess parents, merge source headings or create
replacement source structure at intake.
Rockingest may use Rockexplorer's identity and lookup APIs to reuse existing
records. This changes interpretation ownership; it does not introduce another
authoritative climbing database or direct writes into another application's data.

## Producer enforcement

Rockingest must enforce these invariants before sealing or queueing a delivery:

- Exactly one identified RockSuite Climb with at least source-supported whereabouts is the import unit.
- Every included sector supports a climb; every included area has a sector;
  every included region has an area with that sector and climb beneath it.
- Only the required, connected context for the climb is emitted. Parent-only
  deliveries, disconnected ancestors and empty source containers are forbidden.
- An independently ready climb can finish while unrelated source work continues.
  Native field comparisons retain copied identities, photographs and geometry
  as read-only context. They cannot discover climbs or create a new obligation
  to verify that copied source context. The defining originals still own those
  checks; comparisons of required fields still gate those fields, and optional
  comparisons remain enrichment work. Existing mistaken discovery origins are
  retained as history, with affected climbs re-evaluated once on policy upgrade.
  Discovery and completion are separate durable workflows. A change wakes the
  climbs that depend on it; it does not request another source-wide assembly.
  Each delivered climb is checked
  against its own current evidence and required processing before enqueueing and
  before delivery.
- References are resolved, available photos and lines are correctly associated,
  and estimates and genuine omissions have an evidence-backed basis.
- Unfinished or failed capture, extraction, reconciliation, review or media work
  cannot become an omission or a delivery-ready climb.
- The delivery queue and serializer accept the versioned RockSuite Climb
  contract exclusively. No Raw Fact payload, compatibility path or error fallback
  may bypass assembly and validation.

Under preparation rules 3 (superseded by rules 5, below), every new import includes its positioned physical
rock and the complete sector, area and region ancestry. Historical omissions
remain readable, but unknown parents or rock positions keep a new delivery
pending recovery. Source hints that cannot yet form valid context remain Raw
Facts within Rockingest. Containers require no independent coordinates.
Rockingest also owns the coherent withdrawal or replacement of source context
when it revises its delivered climbs; it must not create unsupported containers
and expect Rockexplorer to tidy them later. Independent records and human work
remain protected.

## Delivery rules 5: complete climbs only (2026-11-18)

The user decided on 2026-11-18 that a climb leaves Rockingest only when all of its Rockingest work is done. These rules replace rules 3 and rules 4 for every new delivery, at the producer and at the owner (shared package 2.1.0, `assembly.rulesVersion=5`).

- **No pending or failed work in a delivery.** Unfinished source review, topo cleanup and line registration, original-map assessment and staging, approach checks and absence assessments keep the climb pending, and failed work keeps it failed. `climb.processing` is never delivered, and the owner refuses it.
  - Rules 4 published "verified subsets" with that work listed, and 242 of the first 291 v2 deliveries went out that way.
  - Pending work does not stop preparation: maps, access and absence checks still run beside a pending review.
- **Genuine gaps are allowed.** A name, photograph, line or position the guide itself does not supply may be missing. Each such gap needs an omission confirmed by an independent check (`climb_assessment.omissions`), and the climb still needs source-supported whereabouts.
- **The rock is established.** Every delivered climb belongs to a boulder or cliff under its sector, area and region. There is no "rock unknown" placeholder. A climb without one waits for native rock recovery (`physical_rock_unresolved`).
- **Approach geometry is compared with Valhalla before delivery.**
  - Each guide stretch is compared with the pinned pedestrian graph.
  - Each gap between two known endpoints is routed over that graph. Only on a definite no-route answer is a dashed straight line, labelled "unverified", allowed.
  - Outside the graph's coverage only the text directions are delivered.
  - A failed or unreachable request is never a result.
  - The owner checks every comparison against the evidence it issued.
  - How Rockingest does it (`climb_approach_routing.py`, `packages/climb-assembly/src/approach-routing.ts`):
    - **TRACE.** A guide stretch (one UNVERIFIED guidebook section) is compared in chunks of at most 512 points chained end to start. Each chunk's sections are exactly `compareGuideTrace`'s answer over the owner's v2 evidence: GUIDEBOOK when nothing matches uniquely, otherwise ALIGNED. The segment's line is the owner's join of those sections. Short alignment joins inside a compared stretch stay estimated connectors, with no further routing (user, 2026-11-19).
    - **ROUTE.** Every gap the guide does not draw is a two-point estimated connector routed between its ends. Those gaps are parking to its line, between two of its stretches whose compared ends no longer meet exactly, its line's end to the sector border, and parking to the sector for written directions only. ROUTED becomes a solid path that also cites OpenStreetMap; a definite NO_ROUTE keeps exactly the straight connector.
    - **Order.** Connectors wait for the compared stretches and placed parkings, so each starts from final ends. Approach ratings wait until all of it is settled, then distance and completeness are measured over the result.
    - **Withheld geometry.** Outside coverage, a route the record model cannot hold (more than 4096 points) or a segment that cannot be compared leaves that approach with its written directions only. Its segments leave the delivery and its connectors are not routed.
    - The former FOLLOW terminal extension is retired: the owner can never reproduce it. Work queued under a retired recipe fails plainly (`approach_routing_recipe_retired`) and is not requested again.
- **Already delivered climbs that fall short** are withdrawn as `PENDING_COMPLETION` (`python -m rockingest_engine.pending_completion`, preview then `--apply`). They return through an ordinary complete delivery, with people's corrections and votes kept by the owner.
- The canonical topo render and its annotation check happen after delivery, in the owner and in RockDev's drawing export. They are not Rockingest work.

## Human review of import proposals (2026-11-19)

The user decided on 2026-11-19 that people review **Import Proposals**, not Raw Facts. The engine setting `proposal_review` turns this on (`python -m rockingest_engine.climb_proposals --enable --reason … --request-id … [--apply]`, read-only without `--apply`). While it is on, fact decisions answer `410 fact_review_retired`, and the source workspace shows Raw Facts read-only, as the evidence behind each proposal.

- **What a person reviews.** One climb with its rock, sector, area and region, its photos and drawn lines, approach, confirmed omissions and, for an update, its field changes against the owner's accepted records. The climb is assembled from approved Raw Facts plus the readings no decision covers yet ("open readings", `climb_proposals.review_rows`). A proposal is offered only while human review is the climb's last remaining blocker (`awaiting_human_review:*`). Maps, media, access and absence checks finish first, so the person sees the climb exactly as it would be imported.
- **When a person is needed.** The gate users had before is kept.
  - A source that approves clean facts automatically (`coalesce(auto_publish, kind='file')`) delivers clean climbs unattended. Its climb waits for a person only while it depends on an open reading the automatic checks could not settle, such as competing grades.
  - A source with automatic approval off also needs a person to approve every new or changed record before delivery. Coverage is per record and by reviewed content (`climb_record_reviews`, `climb_proposals.review_digest`), so shared context approved with one climb also covers it in that climb's neighbours. Revision numbers, contribution replacements and fact lineage are bookkeeping and never reopen a review.
- **Approving.** One request approves up to 50 proposals, so a sector can be approved at once. It carries the person's decisions on every open reading and the reviewed content of each record (`rockingest.climb-proposal-approval.v1`). Platform signs its exact payload, as for any approval. The climb then assembles again from approved rows only. The outbox and the seal still refuse a climb with an open reading, and, for a source without automatic approval, a climb with any record nobody reviewed. The delivery cites the person's approval as `HUMAN`; the owner verifies it with Platform exactly as before.
- **Editing.** A person may write their own reading of a fact shown in a proposal (`reviewer-edit-v1`). It is a successor revision of the same observation. Automatic approval never covers it, no reprojection supersedes it, and an automatic re-reading of that observation never replaces it. The climb assembles a new proposal showing the edit, which the person then approves.
- **Sending back.** A person says what is wrong. Rockingest records feedback on the proposal's open readings (or the climb's own facts) and rereads the source. The proposal stays sent back while the correction runs. If the correction finishes without changing it, the proposal is offered again with that outcome, so nothing waits on a finished correction.
- A proposal whose content changed before the person decided is refused (`proposal_changed`) and shown again.

## Operation modes (2026-11-20)

The user decided on 2026-11-20 that one authority, `engine/rockingest_engine/operation_modes.py` (`settings.operation_mode`, migration 063), decides how much of Rockingest's work waits for a person. Everything that decides that asks it: automatic fact approval (`auto_publish`), the import-proposal gate (`climb_proposals.mode`, checked again at the outbox and the seal), a source's unattended processing (photo cleanup, maps, access readings) and the screens.

| Mode | Who approves Raw Facts | Which climbs wait for a person | Unattended processing |
|---|---|---|---|
| `review_all` | People only | Every climb: each record of its import proposal | As the source's own setting says |
| `review_doubts` (the behaviour until 2026-11-20) | Rockingest for clean facts of sources approving automatically; people for the rest | Climbs with a reading the checks could not settle, and every climb of a source whose automatic approval is off | As the source's own setting says |
| `automatic` | Rockingest, for every ready reading the technical checks finished (`Automatic: automatic mode, no human review`), doubtful markable ones included | None inside Rockingest. A markable doubt is delivered with an `unverified` mark and `assembly.humanReview: REQUIRED` when `review_doubts` would have asked a person (a doubt, or any climb of a source whose automatic approval is off). A machine-clean climb omits the flag and is accepted. Identity, geometry and position still wait (`awaiting_unverified_marking`) | Every source |

- In `automatic`, a markable reading the checks could not verify is delivered with the owner's `unverified` mark (`pending_delivery`), not as a plain value. `assembly.humanReview` is `REQUIRED` for a climb `review_doubts` would have held, and omitted for a machine-clean climb, which stays accepted. A doubt about identity, containment, geometry or position still holds the whole climb (`awaiting_unverified_marking`). A statement a person already rejected or corrected still waits (`awaiting_correction`). A verified reading not yet approved waits on the pace below (`automatic_approval_pending`) only while `DOUBTS_MARKED` is off; with it on, that reading is approved on the pace and the climb delivers the approved snapshot. Unfinished technical work still holds a climb; it is not review. `review_all` and `review_doubts` are unchanged, so the image does not start pending deliveries until the operation mode is switched to `automatic`. Proposal approval and fact decisions then answer `410`.
- Automatic mode paces the approvals no review mode would make (`auto_publish.paced`): at most 300 woken climbs per 10 minutes, the longest-waiting first, so the woken backlog and the version lock keep up. A subject that wakes no climb always goes; approvals a review mode would make anyway are never paced. The switch's preview lists, per source, the readings to approve and the climbs they wake.
- A source's own setting (`coalesce(auto_publish, kind='file')`) applies only in `review_doubts`, and to unattended processing in both review modes.
- Switching: `python -m rockingest_engine.operation_modes --mode MODE --reason … --request-id … [--apply]`, read-only without `--apply`; without `--mode` it prints the current mode. Applying records `operation_mode.switched` and re-judges climbs held for a person, and those of sources whose automatic approval is off. Every other climb takes the new mode on its next turn. Leaving a review mode for `automatic` supersedes the proposals awaiting review. Recorded decisions stay valid history in every direction: an approval made in `automatic` stays an approval after switching back.
- A person's answer stands in every mode. A reading whose statement a person rejected or corrected, at its own revision or a later one, or that restates the very value a person rejected (as a place's change of kind did, `label_nature`), is never approved automatically again (`auto_publish.sent_back`), even when it is the exact value the owner already holds after a retired reviewer's approval lapsed. In `automatic` its climb waits for the corrected reading (`awaiting_correction`). Approvals made before this rule that brought such a value back are found by `python -m rockingest_engine.approval_withdrawal --census` (every source) and withdrawn with `--reason … --request-id … [--apply]`: only automatic approvals are withdrawn, a withdrawn approval is history like a retired reviewer's (`withdrawn_approvals`, migration 064), nothing is deleted, and the climbs depending on it are woken.
- A climb whose completion finds its source's version held by that source's own automatic review waits (`climb_review_source_busy`, state `pending`, tried again after 30 s); it is never marked failed for it.
- `proposal_review` still decides what people review in the review modes: import proposals (on) or Raw Facts (off, retired).

## Durable climb completion

`requirements-v1` is the producer workflow. A source entry owns a durable climb
work item before independent verification or approval; this inventory is work
to do, never published truth. Native verification alone binds source identities
and publishes their Raw Facts. A changed candidate identity supersedes only an
unpublished work item, never an accepted climb or human contribution.

The work item references versioned requirements for source identity and parentage,
whereabouts, original media, cleanup and line registration, maps, approach
calculation and classification, and each genuinely missing element. Their inputs
identify the relevant original bytes and semantic question, not the assembly
generation or the revision of an unrelated source graph. Shared requirements
have shared work and retained proofs. Current native checks can revoke readiness;
an old proof is history, not authority to bypass a new challenge.
Retiring an unused identity alternative may narrow an existing native check.
Reuse requires the actual accepted receipt, unchanged selected identity,
parentage and originals, and an exact match to the current narrower dependency.
New alternatives, changed evidence, open findings and later rejections or
explicit rechecks prevent reuse. Coverage acceptance is never inferred this way.

Completion retrieves one climb's asserted context, assembles that climb, and
commits its outbox entry independently. The shared context accompanies the first
accepted climb and is reused by its neighbours. A successful native check returns
control to the climb scheduler instead of immediately resuming the whole source
page. Other runnable work remains eligible, with shared work and geographical
neighbours preferred when they advance completion efficiently.

The engine starts climb maintenance independently of its source-wide catalogue
maintenance loop. Bounded discovery and requirement admission use a separate
control queue; single-climb completion, owner reconciliation and sealed delivery
use the climb queue. Media staging has its own bounded queue, so an upload cannot
hold completion. None waits behind retained source-wide assembly jobs. Prepared
work keeps the existing provider admission limits,
source ordering, pause controls and paid-call fences.
Positioning maintenance commits each source before reading the next guide's
maps. A completed source's publication and climb-work locks must not remain
held throughout a catalogue-wide pass; a later source failure cannot roll back
that committed progress.
For sources authorizing automatic publication, completion applies the existing
independent-check and review rules to the climb and its asserted ancestors.
Those verified facts do not wait for a source-wide catalogue pass. Active human
reviews, administrative pauses and source rebuild holds still take precedence.

A photograph's quality proof does not depend on every climb shown in it. A
checked subset of line associations can reuse that photograph's existing proof.
New line associations reuse the cleaned bytes and still require independent
verification. A rejected line withholds that association, not other verified
climbs on the same photo. No unverified subject association is published.

Absence is a question about one element and its relevant original evidence. Every
evidence slice must pass independent assessment. PRESENT or UNRESOLVED requests
targeted recovery; failures, unreadability, pending work and exhausted budgets
cannot produce ABSENT. A seal only reads retained proofs and current authority;
it cannot enqueue assessment, cleanup or interpretation work.

`pending`, `running`, `waiting`, `blocked`, `failed`, `ready` and `queued` describe
producer work. Only the owner's canonical inventory establishes an import count.
Delivery acknowledgements are reconciled before retrying or checking new source
freshness, so a lost acknowledgement cannot duplicate an import. Discovery,
approved facts, native activity and cleaned images are never reported as imports.

Activation is explicit per source during rollout. An optional list of source
subjects bounds the initial cohort; it confers no approval or weaker validation.
The first real climb must be accepted and visible in both clients before a broad
rollout. While it waits, the bounded cohort may include neighbouring climbs when
they can advance independently or reuse shared preparation efficiently. A wait
on one climb must not force useful neighbouring work to idle. Retained native
requests keep their inputs, receipts, provider choices
and budgets. Source recapture and destructive resets are not rollout steps.
Use the qualified engine's `python -m rockingest_engine.climb_workflow_rollout`
with the exact source and current version, a stable request ID and either
`--subjects` or `--all`. The default is a read-only proposal; `--apply` records
the source policy transition and wakes the admitted work. It cannot author a
fact, approval or native check. A cohort limits new admission while already
paid calls finish. After it expands to all climbs, remaining source details
and saved plans resume automatically once their required dependency work has
finished, using the original budget. Successful import does not abandon
available grades or descriptions.

Source citations, source asset references, hashes and review receipts may
accompany a RockSuite Climb as provenance. They do not constitute a Raw Fact
delivery or ask the receiver to interpret source material. Raw Fact rows and
their processing queues remain internal to Rockingest.

## Verified guide outline

A source may opt in to `guide-outline-v1` (`sources.structure_policy`), using
`python -m rockingest_engine.guide_outline --source <id> --version <id> --request <id>`
(read-only proposal by default; `--apply` records the policy and wakes the admitted climbs).
Rockingest then reads the guide's own place structure once from its structural
originals (navigation and index pages, headings, document titles, area and sector
lists and the guide-map inventory) and has it independently verified. Only the
verified outline supplies container ancestry: region > area > sector, and the
named subdivisions that are physical rocks. It also assigns every earlier
container or rock reading of the source exactly once: the same place, a rock
inside a sector, not a place, outside the guide, or unresolved. A climb keeps its
own evidence and rock. An earlier reading of one of its places is never assembled
or delivered as its own record: it contributes its reviewed facts, except its name
and parent, to that outline place, for every climb of the place. The place cites
the reading as a source but never claims its identity. Access stated about a rock
belongs to the outline sector holding that rock; an identical approach statement
read twice is one approach. Because the outline answered such a reading's identity
question, the reading's own review need not be settled before delivery; its
reviewed facts are bound to the seal like any other evidence and its media must be
ready.

The outline is one shared climb requirement. A climb waits for it with the
explicit blocker `guide_outline_pending`; when it is verified every waiting
climb wakes. A proposal failing the deterministic structure rules goes straight
to correction without an independent review; a rejected review returns its
findings to a new reading, which answers them with a patch. The review of a
correction round checks only the findings it answered and the statements its patch
changed (with their parents, children and readings); other disputes are kept as
advisories with the adopted outline, so independent reviewers cannot flip settled
judgment calls back and forth. Findings that only leave a reading unresolved are
applied without another reading. After twelve rounds the requirement is blocked as
`guide_outline_unverified`, never adopted. The verified outline is published as
system-derived Raw Facts with automatic approvals, so the existing seal, approval
and receiver checks apply unchanged. Each container's guide-map statement comes
from the verified outline: PRESENT pages are staged as original `SOURCE_MAP`
media; ABSENT uses the outline verification as its assessment; UNRESOLVED or
unstaged maps remain explicit blockers and are never omissions.

## Verified sector climb inventory

With an adopted guide outline a source may also opt in to `climb-inventory-v1`
(`sources.climb_inventory_policy`, `python -m rockingest_engine.climb_inventory --source <id>
--request <id> [--apply]`). Rockingest reads each outline sector's own climb listing once from its originals: each
climb the guide prints there with its printed number or label, its name or the absence of one,
its grade and its rock. Every earlier climb reading of the sector is assigned once: the same climb,
a duplicate of another reading, not a climb, outside the sector, or unresolved. The reading
states whether each matched reading's reviewed name, label, grade and rock agree with the guide.
An independent verification checks the inventory; correction rounds review only what they
answered and changed, as for the guide outline.

During full-source rollout, native maintenance also schedules outlined sectors with no
earlier climb reading. It plans at most one sector per pass, using the ordinary reader,
independent verification, bounded correction rounds and source pause controls. Their exact
shared inventory requirement admits this work without a climb dependency. Scheduling an
inventory creates no climb, fact, approval, omission or delivery; an unread sector is never
treated as empty.

A reading verified as the same climb with matching facts no longer waits for per-page native
re-reviews: the inventory answered its identity question, its source-evidence requirement is
verified by the inventory, native work is no longer admitted for it, and its reviewed facts are
bound to the seal as usual. While a reading still waits for native review, a duplicate, a
non-climb, a reading outside the sector or a mismatch is an explicit blocker; a natively settled
reading keeps its settlement. The inventory merges, renames, re-grades or invents nothing.

Every climb is owned by a cliff or boulder. A matched climb whose own reading and the verified
outline place it only in its sector, and whose inventory names no rock for it, gets one more
verified reading of that sector: the rock the guide places each such climb on. That rock is a
known rock of the sector, offered with its kind, printed name and the guide's own words locating
it. Or it is a new rock the guide names or locates that no reading holds yet, which needs its
printed name or the guide's quoted whereabouts. Or it is none. An independent check verifies the
placement, with bounded correction rounds. New rocks are published as system-derived facts of
the sector (their parent and whereabouts, a name only when printed). Each placed climb is then
owned by its rock, a new rock owing no per-page native review. The seal re-checks the placement
it used, and a climb the guide places on no rock remains blocked.

## Facility contributions (rocksuite.facility-contribution.v1)

Climbing gyms are Rockingest-fed (user decisions, 2026-11-19). Rockingest may set status and
admission and so publish a gym automatically, a checked source reading counts as verification,
Rockingest may create venues keyed by explicit outside IDs, and operator site > directory > OSM.
People's Rockdev corrections still win at the owner. Facility contributions are separate from Raw
Fact review: they carry no approvals and never deliver Raw Facts.

- **Policy.** A gym, directory or municipal-wall source has `sources.reading_policy =
  'facility-reading-v1'`. Migration 061 sets it on every source the facility monitoring manifest
  commissioned (audit `facility.monitoring.configured`) or filed under the Gyms category, and
  `ops/engine/configure-facility-monitoring.py` sets it on new ones. Such a source leaves the
  natural-rock interpretation, the web guidebook and climb work (its pending guidebook units are
  closed with an audited receipt) and is read only for its venues (`facility_reading.py`).
- **Reading.** Once a capture is closed and sealed (and its map links are read), one
  `facility_read` reads every venue the captured pages describe and one `facility_verify` checks it
  independently. Every value is cited with a page and an exact quote. The reader chooses links by
  id and never types a URL, an ID or a coordinate. Code derives the explicit IDs (Rock Climbing
  Portugal listing slug, OSM element, the operator's website host or Instagram profile) and the
  map-link position, APPROXIMATE with 30 m uncertainty. A venue no map link places takes its printed address,
  looked up once with the engine's rate-limited Nominatim client (`facility_geocode`). Only a street-level or
  finer match counts (APPROXIMATE, 50 to 300 m), and matches far apart are ambiguous. A miss is looked up again
  on a capture 30 days later. Opening hours must be normalized and
  admission notes must be paraphrases. A value the check disputes becomes unknown, and a disputed
  name drops the venue. A capture with identical evidence reuses the settled reading without a
  call. A disputed or unverified reading is read again after 28 days. A failed capture states
  nothing. A settled reading completes the version, so weekly checks continue.
- **Assembly.** `facility_assembly.py` merges statements only through explicit IDs or links.
  Listings and OSM elements are strong. An operator host or social page is weak: it joins only when
  it points at one venue, and never creates a venue alone. Each value comes from the
  highest-precedence statement that states it. `verifiedAt` is the newest capture of a reading
  establishing both status and admission. References are every page used, with its capture time.
  A venue attaches to an owner venue, the reviewed seed included, through the aliases of the
  owner's facility snapshot; otherwise it is created under a facility id minted from its
  establishing alias. A gym people created in Rockdev stays theirs: it is held (`facility_person_owned`) and
  never updated.
- **Delivery.** One contribution per venue (`rocksuite-facility:<facilityId>`) goes through the
  RockDB relay (`/v1/climbing/facility-deliveries`, its receipt route and `/facility-snapshot`).
  Lineage comes from the owner's heads; payloads are idempotent; source copies are uploaded first.
  The owner asks the same producer seal route as climbs with
  `rocksuite.facility-seal.request.v1`. Before an envelope is queued and again before it is sent, it is checked
  against the vendored 2.2.0 JSON schemas and the owner's own `validateFacilityContribution`. The assembler
  bundle pins package 2.2.0 and runs that check as `validateFacility`. A venue is re-delivered only when its
  content changes.
  Identical weekly captures keep the delivered basis until it is 30 days old. WITHDRAW
  (SOURCE_RETIRED) happens only when every source of a delivered venue is retired. A closure is
  status CLOSED.
- **Never stalled.** Each venue's state is in `facility_work`: queued, delivered, withdrawn, or
  waiting or held with an explicit blocker (`facility_position_unknown`, `facility_identity_weak`,
  `facility_identity_conflict`, an owner refusal) and its automatic next step. Readings and
  retirements trigger a new pass, and the owner snapshot is reconciled at least hourly.

## A climb

At minimum, a climb is an **identified climbing problem with at least a vague,
source-supported notion of where it is**. A name and printed number are optional.
A numbered entry, a distinct drawn problem or another original source feature may
establish identity. Missing names remain missing; a display label is not a name.
That observation minimum does not by itself admit an import: rules version 3
also require the physical rock's supported point and complete container ancestry.
A broad containing place, approach description or rough sketch can establish
whereabouts without pretending to locate the climb precisely. A name alone with
no location information does not qualify. A boulder, cliff, sector, raw fact or
photograph alone is not a climb.

Mito Alentejano and the Serra da Estrela / Pedra do Urso posters illustrate this
minimum: unnamed numbered entries, including entries marked only by a grade,
project status or “??”, remain valid when their source establishes whereabouts.
Keep their sketch and approach evidence and the gaps in detail. Do not manufacture
a rock photograph or geographic precision from a diagram.

A complete climb has all of the following:

- A name.
- A photograph of the rock on which the climb occurs.
- The climb's drawn line on that photograph, retained as a separate editable line.
- A precise or estimated location, with its uncertainty retained.
- An owning boulder or cliff, under a sector, area and region.

The ownership relationship is `climb -> boulder or cliff -> sector -> area -> region`.
A boulder or cliff is defined by its source-supported position: a precise,
estimated or sketch point with its uncertainty retained. It may be unnamed.
Textual whereabouts remain evidence for locating it, but do not by themselves
establish a position for a new import. Every imported climb has that physical owner. A missing rock
name does not require inventing one or drawing a region on a context-only image.
A defining text entry with source-supported whereabouts may establish an unnamed
rock or climb. Its identity, whereabouts claim, cited target coverage and physical
dependencies must all pass independent native checks before publication. Missing
photos or drawn lines still require their normal processing and absence assessment.
A missing rock identity must be resolved against the source, not replaced by direct sector
parentage. A pitch also retains its owning-route association and sequence.
Existing boulder, cliff, route and pitch identities and history survive migration.
A guidebook sector may contain a single cliff or boulder and share its name.
When the source establishes both the group and its physical rock, Rockingest
represents them as distinct subjects and records: sector -> cliff/boulder ->
climb. The existing rock identity remains attached to the rock. Correcting a
rock's kind must not discard an independently supported guidebook container,
its membership, maps or access information. A common name or location alone
does not establish that extra container or authorize merging the two roles.
Rockingest's source-interpretation validator enforces these direct parent kinds
before accepting a native review. Legacy parent compatibility in the shared
registry is not permission to interpret a new route directly under a sector or
a problem directly under an area. An invalid candidate enters native correction
and then independent verification; missing context remains explicit Raw Facts
until Rockingest has resolved the physical owner needed for delivery.
Explicit re-ingestion or recheck instructions do not bypass that preflight:
an unattempted, unscoped review of a structurally invalid candidate goes to
source-grounded correction first. The original instructions remain attached
through repair and independent review. Paid attempts remain immutable, and
scoped native plans retain their ordered evidence and inspection steps, including
when an unstarted plan is checkpointed for required climb dependencies below.
Reconciliation checks its input readings before purchasing a new call. Reopened
or changed inputs wait for their source work. A historical comparison whose
outputs were all replaced by independently resolved successors remains immutable
provenance; it must not re-enter the repair queue after a contract upgrade.
An optional one-field comparison (such as grade or opening date) cannot reopen
the identity and ancestry it copies as read-only context. Its field may be
enriched after import. Required evidence and any original-source identity
rechecks it requests still have to pass before that climb can be delivered.
Assembly recovery for a missing physical rock or whereabouts targets that
climb's current native source readings. Its shared ancestors' unrelated facts
must not be reopened. Identify the affected climb and native targets explicitly
in the review request, and reuse that request while those source dependencies
are unchanged. Progress on a neighbour, container or media preparation must not
trigger another paid review of the same accepted evidence. A material change to
the affected source targets still requires fresh independent verification.
A region or area name in a local topo's heading normally locates that topo's
climbs; it does not independently define the container. Rockingest retains the
reference and original evidence without assigning definition scope unless the
target actually defines the container or describes its own grouping, boundary,
map or access. That reference still needs verification for the local climb which
uses it, but must not reopen every other climb in the named region.
Automatic publication likewise evaluates independently verified climb requirements
separately from unrelated optional doubts. A doubtful grade or date cannot hold
a current, verified whereabouts claim, topo, map or discipline. This exception
requires a current native projection and its accepted dependency-bound check;
an uncertain requirement, a stale check or a legacy projection stays held.
It does not resolve the doubtful value or approve a competing grade.
Ordinary native review requests check physical identities and their parent
dependencies, required whereabouts and media, and source coverage before
optional attributes. Partial reviews select their next batch in that order;
alphabetical claim IDs must not push a shared parent behind dozens of optional
checks. Every check remains required. Explicit native plans and already paid
attempts retain their exact scope and input, and reordering grants no approval.
Scheduling prefers finishing a runnable climb's required dependencies. It must
never reserve an idle worker for a blocked, running, locked or delayed climb:
other ready work uses that capacity. Compare estimated remaining work to finish
one climb first. A draft with an unidentified physical rock or unknown whereabouts
still owes physical discovery: its short error list hides
dependencies and cannot establish a cheaper completion cost. Prefer runnable
checks for already established contexts; discovery uses available slots when
those contexts cannot run. An unresolved or conflicting parent of a known,
located rock competes as explicit ancestry repair at its estimated completion
cost. It must not be categorically placed behind a larger established branch.
Genuinely assessed omissions and unnamed climbs do
not receive a penalty. An existing immutable scope retains its own climb.
Summed fractional progress across a large unfinished guidebook
must not continually overtake a finishable climb. A shared parent, map or topo
breaks ties when it helps more climbs at the same estimated completion cost.
Estimates use measured native turns, current assembly blockers and the fraction
of required targets covered by the actual immutable scope; they are scheduling hints,
not evidence or permission to omit work. An unproductive retry yields its
preference until another actual native turn runs; it cannot blacklist a shared
parent indefinitely. A rejected review's necessary correction is a new phase,
and a technical failure before any native call is not semantic non-progress.
Durable retry waits remain enforced. Source order, retained paid
results, independent verification and immutable requests remain enforced.
Before a native call, budget admission locks only the selected interpretation.
Maintenance or another climb holding the whole-source scheduling lock cannot
block that independent native work. A busy interpretation lock still defers
admission without consuming semantic allowance or recording an unproductive
model turn. The exact budget, source revision and accepted checks remain
unchanged while waiting. Source/settings eligibility is rechecked at provider
admission; result publication retains source-before-interpretation locking.
Provider admission respects that scheduler's choice. A recently retried or
merely queued request cannot reserve an idle account while it has no executing
worker. FIFO order applies among live contenders, with the original timestamp
retained when deferred work returns. Actual paid calls keep their existing
account leases; account choices, call limits and native checks are unchanged.
The native work boundary is a **climb context**: one climb's current required
source targets and their physical dependencies. It is versioned by those exact
dependency hashes, not the completion state of the whole guide or the revision
of an unrelated branch. Selecting a climb must select the actual work scope,
not merely give a whole-guide job higher queue priority. Repair and its next
independent review retain that context, including any new parent or supporting
feature introduced by the repair. A removed required record still needs review
of its original source coverage. The full originals and candidate remain
available as evidence; scope never hides a contradiction affecting the climb.

Diagnosis obeys the same selected climb boundary as repair and review. New
climb-context requests carry a versioned transport view containing the climb,
its dependency closure and complete original passages, including qualifications,
requested comparisons and attached original photographs. A whole-original
coverage check includes all records represented on that original. Other records
and originals remain discoverable by stable ID; an index is not source evidence.
Global defects or unresolved graph references retain the full input. This view
does not replace the retained graph or packet: corrections apply as patches to
the full revision, and full validation and independent acceptance still apply.
Already attempted requests keep their original input; only unattempted requests
can acquire this transport policy through an immutable replacement.

An ordinary climb-scoped review also runs structural preflight before a paid
semantic review. Known invalid dependencies go to scoped correction first,
including malformed whereabouts claims proposed to identify an unnamed rock.
Their presence in repair scope grants no validity or acceptance. Unrelated
structural findings remain open, and explicit ordered native plans, image
inspections, human feedback and attempted requests retain their own boundaries.

An independently verified parent target can be published and reused while its
source graph's other climbs remain pending. Accepting a context does not finish
the source, approve neighbouring climbs, resolve out-of-scope findings or waive
map, media, boundary and access work. Exact checks and approvals retain their
normal authority. Already attempted requests, human feedback and explicit
native inspection/repair plans keep their exact scope and evidence. New ordinary
requests may be replaced with an immutable climb-context request and a technical
replacement receipt, which grants no accepted coverage.

An accepted child held by an unverified ancestor exposes that ancestor's missing
checks in its required work. A registered parent's cited defining original is
also required work before that original emits its first fact. Context-only
mentions and retired readings cannot claim that priority. A dangling published
parent reference returns to native review of the child relationship.
Conflicting direct parent statements also return to targeted native review,
even when each proposed parent has defining facts. The review receives the
competing source relationships; neither assembly nor name matching selects a
winner. Region definitions receive the same source comparison as areas and
sectors. Unchanged conflicts reuse their recovery request, while changed
competing evidence requires a new comparison. Shared
original definition anchors retrieve possible parent identities, including when
the reference has no existing key. These are fallible comparison hints, never
proof of identity or permission to manufacture a parent. The native reviewer
must establish the relationship from the originals, with independent checking.
An unattempted, unreserved native repair-plan step
for an unrelated branch may checkpoint at this boundary. Rockingest retains the
entire original request, scope, evidence, instructions and remaining ordered
steps, then issues a separate immutable request for the selected climb context.
Only independent acceptance of that context and its physical dependencies
releases the checkpoint. The original plan resumes on the current graph revision
with its original intent and remaining steps. This never resets a budget, edits
a paid request, authors source facts, grants approval, or finishes the source.
Human feedback, active/paid steps, image inspections and comparisons cannot yield
through this mechanism. A pending or rejected context keeps the checkpoint.

An assembly finding about a climb's missing rock, parent definition or whereabouts creates a
climb-scoped native recheck. An unstarted ordinary page-wide review may yield
to that required work; the old request remains immutable with a replacement
receipt. Other unchecked records remain pending and return to ordinary
arbitration after the context is resolved. Paid work, reserved workflows and
human feedback tasks cannot be replaced by this recheck. An unattempted native
plan uses the same immutable checkpoint and independently checked resumption
described above. Existing
reading instructions are retained through the climb correction and the later
page remainder. This handoff
does not change the candidate, accept evidence or renew the provider budget.

After a completed correction, one runnable independent review receives the
finishing allowance before new climb hints are considered. Other workers remain
available for efficient work elsewhere. The corrected climb keeps its scheduling
association across graph revisions while the next assembly snapshot catches up;
this association grants no readiness or publication authority.

Existing native multi-step repairs obey the same bounded-review rule. Each
step's review checks that step and its physical dependencies, including a new
parent introduced by its correction. It must not expand to every unchecked
record on the page. The remaining ordered steps and their original evidence
requests stay intact, and missing checks continue the current step before the
plan advances. Image inspection retains the step boundary. An unattempted
legacy review with an accidentally expanded target list may be replaced by a
bounded request; its paid history, source graph and native plan stay immutable.
An independent finding can request a missing original by its exact captured
text or image anchor ID in its reason or resolution. Rockingest resolves that
request within the same source version and the current target's scope; it must
not repeat a review while silently ignoring the requested photograph. Requested
images remain read-only context within the existing attachment limit, with any
deferred originals explicit. Retrieval never establishes a relationship or
accepts the finding's proposed correction.

When switching climbs, prefer neighbours: the same cliff or boulder, then the
same sector, area and region, using available source positions within those
groups. The last admitted climb retains this preference across restarts; it
does not reserve capacity. More efficient shared work or a shorter ready path
to another climb can take precedence. Queue hints never change guidebook
boundaries or establish a location that the source has not supplied.
Original guide-map inventories run while climb interpretation is still in
progress, including before the first branch settles. They must not wait for
the entire guide to finish. A current source map marker can nominate an
original for inspection without a coordinate calibration; nomination does not
establish map content, ownership or geographic position. The existing bounded
native inspection, configured provider scope, pause controls and independent
climb delivery checks still apply.

An approval is an immutable historical decision, not a permanent instruction
to project that reading into every later climb. Rockingest retains a separate
current native projection. An independently checked replacement supersedes
the former projection of that exact target, including a parent or photograph
which the corrected reading no longer asserts. Removing a target requires
independent verification of the current reading and source coverage; unfinished
removal checks remain attached to the affected climb. Facts, citations, human
corrections, checks and approval history are preserved. Neither a draft change
nor a budget-settled uncertainty grants retirement authority.
The same current projection governs source identity suggestions and automatic
publication holds. A retired reading must not return as supposedly independent
context and make the native reviewer repair the same obsolete relationship again.
An explicit historical key can still locate its originals for a source-based
comparison; that lookup confers no current-definition or approval authority.

Completeness does not require a grade or every possible characteristic. A
complete climb can receive further descriptions, grades, disciplines, access
information, photographs, lines and other characteristics through later revisions.
An estimate is a supported estimate with an identified basis, not an invented
coordinate. The line must refer to the exact photograph on which it was drawn.

Topo preparation is required ingestion work whenever the source supplies a topo.
The existing topo cleanup stack remains part of Rockingest: extract original
photographs and vector lines when available; separate page panels and crop to
the correct rock; match each line to its climb; follow the actual printed ink;
remove printed route ink and labels with the bounded cleanup/inpainting process;
check leftover ink; and prepare the display photograph with independently
editable lines registered to those exact image bytes. Preserve the immutable
original and the processing provenance. A shared photograph is processed once
for all its climbs. These responsibilities apply to web sources as well as PDFs.

If removing ink destroys rock detail or cannot be done reliably, retain the
original photograph as evidence and explicitly record the unresolved cleanup.
That original must not become the display image beneath editable route lines.
Only independently verified `CLEANED` or genuinely `ALREADY_CLEAN` pixels can
complete preparation. Historical `ORIGINAL_PRESERVED` receipts remain immutable
evidence but cannot be reused as display proofs. Unfinished topo cleanup,
line matching, quality checks or byte delivery blocks import. Genuinely absent
topo information remains an explicit omission; a map or diagram is not a rock
photograph. Retiring the old standalone topo delivery transport must never retire
this processing stack: its outputs belong inside the climb delivery.

The pixel renderer blends overlapping predictions made from unchanged source
windows, modifying only the ink mask and its antialiased fringe. Preserved
results from the former renderer receive one versioned rerender from their
immutable source, retaining their corrective round and any bounded masks. They
must pass a fresh independent check for both residual annotations and damaged
rock. This recovery also reaches completed deliveries without reviewer action;
it neither resets the repair budget nor authorizes facts or publication.

An independent rejection for leftover ink must return to image cleanup, with
localized evidence, rather than repeatedly rereading otherwise correct source
facts. Verification first returns the completed photo/line/cleanup verdict.
When correctly registered lines and an actual rock photo still have removable
ink, a separate native localization identifies small polygons around it,
including white endpoint centres, numbers and grade labels. Localization cannot
accept a photo. It first identifies bounding rectangles as work locations, then
traces actual ink in small crops of those regions. Rectangles never authorize
pixel removal. Every crop needs a completed native response; their bound union
retains the existing per-polygon and total-mask limits. If overlapping work
rectangles alone exceed the crop-count bound, Rockingest partitions their exact
pixel union into disjoint work rectangles under the unchanged count and area
limits. This drops neither source coverage nor holes between marks, changes no
native answer, and grants no mask or acceptance authority. Successful existing
partitions retain their original boundaries. The full repaired photo
still needs an independent verdict. Failed monolithic localization retains its
paid partial reply and moves once to these smaller tasks. A completed legacy
localization whose mask was rejected also moves once to region localization,
retaining its native answer and rejection unchanged. The rejected polygons
never become cleanup permission, and this consumes no additional repair budget.
A timed-out legacy verifier's partial reply is retained as
unverified context for the smaller review, never replayed indefinitely as if it
could become a completed answer. This changes neither provider assignments nor
the call limit. At most two corrective passes
reuse the immutable original with accumulated bounded masks; each output needs
another independent verification. Oversized masks and an exhausted repair budget
remain unresolved and block delivery. They never justify automatic acceptance or
preservation. A corrected tracing algorithm may retry an older technical line
failure within the same corrective-pass budget, preserving the source lines
and requiring a new independent check. When the current computational tracer
changes reviewed source lines and independent verification rejects their
registration, Rockingest may pair the exact retained cleaned photograph with
those exact source lines once per photo/line revision. This technical recovery
retains the failed trace and verdict, binds their immutable receipts, and needs
a new independent full-photo check. It repaints no pixels and does not renew the
corrective-pass budget. Subsequent ink cleanup preserves these source lines.
If the restored source lines also fail, or the source crop is wrong, correction
returns to source interpretation. The search radius for
finding ink must not loosen the fidelity of the resulting editable line.
Native ink masks include a bounded four-to-eight-pixel source-image margin for
antialiased label edges; the existing per-polygon and total-mask limits remain.
A photo rejected after the old narrow-margin renderer may have its exact retained
native mask recomputed once per corrective round with the versioned fixed
renderer. This creates a new output and independent full-photo verification;
the original, previous output, native polygons and verdict remain immutable.
It neither adds polygons nor resets the two-pass corrective budget. Current
renderer failures remain unresolved, and a spent corrective budget must not
queue further localization that cannot be used.
An assembly request delayed in the queue consumes the current source progress
when it starts. New work arriving during that pass remains a subsequent request;
it must not require the whole guidebook to become quiet before any climb can
progress. Each climb still needs current evidence at sealing and delivery.

Within a source, a photograph's corrective passes keep its original queue
position so that it can finish before later photographs; source-family priority
still applies.

## A sector, an area and a region

- A **sector**, at minimum, contains one or more neighbouring positioned boulders
  or cliffs and their climbs, together with original guidebook maps whenever
  those maps exist. Its position and outline derive from its physical children.
- A **complete sector** meets that minimum and has one or more parking locations
  and one or more approaches connecting a parking location to the sector's
  border. A parking point without a connected approach, or an approach that
  stops short of the border, does not make the sector complete.
- An **area** is one or more neighbouring sectors, together with one or more
  original guidebook maps whenever those maps exist. Its geometry derives from
  its sectors' complete outlines.
- A **region** is one or more neighbouring areas, together with one or more
  original guidebook maps whenever those maps exist. Its geometry derives from
  its areas' complete outlines.

For places created in RockDev, its configurable clustering distances determine
when boulders form sectors, sectors form areas, and areas form regions. Imported
guidebook groups retain explicit guidebook membership instead of being regrouped
by those distance settings. The geometry rule is shared by both kinds of group.
Shared wording or an arbitrary distance threshold cannot invent an imported group.
Containers need no separately supplied coordinates or boundaries. The shared
owner derives sectors from positioned rocks, areas from sectors and regions
from areas, then resolves sibling overlaps and child containment. A derived
container boundary must be logically valid: one continuous container;
every child container smaller than and fully contained by its immediate parent;
and no overlapping unrelated containers. Ancestor–descendant nesting is the
permitted family overlap; siblings are disjoint (touching borders are allowed).
Source pins, polygons and original maps remain immutable evidence. They neither
replace child-derived geometry nor locate a child without its own supporting
evidence. Rockingest validates rock positions and the complete connected
hierarchy before delivery. Rockexplorer retains that membership and computes
the common geography for both applications. An unlocated historical branch has
no geometry until source-backed positions are recovered; no coordinates are
invented. Child movement, reparenting or withdrawal recomputes ancestors and
publishes only actual changes.
The first imported climb may establish the first sector, area and region in its
connected branch. Later neighbours reuse those same identities. Empty sectors,
sectorless areas and arealess regions are not valid imported containers.

Original guidebook maps are required supporting media, not optional enrichment,
when the source contains relevant maps. Retain the original full page and any
cropped map figure, its citation and the place association. The full page has no
crop; a figure retains its actual crop. The same original may support multiple
containers when the source establishes that coverage, without duplicating bytes.
A generated outline or basemap is not a substitute for an original guidebook map.
The producer must establish map availability from the original source. A missing
extraction, unresolved association, failed crop or unstaged image remains pending;
only evidenced absence permits a container without an original map.

Sector access completeness is separate from minimum validity. Missing parking
or approaches must be shown as missing and must never be invented. Available
access evidence must still be processed and delivered. Area and region validity
does not require a separate parking or approach at those levels.

When approaches exist, **Rockingest owns their classification by distance,
steepness and exposure and the calculation of the preferred approach**. These
are assembled RockSuite Records, with the evidence, uncertainty and comparison
basis retained. Unknown steepness or exposure must remain unknown, not become
zero or imply a safe route. Preference is a documented comparison among the
sector's available approaches, not a safety guarantee; unresolved evidence must
remain visible. Rockexplorer validates, stores and presents the delivered
classifications and preference. It must not classify, rank, choose or silently
recalculate them during import or reads. Geographic evidence may be obtained
through the shared geography service, but Rockingest owns interpreting it and
making the classification and preference decision.

The current comparison is `exposure-steepness-distance-v1`: compare lower known
exposure first (low, moderate, high, then unknown), then gentler known steepness
(gentle, moderate, steep, then unknown), then shorter known distance (unknown
last), and permanent ID as a stable tie-break. Exactly one candidate is preferred.
Retain the candidate IDs, rank and an uncertainty flag when any comparison input
is unknown. When the guidebook supplies a boundary and a path crosses it,
Rockingest ends the delivered approach at its first boundary crossing, before
measuring distance or ranking alternatives. The immutable Raw Fact retains the
source's full line. A path entirely inside the sector does not establish a
parking-to-border connection. Without a known boundary, retain the source path
and show that the sector-border connection is unverified.
When a source path ends short of a known border, Rockingest adds a generated
connector from its end to the border and routes it over the pinned pedestrian
graph, like every other gap (rules 5, above). Each proof is fresh and bounded,
and Rockingest verifies source, request, expiry, proof hash and the complete
pinned shard selection before calculating. The source segment and Raw Fact
remain unchanged apart from its compared geometry. Failed evidence retrieval
remains pending, never evidence of no path. One durable calculation is shared by
climbs using the same stretch or gap, and its receipt binds the assembled
delivery before classification. A geographic proof establishes geometry, not a
terrain survey. Whole-route steepness and exposure therefore remain unknown when
any connector Rockingest added is part of the walk, routed or estimated. Known
source-section hazards are retained in the reasons. Rockexplorer does not perform
these import calculations.
Distance is the measured connected path length when geometry exists,
otherwise the source-stated metres, otherwise unknown. Display stars are three
through 500 m, two through 2000 m, and one above; they do not replace metres.
No nearest road may be presented as a known parking, and no straight-line gap
may be presented as a source-established walking route.

## Genuine incompleteness and unfinished work

Each missing completeness element must distinguish **source information that is
genuinely unavailable** from **work that the system still owes**.

| Condition | Delivery treatment |
| --- | --- |
| Relevant evidence has been processed and genuinely does not supply an element | A climb with at least source-supported whereabouts may be imported. Show the missing element, reason, source/version and evidence or assessment that establishes the omission. |
| Relevant capture, extraction, reconciliation, review or media processing is unfinished | Keep that climb's import pending. Do not label the information absent. |
| A technical step failed | Keep the failure and recovery work visible. Do not turn a failure into permission for an incomplete import. |
| Evidence conflicts or remains unreadable | Keep the unresolved issue explicit. Delivery needs an evidence-backed determination that the information is genuinely unavailable; elapsed time or exhausted retries alone do not establish that. |

Readiness is scoped to the climb and its dependencies. Unrelated unsettled
branches must not stop a ready climb. Optional enrichment can continue after
delivery; its outstanding work remains tracked and is not reported as completed
ingestion. Information found later updates the existing climb.

When a source authorizes automatic publication, independently verified clean
facts are eligible without an arbitrary manual-review sample. Unresolved uncertainty,
conflicting readings, unresolved findings and unfinished required work still
block the affected climb; automatic decisions retain their system identity and
do not manufacture human approval.
Independently verified textual whereabouts may describe a known containing place
while explicitly leaving the rock's exact position unknown. That qualification
is not an unresolved reading. The producer may automatically approve this exact
source statement only with current independent acceptance, verified dependencies,
no competing alternatives and a nonempty explanation. It retains the immutable
uncertainty and includes the complete statement and explanation in the climb's
and rock's location hint, without creating coordinates or claiming precise location.
Conflicting places, unreviewed statements and uncertain names, grades or coordinates
receive no exception. Missing exact location still needs its own absence assessment.
An independently accepted Raw Fact with a current native publication receipt may
receive that automatic decision while the same reading repairs other targets.
The accepted target, current evidence and verified parent/feature dependencies
remain mandatory. A whole-page repair state must not hold otherwise verified
shared context indefinitely; climb assembly still checks all of that climb's
required work before delivery.
Read-only context references in another climb's reading do not reopen an already
verified parent. That reading's own climb still requires its complete verified
parent and feature dependencies. New definitions, required observations or media
about the parent remain real work for that parent.
Identity suggestions must retain their external source reading. A foreign topo
reference to a key does not make the consumer's own published name, kind or
parent independent evidence. If no external reading is retained, retrieve the
current foreign definition and originals as unverified context; never fall back
to the consumer's mutable display index. Actual changed foreign definitions
still require review, and no lookup may author an accepted check.

Missing ancestry or a rock position remains explicitly unresolved and prevents
a new import under preparation rules version 3. An absence assessment cannot
waive the connected hierarchy or physical position requirement. Historical
text-only records and their evidence remain readable. Rockingest must not fabricate parents, coordinates, photographs or
lines to meet the completeness definition. Both applications must make imported
incomplete climbs discoverable and show what is missing.

## One import

One accepted import delivers **one identified climb**, accompanied by the known
information required to represent it:

- Its source identity, name when available, and available characterisers.
- Its known sector, area and region, or explicit genuine omissions.
- Its supported whereabouts, plus rock association, photograph, line and a
  precise/estimated position when available.
- Source evidence, revision lineage, authorisation and omission assessments.

The first climb brings any required parents that do not already exist. Subsequent
climbs reuse them. Parent and media records are supporting context, not additional
imports. Shared photographs and parents must not be duplicated per climb.

Acceptance of a climb and its declared context is atomic. Bytes may be transferred
in advance, but an unavailable promised photograph or an unfinished promised line
keeps the import pending. If an element is genuinely absent, the explicit omission
is part of the accepted climb instead. Rockexplorer returns a receipt tied to the
climb identity, revision and exact accepted content.

Retries of the same delivery do not create another climb or increment the import
count. Enrichment, corrections and withdrawals are revisions of the existing
identity, with retained history. Conflicts with existing identity or human edits
must be reported and resolved without silently replacing human work.
Further source evidence for an already identified climb updates that climb;
it does not create another climb merely because a different source supplied it.

Every record in a delivery carries this source's contribution revision. The
owner refuses a revision below its own, and an equal revision with different
contents. Withdrawing a contribution (a climb withheld until complete, or
context released with it) raises that revision by one. Once no live
contribution names this source, the owner leaves the record out of the
assembly snapshot. Rockingest therefore records the last revision the owner
accepted for each record (`climb_record_revisions.accepted_revision`), and
re-sends a record hidden from the snapshot at least two above it. A visible
withdrawn contribution is raised once, not again on every assembly.

Assembly applies the owner's permanent identity merges before resolving ancestry.
A historical parent link between two identities merged into one record becomes
internal to that record; it must not become a self-parent conflict. Keep its
original Raw Fact and approval history, retain all external parent assertions,
and still block genuine self-parent relationships or conflicting external parents.

## Reporting and migration

Report imported climbs, distinguishing complete and genuinely incomplete climbs.
Keep pending and failed deliveries separate. Facts, sectors, rocks, photographs,
topo packages and HTTP batches can have operational counters, but none is an
import count. An unnamed climb with only rough whereabouts counts as one incomplete import,
with its genuine omissions visible. A name-only unlocated entry remains pending.

The implementation must introduce a versioned climb-delivery envelope and
receipt, move source assembly out of Rockexplorer, preserve existing aliases and
corrections, and qualify replay, incomplete delivery, shared parents and media,
late enrichment and failures. Producer tests must prove that invalid context,
unfinished work and Raw Fact payloads cannot enter the delivery queue, including
through retry and recovery paths. Receiver validation must not be used as a
repair loop to make those tests pass. Existing fact receipts and pending topo
packages must not be relabelled as successful climb imports without
reconciliation. The legacy Raw Fact delivery path must not remain an automatic
fallback that bypasses the new contract after cutover.

## Versioned implementation

The shared package is `@batestinha/rockexplorer` 1.32.0 (installed under the
existing `@topomare/rockexplorer` alias by the two applications). Rockingest's
`packages/climb-assembly` uses the same immutable artifact. The shared schema,
record reducer and graph validator are the rules; Rockingest owns the code that
interprets and assembles its observations into those records.

Qualified climbing information uses the owner's observation-valued
characteristics and optional `record_information` claim. Native interpretation
keeps the full source statement as text; reviewed typed claims can additionally
supply the owner's structured values. The producer consumes the generated
`rockexplorer.information.json` rules and parity fixtures alongside the JSON
schemas, so Python and the assembled delivery enforce the same applicability,
dates, range ordering and entry identities.

Assembly retains distinct observations, their qualifications and revision
evidence. It never substitutes ingestion time for an unknown observation date,
copies collective sector conditions onto every climb, converts opening/equipping
into a first ascent, or infers LANDING stars or a separate project status.
Start/finish source references use `relatedSourceSubjectId`; only an already
accepted, distinct problem on the same boulder supplies a canonical
`relatedClimbId`. Unresolved references keep their narrative. History and access
entry IDs are namespaced by stable source observations, so retries do not create
new entries and separate source statements do not overwrite one another.

The owner and consumers must accept the same tested immutable shared package
before these additions are enabled in the producer. Existing approvals and
source evidence remain authoritative; a schema upgrade does not manufacture
new approval or mark pending work complete.

- `engine/rockingest_engine/climb_assembly.py` and `packages/climb-assembly`
  assemble one climb, resolve permanent aliases, check current dependencies and
  validate the complete resulting graph before inserting an outbox envelope.
  Each climb commits independently of failures in another branch.
- `climb_readiness.py`, `climb_assets.py` and `climb_assessment.py` retain pending
  work, bind lines to the exact cropped photograph and require independently
  checked source evidence for omissions. A diagram cannot satisfy the rock-photo
  requirement. `climb_topos.py` completes and verifies cleanup before bytes are promised.
  `climb_preparation.py` establishes original map availability and delivers approach classifications and preference.
- New upserts require `assembly.rulesVersion=3`: positioned physical ownership, complete ancestry, prepared containers,
  verified topos and producer-owned approach classifications. Historical accepted envelopes
  remain readable and exactly replayable.
- `rocksuite.climb-delivery.v1` and `rocksuite.climb-receipt.v1` replace the live
  Raw Fact intake. The receiver authenticates the producer seal, actual approval
  references, retained source versions and staged photo bytes. It commits the
  supplied records and immutable receipt atomically, with no source projector.
- Delivery checks for an existing exact receipt before checking whether source
  evidence is still fresh. A lost acknowledgement therefore recovers the
  accepted revision. A changed owner graph supersedes pending work and triggers
  producer assembly before another delivery attempt.
- Website intake also reopens already sealed pending bodies in the current
  edition and sector before repeating photo preparation. Each invocation looks
  up at most eight climb IDs. The job resumes after the last checked ID as long
  as its section inventory is current. A matching owner receipt records the
  original acknowledgement. A conflicting response leaves that sealed
  delivery held until an exact acknowledgement is available. After a definitive 404, the ordinary send path checks the
  original body against current evidence. The progress ledger can project an
  unambiguous assembly identity while the sector inventory still shows an
  interrupted preparation stage.
- An acknowledged website climb keeps its current revision when independently
  verified shared-photo preparation changes only a sibling's lines. Reuse
  requires the exact source, current owner head and supporting records,
  unchanged photo bytes and crop, and both native cleanup and verification
  units. The climb's own recorded lines must match, and a drawn view must
  still provide them. A previously incomplete receipt remains incomplete.
- The owner's `rocksuite.import-summary.v1` counts distinct active canonical
  climb identities. Retries, enrichment, parents and photographs add no imports.
  Merges preserve old receipts while reconciling current identities. Rockingest
  displays the last canonical reconciliation and separate assembly/delivery
  failures. Retained legacy fact receipts are not counted as climb imports.
  An assembly failure remains unfinished work and schedules a durable delayed
  retry. It releases the shared delivery slot so another source can proceed;
  it does not mark the failed generation complete or bypass any check.
- Both viewers use the shared missing-information, whereabouts and photo-line presentation.
  An absent name is explicit, source numbers stay labels, and text-only whereabouts
  are searchable without creating a false map point.
  Human corrections and independently supported records survive withdrawal.

Source-scoped rebuild holds block new producer seals while the audited owner withdrawal
removes only that source’s materialisation. Original claims, aliases, receipts, protected
media and independent human work remain history. The canonical topo adapter consumes
accepted cleaned photos and separate lines into RockDev’s existing editable Drawpile
workflow; native replay and verified drawing revision checks remain mandatory.

Schema changes are Rockexplorer climbing migration 019, Rockingest engine schema
50, RockDB migration 056 and RockDev migration 414. Deploy the shared owner and
viewer byte boundary before enabling the producer; install the same package
bytes in all three consumers. Existing legacy source records, aliases and
receipts remain history and are reconciled through explicit contribution
replacement. There is no live Raw Fact, separate topo or parent-only fallback.

Low cliff is retired from the current model. Existing low cliffs are boulders
with the same identities, associations and history. Current materialisations and
scanner projections use `BOULDER`; old signed facts, observations and model
artifacts retain their bytes and are decoded at historical read boundaries.
New climbing records are always public. Protected source evidence, unpublished
working media and personal logbook data have their own access rules.

## Supervise an imported guidebook

Engine schema 58 exposes a sector ledger in the source workspace. Each entry
retains the inventory verifier, the quoted page, the independent reading, the
current assembly requirements and the owner delivery receipt. A citation found
in both reciprocal translations can lead to an existing review. Only a current
independent identity check can bind the printed entry to a climb.

After the coordinated release, preview the campaign for a sealed, current
edition with the native engine command. Repeat the command with
`--apply PREVIEW_SHA256` to enable that edition. The evidence hierarchy and
ordinary provider allowances continue to govern native work.

```sh
python -m rockingest_engine.source_campaign --version EDITION_UUID --purpose supervision --state enabled
python -m rockingest_engine.source_campaign --version EDITION_UUID --purpose learning --state enabled
```

Install the checked-in `topomare-rockingest-source-observer@.service` and
`.timer` on the release host. Enable the timer instance for the edition UUID.
Each pass reads one page of RockExplorer IDs and revisions through the assembly
API and measures both application caches at their deployed web image digests.
A pending page resumes after interruption.

Use `python -m rockingest_engine.source_observations --version EDITION_UUID
--expected RECORD_ID` to inspect the visuals for a record. Inspect each original
map, photo and processed topo in both authenticated live applications. Keep the
two PNGs in a private release-evidence directory under their SHA-256 filenames.
Submit the paired observations with the native engine command
`--review /private/evidence/report.json`. A change in the owner revision, image,
bindings, or either deployed web digest requires fresh visual evidence.

Close a sector after every printed entry has a verified disposition, every
required climb has an owner receipt and both readers show its revision.
The read-only `source_observations --version EDITION_UUID --sector-status
SECTOR_UUID` command checks the v2 receipt, current owner head, both web builds
and every visual on the climb and its public context. Retain its evidence digest
with the paired browser reports when the sector closes.
Include the associated containers, access and original maps in the visual
review. Report unresolved readings, missing prerequisites and display
discrepancies with their source-entry IDs. Inventory count, successful provider
calls and delivery attempts measure different stages.

### Rockexplorer 2.15.1 reader release

The producer bundle reads a source-cited pending assessment for a cliff position or a sector guide map. The record carries its original edition, scoped question and evidence. A pending position supplies no map pin. A pending map assessment keeps the guide’s map status open. Both apps must display these states and their source marks before the owner can accept them. Ordinary production imports remain retired pending unattended qualification and an authorized rollout.

### Pending whereabouts with a marked source cliff association

In Rules 9, a first website climb may carry a pending individual cliff
location beside its explicitly doubtful physical-cliff association, only
when both marked-public capabilities and pending-source-assessments are
available and the source is in automatic mode. The selected, approved
source relation must be the current deterministic publisher panel
association, with its exact current bilingual catalogue row, panel
original, citation region, named cliff and same source/edition/sector.
The producer reopens that one elected Raw Fact's full citation (the normal
bulk assembly projection intentionally strips locator/text), checks the
existing panel unit and all the current scope originals, and binds exactly
the ordinary location question to the same relation revision that is
marked. The mark is provisional until the ordinary mark and review path
actually stamps it on the transmitted record; failure, conflicting
individual position, a moved parent, wrong original, competing verified
relation, missing independent cliff name, stale/missing question or a
changed owner head remains a hold.

This is neither a geographical assertion nor a verified omission. It
does not add or correct a grade, expose a route drawing, permit an
arbitrarily selected cliff, substitute a native offer, change an accepted
climb's parent or relax a verifier. An unlocated marked placement is
currently restricted to a new exact same-source cliff context; existing
owner reference cases keep their separate established path. The current
owner proof and capability checks still run before sending.

The original publisher image and the normalized full gallery frame are
separate identities: the original must remain in the closed source scope;
the elected citation's raster and page identity must match the same
panel's current registered full frame. A catalogue numeral retained in the
root's approved source-label evidence may identify a route that does not
surface its numerical label in the published fields. A missing, mismatched
or competing approved numeral is not a pending-line or pending-location
basis.

When a new compatible normal reader is installed, a current website job
that was held on an exact publisher panel's potential marked-cliff relation
is eligible for one ordinary complete-sector re-read only if all four
authenticated reader capabilities are available. The current complete
scope, source/edition, bilingual catalogue row and image/panel identity
must agree; an already received or verified-rock row is not a new marked
admission. The normal claim/inventory and approval checks are unchanged.
Admission does not assert a position, mark or approval; the ordinary
source stage and elected-fact checks reconstruct them independently.

An acknowledged **pending** ordinary website climb can retain its exact
owner head when the same source's accepted AREA/REGION contributions are
subsequently used as pure context references. The producer must confirm
the prior immutable envelope and incomplete receipt, same source edition,
approvals, pending evidence and non-reference records, the exact current
owner head and boundary revisions, and all active previously owned
contributions against accepted local revision hashes. Mere assessment
identifier churn is insufficient: any changed approach comparison must
be an exact current calculation from the same independently retained
proof, input and result; other assessment changes take the ordinary
delivery path. Fresh, changed or missing content, released context,
and stale or newly marked references do not qualify for this no-op.
The existing owner history stays intact; the producer records an unchanged
pending receipt rather than sending a second envelope.

For the ordinary website path an open archive can still have an exact,
independently established sector and current source-scoped pending
location and pending line statements. When those individual witnesses
exhaust every missing element, there are no omission statements to verify;
the producer materializes the mark and both pending work statements without
requiring an empty whole-archive absence assessment. Any additional actual
missing element still uses the existing omission verifier, and a failed
placement/line/current-scope/election check prevents the combined delivery.
An uncertain grade is not made definitive and no route or cliff coordinate
is inferred by this combination.

### Preserve exact owner rule refusals in ordinary delivery

A terminal authenticated `422 climb_rules_refused` is not a transient network
failure or a verified source omission. Both the managed worker and foreground
delivery now preserve a bounded, source/edition/assembly/revision/sealed-payload
bound `rockingest.owner-rule-refusal.v1` audit witness. Known owner machine
reasons (e.g. `documentary_photos_disabled`) stay distinct; unknown reasons retain
only the generic code, never arbitrary response text. The previous accepted
receipt remains visible independently of the outstanding refusal.

Both paths recheck the exact owner receipt: an existing valid receipt is
recovered, an explicit 404 permits holding/superseding the exact refused seal,
and an uncertain lookup records a receipt-recovery-only marker rather than
repeating POST. The marker survives ordinary retries. Identical current assembly
inputs remain a failed owner-rules hold; changed evidence must pass ordinary
assembly/seal checks. This does not grant a capability, authorize a new
envelope, clear a previous hold by configuration inference, alter the owner's
rules, or blindly resend a previously refused seal on a feature
flag change. Existing `unverified_readings_disabled` retry semantics and the
specific approach-ledger 409 proof are unchanged.

Private W39 source evidence on 2026-12-05: four genuine sealed contributions
included documentary media, while 35 did not. The retained c9a61d70 owner
was configured without `CLIMBING_DOCUMENTARY_PHOTOS`. Its exact stock
`ClimbLedger.receive` rejects the four before source proof or writes; all 39
same bytes pass shared Rules 7 validation. The official 2.14.0 owner-package
and 2.15.2 public-reader media package offline checks are independent
diagnostics, not new receipt or publication qualification. The already
historical generic refusal lines cannot be retrospectively reconstructed into
authenticated audit events. Only a separate reader-first capability
qualification may safely permit a new real delivery of the still-pending seals.


Documentary photography is a changeable capability, not a permanent rules
conflict. For a newly observed authentic `documentary_photos_disabled` on a
body carrying documentary media, the exact old seal stays in waiting state.
The separate protected owner/relay feature negotiation is read fresh after the
same exact receipt lookup; explicit true allows normal source/approval/owner
validation and at most one ordinary POST. False, legacy/missing or malformed
readiness replies never cause a POST. Normal DBOS delivery retries use a
15-minute feature poll. The ordinary deterministic foreground importer queues
one source/edition/section/subject/assembly/digest-bound
`owner_documentary:<seal UUID>` continuation through its existing durable
source scheduler. It checks only that exact body, never reruns optics or a
source catalogue, and capability polls do not consume the ordinary error retry
budget. An accepted receipt is reconciled through the ordinary publication
inventory. The older general capability ABI remains exact.

This protocol does not manufacture a typed response for old generic historical
refusals. A legacy terminal superseded seal with no retained exact reason is
not automatically reopened. The four actual W39 refusals were still pending;
their prior independently diagnosed gate refusal does not become a fabricated
audit event. A separately reviewed private capability trial may reconcile
their original exact bodies, while release negotiation is separately qualified.

### Documentary photo capability in Rockexplorer 2.15.3

The assembler pins Rockexplorer 2.15.3 and its 36 published climbing schemas.
Rockexplorer exposes documentary-photo support through the authenticated
`GET /v1/climbing/climb-delivery-documentary-capability` endpoint. Its
`documentaryPhotos` boolean says whether the owner accepts documentary photos.
Rules 8 and 9 keep their existing capabilities response. A consumer can read
a documentary photo's source evidence and credit from the short media summary.
This package update grants no publication permission.
