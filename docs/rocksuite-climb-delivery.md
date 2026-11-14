# RockSuite climbing model and delivery contract

Accepted direction, 2026-11-14. **RockSuite** is the collective name for
Rockingest, Rockexplorer, RockDev and RockDB. It has no separate repository.
The shared climbing model is the **RockSuite Language** for describing climbing.

Rockingest owns the conversion of **Raw Facts** into that language and enforces
the complete delivery contract before anything enters its delivery queue. It
must never deliver Raw Facts. One climb is the unit of import. A named climb may
be imported with genuinely missing information; this does not permit unfinished
ingestion to be declared complete.

This is the agreed replacement contract. The existing fact-delivery,
Rockexplorer source-projection and separate topo pipelines remain the deployed
implementation until a versioned migration is implemented and verified.

## Official terminology

| Term | Meaning |
| --- | --- |
| Raw Facts | Source observations and assertions retained inside Rockingest: extracted text, names, grades, coordinates, relationships, photo associations and line observations. They may be structured, verified or human-approved and still be Raw Facts. |
| RockSuite Language | The shared vocabulary, entity definitions, attributes, relationships, uncertainty and validity rules used by all four applications. |
| RockSuite Records | Information assembled into the RockSuite Language, with explicit identities, resolved relationships, available attributes and justified omissions. |
| RockSuite Climb | One named climb expressed as RockSuite Records, with the supporting context required for its delivery. This is the import unit. |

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

- Exactly one identified, named RockSuite Climb is the import unit.
- Every included sector supports a climb; every included area has a sector;
  every included region has an area with that sector and climb beneath it.
- Only the required, connected context for the climb is emitted. Parent-only
  deliveries, disconnected ancestors and empty source containers are forbidden.
- References are resolved, available photos and lines are correctly associated,
  and estimates and genuine omissions have an evidence-backed basis.
- Unfinished or failed capture, extraction, reconciliation, review or media work
  cannot become an omission or a delivery-ready climb.
- The delivery queue and serializer accept the versioned RockSuite Climb
  contract exclusively. No Raw Fact payload, compatibility path or error fallback
  may bypass assembly and validation.

If the sector is genuinely unknown, the named climb may explicitly carry that
omission. It must not carry a newly created area without a sector. Source hints
that cannot yet form valid context remain Raw Facts within Rockingest.
Rockingest also owns the coherent withdrawal or replacement of source context
when it revises its delivered climbs; it must not create unsupported containers
and expect Rockexplorer to tidy them later. Independent records and human work
remain protected.

Source citations, source asset references, hashes and review receipts may
accompany a RockSuite Climb as provenance. They do not constitute a Raw Fact
delivery or ask the receiver to interpret source material. Raw Fact rows and
their processing queues remain internal to Rockingest.

## A climb

At minimum, a climb is a **named climbing problem**. Its name must identify the
climb; a placeholder invented solely to satisfy validation is not evidence of a
named climb. A boulder, cliff, sector, raw fact or photograph alone is not a climb.

A complete climb has all of the following:

- A name.
- A photograph of the rock on which the climb occurs.
- The climb's drawn line on that photograph.
- A precise or estimated location, with its uncertainty retained.
- A parent sector, grandparent area and great-grandparent region.

The organisational relationship is `climb -> sector -> area -> region`.
The physical rock can be associated with the climb and its photograph; it does
not add an organisational generation between climb and sector in this definition.
Existing boulder, cliff, route and pitch information and identities must survive
the eventual model migration.

Completeness does not require a grade or every possible characteristic. A
complete climb can receive further descriptions, grades, disciplines, access
information, photographs, lines and other characteristics through later revisions.
An estimate is a supported estimate with an identified basis, not an invented
coordinate. The line must refer to the exact photograph on which it was drawn.

## Genuine incompleteness and unfinished work

Each missing completeness element must distinguish **source information that is
genuinely unavailable** from **work that the system still owes**.

| Condition | Delivery treatment |
| --- | --- |
| Relevant evidence has been processed and genuinely does not supply an element | A named climb may be imported. Show the missing element, reason, source/version and evidence or assessment that establishes the omission. |
| Relevant capture, extraction, reconciliation, review or media processing is unfinished | Keep that climb's import pending. Do not label the information absent. |
| A technical step failed | Keep the failure and recovery work visible. Do not turn a failure into permission for an incomplete import. |
| Evidence conflicts or remains unreadable | Keep the unresolved issue explicit. Delivery needs an evidence-backed determination that the information is genuinely unavailable; elapsed time or exhausted retries alone do not establish that. |

Readiness is scoped to the climb and its dependencies. Unrelated unsettled
branches must not stop a ready climb. Optional enrichment can continue after
delivery; its outstanding work remains tracked and is not reported as completed
ingestion. Information found later updates the existing climb.

Missing ancestry or location must remain explicitly unknown when it is genuinely
unavailable. Rockingest must not fabricate parents, coordinates, photographs or
lines to meet the completeness definition. Both applications must make imported
incomplete climbs discoverable and show what is missing.

## One import

One accepted import delivers **one identified climb**, accompanied by the known
information required to represent it:

- Its name and available characterisers.
- Its known sector, area and region, or explicit genuine omissions.
- Its rock association, photograph, line and location when available.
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

## Reporting and migration

Report imported climbs, distinguishing complete and genuinely incomplete climbs.
Keep pending and failed deliveries separate. Facts, sectors, rocks, photographs,
topo packages and HTTP batches can have operational counters, but none is an
import count. A name-only climb accepted under this contract counts as one
incomplete import, with its genuine omissions visible.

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
