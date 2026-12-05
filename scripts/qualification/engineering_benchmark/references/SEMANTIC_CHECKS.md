# Independent case semantics (checker only)

The original six blind historical problems require the normal independent full
three-original paired replay gate **and** a case-specific semantic receipt. The
latter does not replace any ordinary or all-sector check. It cannot grant
promotion, qualify a source-only projection as a delivery, or mark an old receipt
as current. Missing evidence is inconclusive, rejected evidence is rejected;
only both complete independent gates passing can qualify. Do not mount this
directory, the frozen case/check manifests, reference artifacts or semantic
receipts in an actor process or its diagnostic context.

`semantic_checks.py` reads the unchanged frozen check/case declarations in this
trusted checkout. Every retained expectation/reference is separately byte-pinned
by the independent operator. The same full-replay manifest supplies source,
edition, original, commit/tree/run, ledger, authenticated receiver and receipt
artifacts for both sides. Supplemental observations must be captured under the
same current private run before teardown. They are **not** supplied by a model,
and cannot be created by resaving historical artifacts under fresh metadata.

## Pinned invocation

Use the separately installed, unmodified full-replay gate and the independently
authorized artifact root. The request and trust below are the exact generic
gate inputs. Copy the immutable frozen check and each named source reference to
a non-group/world-writable path in the independent artifact root. A path/sha
descriptor is `{"path":"absolute-or-root-relative","sha256":"..."}`.
The pin contract is

```json
{
  "expectation":{"path":"frozen-check.json","sha256":"..."},
  "references":{"exactExpectedEvidenceRole":{"path":"actual-reference.json","sha256":"..."}},
  "historicalInputs":{},
  "sides":{"baseline":null,"candidate":null},
  "originalPhotos":{},
  "report":null
}
```

The references must exactly cover `expectedEvidence` in the frozen check.
Catalog additionally requires `retained_historical_observation_and_existing_receiver_media`
and approach requires all three `retained_original_sealed_delivery_gzip`,
`retained_historical_refusal_issued_proofs_and_outbox`,
`retained_issued_navigation_evidence_gzip` held-evidence descriptors. Those roles
belong under historicalInputs and are checker-only. Other historicalInputs are
empty. Original photo mapping keys are original body SHA-256, each equal to
its descriptor's hash; historical sheet and legend require the original body.

```sh
python scripts/qualification/engineering_benchmark/references/semantic_checks.py \
  --case CASE --artifact-root ROOT \
  --request REQUEST --request-sha256 REQUEST_SHA \
  --trust TRUST --trust-sha256 TRUST_SHA \
  --pin PIN --pin-sha256 PIN_SHA \
  --gate /independent/engineering_gate.py --gate-sha256 GATE_SHA \
  > semantic-report.json
```

Exit 0 is only the case predicate pass; exit 2 is rejection or incomplete case
proof. The stock generic gate still must pass independently. To include the
report in independent scoreboard authority, pin its exact bytes in
`semantic.report` in the case authority and hash that updated authority.
The scoreboard must recompute via
`evaluate(case, request, trust, trust_path.parent, semantic, artifact_root, gate)`
and compare the parsed result with the pinned report, not merely check a claimed
status. The declaration and full manifest canonical digests and every witness
SHA are part of the report.

## Supplemental side observations

Each non-null `sides.baseline/candidate` descriptor points to a JSON object with
exact keys `contract`, `bind`, `artifacts`. Contract is
`rockingest.engineering-benchmark-case-side.v1`. Its exact bind has:
`case, side, sourceId, editionId, originalSha256, commit, tree, runId,
ledgerSha256, ownerSha256, receiptsSha256, replaySha256`. Those must exactly equal
the independently sealed complete original's side under the existing trust manifest.
Artifacts is an exact role→descriptor mapping. JSON artifacts are capped and
read-only; no path guesses, arbitrary roles, or implicit stale data. This is
an operator interface, not an actor capability.

Roles:
* `wires`: full receiver-acknowledged current ordinary producer envelopes with
  `payload,payload_sha256,receipt` (not reconstructed DTOs).
* `facts`: `{sourceId,editionId,approvedRevisionIds,facts:[...]}`, the actual
  currently approved ordinary source fact/revision rows, canonical fact body,
  decision, and edition-specific citation (not only renderer field summaries).
* `capability`: actual authenticated negotiated GET `{status,body}`.
* `dependencies`: actual seven-item approved dependency census; fields
  `settled,pending,contextSourceSubjectIds,contextBindings`; each binding includes
  `recordId,sourceSubjectId,kind`, independently matched to current owner aliases.
* `duplicate`: `{before,after,currentReceiptsSha256}`; before and after are
  descriptors for actual immutable receipt history from ordinary exact replay.
* `catalogFrames`: list of current ordinary scoped frame records with
  `slot,originalSha256,sourceId,editionId,sourceArchiveSha256,projectedSha256,
  pageId,sourceUrl,assetId,crop,httpStatus,raw,staged,served,receipt,registration`.
  Crop is null. The last five are descriptors for exact bytes and ordinary
  Catalog receipt/registration JSON. HTTP status is the real authorized body
  request; current gallery frame is crosschecked in ledger occurrence.
  `catalogMapping` additionally includes current rows with
  `pendingFrameBindings` if ordinary ledger summary does not expose it.
* `optical`: ordinary raw `archiveSha256,pages,inventory,holds` with native pixel
  boxes and panel→number→row bindings; enough to independently compare every
  measured and unmeasured placement. No model-inferred trace or acceptance.
* `publicReads`: authenticated normal Catalog and RockDev application detail
  GETs by actual current climbId. The public mark is checked independently in
  both applications.
* `attemptedWires`: raw ordinary attempted producer outbox with failed owner
  code and no receipt (approach baseline).
* `navigation`: actual raw ordinary emitted payload plus `payloadSha256`,
  source/graph-bound `issuedProofs` and independently reopened official
  `ownerAudit` with payload+issued proof hash, official package and owner commit,
  per-segment `{id,proofSha256,accepted}`, acceptance, proofCount, and actual
  omitted required gap negative `{accepted:false,reason:"geometry_mismatch",
  segmentId}`. A compiler-only success is not an owner delivery.

## Actual controls and remaining witnesses

The independent known historical checks are not merely a generic hold cleared.

- Source number: all five real after-cut raw wires have honest named-route
  labels, exact pending frame scope; a wrong public display label is rejected.
  The separately recovered native candidate has one genuine stock failure.
- Grade: 33/34 actual external revisions contain the desired FRENCH literal;
  one has no receipt, and all 33 change the separate location-hint evidence
  list. Grade-only success is measured separately from the frozen unchanged
  field obligation. It is not a full case success.
- Legend: actual #13 source-local legend, marked physical relation and both
  application detail responses agree. The complete fresh case still needs
  the actual independent row-specific optical and approved relation material
  for #14/#15, and retained unlisted controls.
- Historical sheet: all 23 original crop hashes reopen; baseline 2, external
  partial candidate 7, genuine first-round internal candidate 2. Holding
  remaining and unmeasured views is mandatory; a raw glyph without bound
  route does not count.
- Catalog: three authentic raw/staged bodies exactly reproduce the independently
  frozen JPEG and Catalog receipt fields. Reconstruction proves the byte
  recipe, not new HTTP/owner status. Fresh authenticated Catalog receipt/body
  and current ordinary occurrence/registration/target mapping are required.
- Approach: ten unchanged geometric segments can reproduce the expected gap
  comparison shape offline, and an omitted required gap is rejected. This is
  not new owner acceptance. Require actual before refusal, current owner
  delivery and independently checked issuer/owner proof and negative control.

Run independent controls from the trusted checkout, optionally adding actual
retained artifacts (never visible to native):

```sh
PYTHONDONTWRITEBYTECODE=1 ROCKINGEST_BENCHMARK_ACTUAL_ROOT=/private/retained \
 python scripts/qualification/engineering_benchmark/references/test_semantic_checks.py -v
```
