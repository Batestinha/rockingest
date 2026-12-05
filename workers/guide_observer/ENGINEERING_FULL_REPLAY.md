# Independent all-three replay preparation and receipt collection

The expanded checker requires six genuine isolated execution/receiver identities:
baseline and candidate for each immutable source original. Neither a historical
completed guide, a single-sector optical measurement, nor the existing stack
smoke test's deterministic receiver fixtures are a substitute. A fresh release
qualification still requires three separate ordinary intake runs; this procedure
is a paired checker replay, not that release claim.

Run only as the independent checker, never as the native engineer. Do not mount
the independent artifact directory, checked reference, candidate evaluation, or
operator credentials into candidate code/native actor. Use private production-shaped
qualification peers and the stock host pressure guard.

## 1. Seal each original before the reader runs

Prepare the private importer, authentic private owner/receiver and media store
using the existing guarded qualification operator. Keep the source worker stopped
and the ordinary pause set throughout admission and physical checkpoint creation.
Use the complete genuine original, not a smaller gallery subset. For a needed typed
companion, register through ordinary ingress and retain its exact identity in the
checkpoint. If that requires source-reader work before registration, this exact
pre-reader admission procedure is insufficient for that case; do not manufacture
registry rows, or relabel a post-read state.

Example, repeated for each distinct new private source:

    export ENGINE_DATABASE_URL_FILE=/run/private-checker/engine-read-dsn
    PYTHONPATH="$R/engine:$R/workers/ingestion/src:$R/workers/web_capture/src:$R/workers/guide_observer/src" \
    python "$R/workers/guide_observer/engineering_replay_admission.py" capture-upload \
      --root "$ARTIFACTS" --original "$SOURCE" --original-sha256 "$SHA" \
      --actor "$PRIVATE_FIXTURE_ACTOR" --engine-origin "$PRIVATE_ENGINE" \
      --engine-token-file /run/private-checker/intake-token \
      --owner-origin "$PRIVATE_OWNER_NAMESPACE" \
      --owner-token-file /run/private-checker/owner-read-token \
      --owner-database-url-file /run/private-checker/owner-read-dsn \
      --confirm-private-qualification workers-stopped-and-paused

Normal POST /uploads, PUT /uploads/{id}/chunks/{offset}, POST /uploads/{id}/complete:
digest original and each chunk; verify committed offset and exact final response
bytes; read actual source/edition via scoped SQL. Refuse existing derived facts,
inventories, outbox, source-section pointers, assemblies, pages, owner receipts,
any reader attempts or non-ready jobs. Verify the existing qualification and
pause state; acquire the normal reader advisory lock during admission. After
release of that lock, keep source worker stopped and pause set. Authenticated
owner assembly-snapshot must have empty heads and records. Do not blindly retry
after failed upload/census: retain actual partial receipt and inspect.

With peers still quiesced, use the stock private state preservation operator
to take physical producer/receiver/storage snapshots, retaining the exact
immutable manifests and copy/restore evidence. For each, record a separate
checker-owned wrapper:

    {"contract":"rockingest.independent-quiesced-snapshot.v1",
     "component":"producer|receiver|storage",
     "bind":{"sourceId":"actual UUID","editionId":"actual UUID","originalSha256":"..."},
     "zeroCensusSha256":"exact returned census digest","quiesced":true,
     "snapshotId":"actual private immutable recovery identity",
     "stateManifest":{"path":"exact-state-manifest.json","sha256":"..."},
     "stateManifestSha256":"the exact same state manifest digest"}

Then seal the actual admission:

    python "$R/workers/guide_observer/engineering_replay_admission.py" checkpoint \
      --root "$ARTIFACTS" --zero-census "$CENSUS" \
      --producer-snapshot-manifest "$PRODUCER" \
      --receiver-snapshot-manifest "$RECEIVER" \
      --storage-snapshot-manifest "$STORAGE"

Collect the three returned JSON objects into checker-owned admissions array.
Relative descriptors are content-addressed under protected checker root.
The collector verifies manifest bytes; it cannot itself establish remote
quiescence or physical backup restorability. The independent private runner
must observe/record both.

## 2. Plan and independently execute

The checker roster JSON is the normal gate trust manifest *without* baseline
or candidate result fields: contract, checkerId, runnerId, reference (pinned
descriptor), qualificationProfile ordinary-three-source-replay-v1,
fullSourceRoster (exact original/source/edition/format/scopes for all three),
sectors (all independently registered section descriptors with their frozen
independent inventories). Include all sections, including unmeasured siblings.
Source/edition IDs come from these ordinary admissions, not old output.
Candidate handoff is the actual durable coordinator event.

    python "$R/workers/guide_observer/engineering_full_replay.py" prepare \
      --root "$ARTIFACTS" --git-dir "$CHECKER_GIT" --handoff "$HANDOFF" \
      --roster "$ROSTER" --admissions "$ADMISSIONS"

The six planned cases bind distinct exact commits/trees and original scope.
For each case the stock private stack operator restores a separate copy
of its checked pre-reader checkpoint, verifies restored producer/receiver/
storage manifests and the zero counts, and runs exact candidate tree in a
separately named private process/receiver/storage. Run normal reader,
assembly/delivery and normal authenticated readback for the whole source.
Measure all sections against the independent oracle outside candidate
execution. Retain interrupted runs as incomplete. No protected references
or expected results are given to the candidate.

For each case return a checker-owned JSON artifact:
    {contract:"rockingest.independent-three-source-run.v1",caseId,runnerId,
     startedAt,finishedAt,fork,intake,readback,ledger,owner,receipts,checks}
All artifact values except IDs/dates are relative path+SHA descriptors.
The dates denote actual execution interval. Every fork/intake/readback
matches engineering_gate.full_replay_binding; see that function for schemas.
The edition-wide ledger/owner/receipts are the ordinary full-source
projections. Each checks[scopeId] is existing independently measured gate
checks, bind containing exact scope/section/source/edition/original/commit/
tree/checker/runner/reference and ledger/owner/receipts digests. Only the
replaySha256 is attached during sealing.

## 3. Seal the existing checker pipeline

Prepare array of six {caseId,result:{path,sha256}} artifacts, all protected.

    python "$R/workers/guide_observer/engineering_full_replay.py" seal \
      --root "$ARTIFACTS" --git-dir "$CHECKER_GIT" --handoff "$HANDOFF" \
      --roster "$ROSTER" --admissions "$ADMISSIONS" --plan "$PLAN" \
      --results "$RESULTS" --pin-directory "$CHECKER_PINS"

The collector checks exact custody, distinct run/process/receiver IDs,
complete edition projections and independent checks, and writes normal
immutable jobId.json pin. It does not manufacture a verdict. Existing
independent service uses its matching full profile, reference and roster
and invokes normal gate, or manually use engineering_review.py with the
returned trust descriptor. Publication still requires existing fresh
recheck/authorization and must not occur while frozen.
