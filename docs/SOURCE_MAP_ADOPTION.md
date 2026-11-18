# Reviewed map evidence adoption

## Automatic original-map inventories

The normal source pipeline uses `source_map_figures` (`source-map-inventory-v2`)
to inventory original map pages and their neighbours before choosing a place's
media. Marker ancestry does not establish map ownership, and marker extents do
not establish figure bounds. The reader identifies the actual area or sector,
the complete drawing (including access insets), visible printed page labels and
any continuous facing-page drawing. Unknown printed numbers are explicitly
labelled as PDF indexes. A continuation does not need extracted markers.

The ordinary inference queue admits one inventory per source at a time and
reuses complete neighbouring-page coverage. These media rereads use only the
fallback tier already present in saved processing settings; each native attempt
pins that configured account, model, settings revision and original image
hashes through `bounded-provider-call-v1`. The saved time limit and native
client's 24-turn ceiling apply. The scoped output request is 8192 tokens;
Grok's native CLI does not expose a total token cap, and its reported usage also
includes reasoning and repeated tool turns. Workflow capacity waits cannot
create another paid attempt. An exhausted or incomplete three-page read automatically gets up
to two narrower adjacent-pair questions. If those cannot establish the map, the
failure and uncertainty remain visible for source review; no partial set is sent.
No global provider assignment, source publication policy or fact approval is
changed by this stage.

New and existing sources enter this stage automatically. Publication waits for
complete coverage of all discovered map pages. Failed or uncertain inventories
preserve existing sets. Accepted figures are deduplicated, joined in source
order at the same physical scale, and sent through the existing source-map
replacement contract after checking that the place has an approved current
fact. The contract's three-map limit applies to complete figures, after joining,
never to candidate page halves. Plan fingerprints include the recipe, original
images, map classification, place hierarchy, bindings, approvals and inventory
receipts. Failed renders do not acknowledge their inputs and are retried by
normal upkeep.

When a page contains one map figure, display the entire original page: approximate
model bounds must not clip labels, scale bars or access insets. Keep figure crops
only when a page has multiple distinct maps. Consecutive even/odd printed facing
pages with one map each and identical owners are presented together as
`FACING_PAGES`, even if the reader describes separate drawings. This reproduces
the book layout without asserting geographical continuity. Proven continuous
drawings retain their `SPLIT` evidence; neither path stretches or warps originals.

This automatic path preserves an explicitly adopted subject's entire set and
continues to validate its original adoption context. The operator workflow
below remains the authority for its reviewed successors.

## Scoped adoption tool

`rockingest_engine.source_map_adoption` is an operator-only, scoped media tool.
It consumes an immutable `source.evidence_review.completed` receipt and uses the
existing spread decision, renderer and `/v2/catalog/source-maps` intake. It does
not create inference units, change facts or position tokens, enable reading
gates, change source publication settings, or deliver other waiting sets.

A completed model reading is still candidate evidence. The operator must review
the original pixels independently and approve the exact rendered plan before
adoption. Classification confidence does not grant publication or fact approval.
There is no public adoption endpoint and no new human approval identity.

## Owner preflight boundary

The trusted outer runner obtains a fresh indexed **READ ONLY** owner snapshot:
both `climbing_ingest:<sourceId>:<subjectId>` and legacy `<sourceId>:<subjectId>`
aliases, then the exact canonical record. The receipt protocol is
`source-map-owner-preflight-v1`, with `observedAt`, `aliases`, and `records`.
Each record supplies `id`, `revision`, `kind`, `visibility`, `sources`,
`stateSha256`, and `correctionsCanonicalSha256`. The last two fields bind the full
record state and canonical corrections captured by that runner.

The engine validates the receipt, including its maximum 60-second age and exact
source identity; it does **not** perform a live owner query. The runner must
refresh this snapshot immediately before delivery and verify the exact owner
state afterward. Existing intake replay guarantees apply, but the intake has no
atomic owner-revision precondition. A changed alias or canonical owner must fail
the operation instead of retargeting it.

## Operations

Run the module only inside the governed operator container. Every invocation
requires `--input`, `--owner-proof`, and the raw file hash
`--expected-owner-proof-sha256`. Keep proof files private. Plan hashes are SHA-256
of canonical JSON, which the preview CLI writes without a trailing newline.

1. `preview --staging <task-directory>` accepts only `protocol`, `adoptionId`,
   `evidenceJobId`, and explicit `coveredMapIds`. It starts a READ ONLY database
   transaction, rechecks the immutable originals and native locator contexts,
   and writes `plan.json` and review JPEGs only to that task staging directory.
   It never writes evidence blobs, audit rows or source media rows. The current
   target set must already be delivered. Covered halves must belong to this
   exact subject and accepted figure. Omitted maps and their images are retained
   verbatim. The plan also binds the current PDF original, title, source policy,
   full base set, engine implementation, evidence receipt, and owner snapshot.
2. After independent acceptance, `adopt --staging <same-directory>
   --expected-plan-sha256 <hash>` takes the exact plan as input. It validates all
   preconditions again and checks the staged image bytes. It writes at most one
   complete replacement set, the immutable plan, and an adoption audit receipt.
   It does not send anything. Repeating the same current plan returns its prior
   receipt before blob, revision or audit writes.
3. `deliver --expected-plan-sha256 <hash>` takes the adopted plan plus a newly
   obtained owner proof. It sends only that exact current set, rechecks proof
   freshness after constructing the image payload, and records the intake
   receipt. A version-scoped session lock serializes it with adoption and normal
   map maintenance without holding a database transaction over HTTP. Already
   delivered exact sets return before network or audit writes. Transport failure
   does not create a success receipt or launch an automatic retry.
4. A separately reviewed successor may change unrelated figures in the same complete set.
   All revisions in an adopted subject's lineage remain excluded from the global
   sender. Use `preview-delivery --staging <task-directory>
   --expected-plan-sha256 <original-adoption-plan-hash>` with the original stored
   adoption plan to review the current successor. This READ ONLY operation does
   not render or write blobs. Its `delivery-plan.json` binds the exact full set,
   images, revision, fresh owner proof, original immutable plan hash, and every
   constituent adoption for this subject. It rejects missing adopted figures,
   reintroduced covered halves, changed original contexts and identity retargets.
   Review that plan, then pass it to `deliver` with its own expected hash and a
   freshly obtained matching owner proof. Repeating a delivered successor returns
   that successor's receipt without another send or write.

Source holds, replaced originals, changed locator contexts or conflicting
adoptions fail closed. Normal planning reads durable adoption receipts keyed by
native source/subject/page/crop/original context, rather than output map IDs. A
stale context preserves existing artifacts; it does not silently reinterpret or
remove them. This tool does not provide a broad queue unhold or an override for
stale evidence. Refreshing such evidence requires another explicitly reviewed
implementation or operation.

Retain approved plans, evidence receipts and deployment artifacts. Remove only
exact task staging and test resources when their review or recovery purpose has
ended; never remove immutable evidence by inferred ownership.

## Moving an accepted legacy spread into the shared map contract

Use `python -m rockingest_engine.guide_access_rollout --version VERSION --reviewed-maps SOURCE_SUBJECT --owner-proof PROOF.json` with the existing fresh, scoped owner proof. The preview lists the retained set, owner, edition and verified replacement drawings. Every protected page must be covered by the complete current inventory. Apply the exact reviewed result by repeating the command with `--apply PREVIEW_SHA256`. The new set goes through normal climb assembly, catalog asset verification and owner acceptance. Prior sets and their adoption receipts remain available for audit.
