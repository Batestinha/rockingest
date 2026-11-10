# Reviewed map evidence adoption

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
4. Later maintenance may change unrelated figures in the same complete set.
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
