# Independent reader engineering gate

Run the checker from a pinned, independently controlled checkout. Give the
engineering job the request path and Git objects. Keep the executable, manifest,
manifest digest, frozen references, and retained runner evidence under the
independent operator's authority. The trust manifest and its artifacts live in
one checker-owned directory outside repository worktrees.

```sh
python3 -I /trusted/rockingest/workers/guide_observer/engineering_gate.py \
  --git-dir /trusted/rockingest/.git \
  --request /incoming/reader-change.json \
  --trust /checker/reader-run/manifest.json \
  --trust-sha256 "$CHECKER_MANIFEST_SHA256"
```

The CLI emits a JSON decision on stdout. Exit status 0 means the supplied
comparison passed. Status 1 reports a rejected change or conflicting evidence.
Status 2 reports inconclusive coverage. The gate uses Git object reads and
local evidence reads. Execution, PR creation, and promotion remain external.

## Engineering request

All manifests use the contract `rockingest.reader-engineering-gate.v1`.
The request contains full Git commit IDs in `baseline` and `candidate`,
`formats` (an array drawn from `numbered_pdf` and `website`), and
`affectedSectors` (the independent census IDs the reader can affect). The
`targets` array gives at least one exact hold selector in every affected
sector.

```json
{
  "scope": "sector-a",
  "row": ["Cited physical place", "4", null],
  "view": [6, null, null],
  "code": "pending_work:line"
}
```

A row selector contains the printed place, printed number, and the variant name
when the ledger marks it as a named variant. A view selector contains gallery
slot, PDF page, and panel ID. Use `null` for inapplicable positions. Set
`view` to `null` for a row hold, or set both `row` and `view` to `null`
for a sector hold. A selector must identify exactly one original hold.

## Checker manifest and runner artifacts

Use `{"path":"relative/file.json","sha256":"<exact file digest>"}` for
each artifact descriptor. The checker manifest contains `contract`,
`checkerId`, `runnerId`, one `reference` descriptor for the protected
independent reference or its immutable bundle, and `sectors`. An optional
`blockedLiteralSha256` array identifies protected Python literals by the
SHA-256 of their canonical JSON encoding.

Each sector declares `id`, `format`, `sourceId`, `editionId`,
`originalSha256`, `section`, and `inventory`. Its `baseline` and
`candidate` objects point to four artifacts each.

| Key | Retained input |
|---|---|
| `ledger` | Complete edition-wide ordinary import-progress export, containing all pages and section summaries |
| `owner` | Current Rockexplorer assembly snapshot with records, context and heads |
| `receipts` | Producer receipt history with inner owner acknowledgements |
| `checks` | Independent runner's per-climb, per-view and target checks |

The independent inventory contains `bind` with `scope`, `editionId`, and
`originalSha256`. Its `climbs` array gives each `row` selector,
`previouslyVerified` Boolean, and the complete `views` array for the row.
Each view specifies `view`, `originalSha256`, and `measured`. Use an empty
view array for a source-confirmed climb without a numbered appearance.

Declare every section in the edition in the independent sector census. Every
sector run for that edition must carry the same edition-wide accounting.
The gate compares the ordinary `unresolvedSourceReadings` count with the
enumerated `sections[].unresolved` items. Documentary holds and overview
placement counts are retained separately. A section-only ledger, a count
without its enumerated items, or inconsistent sector snapshots leaves the
comparison inconclusive. An older export with no scalar on either side can
use the complete independently scoped section lists.

On each side, `checks.bind` has the sector identity keys `scope`,
`sourceId`, `editionId`, `originalSha256`, and `section`, the trusted
`checkerId` and `runnerId`, the exact git `commit` and `tree`, and
`referenceSha256`, `ledgerSha256`, `ownerSha256` and `receiptsSha256`.
The check arrays are as follows.

- `climbs` contains `row`, `status`, `recordSha256`, `contextSha256`,
  `receiptPayloadSha256`, and `aspects` for any independently verified climb.
  The four aspects are `fields`, `context`, `photos`, and `lines`.
  The first two require `pass`. Photos and lines can use `verified_absence`
  with a current matching `omissions` check. The record digest
  covers the entire current owner record with its transport revision removed.
  The context digest covers the records indexed by the exact current owner
  head's context IDs with each record's transport revision removed.
- `views` contains `row`, `view`, `status` (`pass`, `blocked`, `fail`,
  or `unmeasured`), `originalSha256`, `traceRequirementId`, `trace`,
  `visibility`, `geometrySha256`, and `absenceSha256`. Use the real
  `source_appearance_trace` geometry digest, including on unmeasured
  verified reader traces. Set the absence digest to the canonical digest of
  `visibilityEvidence`, or to `null` when absent from the source ledger.
  Optional `points` must reproduce the geometry digest.
- `targets` contains the exact requested selector, `beforeSha256`,
  `afterSha256`, `status`, and an `evidence` descriptor on a positive
  independent check. The comparison prints the expected before and after
  bindings when the target proof is missing. These identify what the checker
  independently inspected. A disappearance of the producer's hold is
  insufficient evidence by itself.
- Optional `omissions` contains `row`, `element`, `subjectId`,
  `ownerOmissionSha256`, `receiptPayloadSha256`, `status`, and an
  `evidence` descriptor for a positive independent check. Use the exact
  canonical digest of the omission on the current accepted owner record,
  for the declared source edition and original. The evidence must support
  absence on that complete source for the specific subject and element.
  Supply a check for each explicit ledger omission, newly asserted owner
  omission from the edition, or climb aspect declared `verified_absence`.
  Unverified `entry.missing` elements remain holds, including when a
  structured `pendingWork` item is absent.

Canonical JSON uses UTF-8, direct Unicode, sorted keys, compact separators,
and no non-finite numbers. The optional `viewReviews` artifact contains a
`reviews` array with `scope`, `row`, `view`, `beforeSha256`,
`afterSha256`, `status`, and an `evidence` descriptor. A positive review
can explain a change to an unmeasured view when both observations exist.
Missing before or after observations remain inconclusive. The diff lists
changed, newly asserted, dropped, and unavailable unmeasured appearances
separately. Each changed view carries the full raw view fingerprint, its field
fingerprints, and the changed field names. Caption, printed number, legend,
crop and other metadata changes require the same exact independent review as
an unmeasured trace change.

The initial Git policy covers edits to existing named Python readers only.
Changes to tests, verifiers, rule or gate code, configuration, workflows,
references, file types and paths require a separate reviewed process.
Static checks reject recognizable embedded fixtures, protected literal
fingerprints and dynamic loading additions. Independent withheld tests and
inspection remain necessary to evaluate deceptive reader behavior.

### Standard-library regular-expression constructors

The `dynamic_reader_or_embedded_payload` rule continues to reject new
Python `compile`, executable/dynamic imports and unknown `.compile` calls.
The trusted verifier distinguishes a narrowly proved regular-expression
constructor: an unconditional single module-level `import re`, no alias,
shadow, mutation or indirect module/namespace access, and a direct
module-level assignment `re.compile(pattern)` with one literal string or
static interpolation of uniquely bound earlier literal pattern strings.
The verifier does not execute/import the reader or evaluate the regex.
Other literal, hard-coded reference, coordinate, path, tree and independent
semantic checks are unchanged. Aliased, scoped, rebound, unknown/dynamic
pattern or flag constructions remain conservative refusals. The automated
reader allowlist does not include this verifier or the recheck tool.

### Source-mapping and multifile candidates

The separately commissioned expanded native profile allows a small explicit
set of reader/photo/source-mapping production paths and known pure module
additions. Mixed Python files permit named function bodies only; all imports,
signatures, non-target code and verifier functions stay independently pinned.
The shared TypeScript assembler production extent excludes the separately
checked graph, receipt and delivery validators. New process/network/DB
authority, embedded answers, arbitrary file paths and verifier modifications
are refused; the candidate cannot change this policy.

The checker derives `ordinary-three-source-replay-v1` from the actual Git
diff (any multifile, new-file or broader mapping change), not from the
actor's target label. A fixed single detector-only website pair is insufficient.
The independent supervisor's full profile contains exactly
`profile, runnerId, fullSourceRoster`. Each independent roster member binds
`originalSha256,sourceId,editionId,format,scopes[]`, covering Baía, Espinhaço
and Ravina by immutable original digest. The runner independently executes
ordinary input and authenticated owner readback on both baseline and candidate
for all three. Per-scope independent check bindings include the execution
receipt SHA-256. The execution separately identifies source/edition/original,
commit/tree, full scope census, reference, actual ledger/owner/receipt digests
and counts, distinct run ID, times, and specifically retained ordinary
admission/readback HTTP witnesses. All source sections in each edition must
match the independent roster, not just the target. The checker keeps the
existing per-climb, view, omission, line, receipt, new-hold and unmeasured
view comparisons. Missing or crossed execution is not a pass.

The independent service accepts an externally run full profile only via its
checker-owned manifest and authenticated pin; the pair digest is a canonical
binding of the exact request baseline/candidate and all scope/side execution
digests. The ordinary single-scoped optical adapter refuses a broad diff.
The publisher independently revalidates the actual diff and requires exactly
six distinct, original/side-bound execution receipt hashes for a broad pass;
no actor-created receipt or single-scope replay can promote it. This
implementation does not itself run the three independent stacks or claim
their qualification.

A full replay compares two independently executed isolated forks of the
same authentic pre-reader ordinary admission for each original. Each
execution receipt references a common `admissionCheckpoint` and its own
`fork` artifact. Checkpoint binds source/edition/original, original intake
HTTP witness, checkpoint identity, producer/receiver/storage state digests
and zero derived source facts/inventories/owner receipts/source outbox.
The fork binds those same state digests, exact source and commit/tree,
distinct run/process/receiver identity, zero before-reader counts and
`isolated_pre_reader_checkpoint`. The original intake HTTP witness is
reopened, not re-labelled a fresh second upload. This comparison qualifies
reader candidate replay only; the separate frozen release still owes fresh
ordinary upload/URL qualification. All six independent execution/runtime
identities must differ and the two checkpoints per original must match.
The 64-total / 32-per-edition bound supports the authentic 21-section
Cabo census; omission or cross-identity remains a hold.
