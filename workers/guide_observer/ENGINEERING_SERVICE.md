# Reader engineering sidecar

Run the engineering coordinator as a separate user with access to the
observer's SQLite ledger and a private writable engineering state directory.
Grant the engineer access only to the exported work request and the scoped
evidence from that request. The engineer returns a JSON response and Git
objects from an isolated checkout. The coordinator's state and CLI, the
checker checkout and evidence, and any publisher credentials belong to their
respective trusted processes. A file passed to the coordinator is an input
document. Do not mount the coordinator state in an engineer's environment.

```sh
export PYTHONPATH=workers/guide_observer/src
python -B -m rockingest_guide_observer.engineering \
  --ledger /private/observer/holds.sqlite --state /private/engineering/work.sqlite \
  --enable --pause-file /private/engineering/pause watch
```

The coordinator uses a read-only connection to the API-derived observer
ledger. It has no provider, importer, owner or repository credential. The
observer must continue running independently. Bound a poll with `--once`,
`--batch` and `--poll-seconds`. Both `--enable` and a configured pause path are
required for mutating commands. Creating that file pauses new work. Use
`replay --after SEQUENCE --limit COUNT [--work-id ID]` with `--state` to read
the retained event stream in order. Continue from `nextAfter` while `more` is
true. Use `status` to count current work items and evidence groups by triage
and workflow state.

Each engineering item binds the observed hold to the exact source, edition,
original, sector and row or placement. The work ID and first-seen time survive
observer refreshes. The exported snapshot, evidence descriptors and original
age identify what was seen. The observer remains responsible for serving
evidence by hold and evidence ID with the current capability. A current
observed transport receipt is explicitly unreviewed. A hold disappearing from
the observer is recorded as no current observation.

Every current hold is accounted for. The coordinator uses the edition's
catalogued media type and source evidence to identify a gate-supported reader
format. Older ledgers can use unambiguous PDF page or captured DOM descriptors.
Known reader capabilities include physical context, line tracing, printed-route
attachment, grades and legends. Unknown hold kinds, unsupported formats,
missing evidence, and owner or review prerequisites remain visible in triage.
When multiple sector-level holds share the same gate selector, preserve every
witness and require an independent selector before claiming any of them.

### Final source trace versus earlier optical observations

The normal read feed can describe a disconnected numbered-marker observation as
`resolvedBy` (`rockingest.source-optical-hold-resolution.v1`). This is narrowly
a resolution of the earlier optical complaint, not a publication or independent
all-view check. It requires the same current source subject, edition, original
and numbered view; the exact verified trace requirement and its geometry and
original digests; a current approved, non-uncertain source topo-line revision;
a registered original frame; and the exact source numeral evidence for every
affected marker. The final trace must cover each independently verified numeral
within the existing 0.65-radius native-pixel distance. Marker identities must
also match within one native pixel, with their exact original-bound crop boxes.
The whole affected group is resolved or none of it is. Partial, variant,
competing, unknown, unmatched or legacy incomplete evidence stays open.

The additive signed item retains the original hold key, location, evidence
references and diagnostics. A new observer records the current resolution in
its permanent event stream (and the engineering stream if work already exists),
without resetting the original first-seen time. If the exact proof is no
longer available, the same hold reopens. A previous observer treats the
additive field conservatively as an ordinary open hold. There is no mutation
of the source inventory or approved facts, no owner delivery, and no change to
the independent appearance verifier or its reference coverage.

Offline regression on the retained ordinary 102-entry/210-appearance W
inventory (SHA `2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95`)
and its independently extracted, exact approved requirements/facts (SHA
`ba3f6c074a5a11bbcbe6ad36ee9a337a2618b48941d2dcd1da0a155665ce020c`) resolves
three earlier disconnected observations on one appearance. The actual original
is reopened and hashed. The other 209 appearances, all original hold keys and
all evidence descriptors are unchanged; the same row's other panorama retains
its holds because not every stored center matches the one-pixel identity bound,
and the historical sheet's unlocated glyph remains open. This is an offline
source/read-feed comparison, not an independent publication acceptance.

Run `claim --worker WORKER [--lease-seconds SECONDS]` with the same global
arguments to get one request, or `null` when no work is available. Repeating
the claim as that worker returns the same active offer. The earliest first-seen
time and work ID order competing items. An expired offer can be assigned again
with a new generation. A substantial change in evidence invalidates the offer.
An offer may include up to seven related items with the same reader capability,
source format and evidence anchor. Claim them under the same lease where
possible. Each row or placement still has its own ID and outcome history.

For `submit --response FILE`, copy `contract`, `workId`, `claimant`,
`generation` and `offerSha256` from the offer. Use `outcome: "no_code"` and
give a machine-readable `reason` if there is no reader change. The reason is
retained for review. For `outcome: "candidate"`, give `changes` in the exact
[independent gate declaration format](ENGINEERING_GATE.md) and an `affected`
array with one `{ "workId": "…", "scope": "…", "format": "…" }`
entry for each target, in target order. Use the independent checker's sector
IDs. For each target, the coordinator compares the row, view and hold code
with a current observer hold and binds the relevant work ID and original.
A submitted candidate is unreviewed. The response retains both commits, the
exact gate request digest, and the deterministic branch name. Related holds
included in a submission are linked to that candidate. Repeating the same
response returns the existing submission.

## Autonomous native consumer

Run the normal observer and engineering `watch` process. The optional native
consumer uses the same durable work state and holds one lease at a time. Use a
private bare Git repository preloaded with the exact base commit, without a
configured remote. Mount a pinned copy of `engineering_gate.py` and give the
consumer a checker-owned JSON scope projection. It is an array of objects
with `scope`, `sourceId`, `editionId`, `originalSha256`, `section` and `format`.
It supplies exact independent sector IDs without reference or answer files.
Publish updates by atomically replacing the scope projection. The consumer
reloads it while running and reopens prior scope blocks for new exact matches.
Run the consumer under a supervisor with a stable worker name and state path.

```sh
PYTHONPATH=workers/guide_observer/src python -B -m rockingest_guide_observer.engineering_consumer \
  --enable --engineer-pin /private/engineering/engineer.json \
  --pause-file /private/engineering/pause --worker reader-engineer \
  --state /private/engineering/work.sqlite --ledger /private/observer/holds.sqlite \
  --git-dir /private/engineering/staging.git --baseline "$BASELINE_COMMIT" \
  --gate /trusted/guide_observer/engineering_gate.py --gate-sha256 "$GATE_SHA256" \
  --scope-file /private/engineering/sector-ids.json \
  --broker-origin http://private-engineering-broker:4118 --broker-token-file /private/engineering/broker.token
```

For a named campaign, set the exact provider, model and native effort in the
operator-owned pin file and repeat that object as `engineer` in the private
broker configuration. For example, the named Sol engineer uses
`{"provider":"openai","model":"gpt-6.2-sol","effort":"high"}`.
Use `--generic-routing` and omit the broker's `engineer` field for work
that permits legacy generic routing. For an explicitly commissioned fallback
campaign, use `--policy-pin /private/engineering/parser-repair-policy.json`
instead of `--engineer-pin` or `--generic-routing`. Starting the consumer
requires an explicit choice of mode.

Run `python -B -m rockingest_engine.guide_engineering_broker` in the same
isolated native-client image used for guide proposals, with the observer
package on its import path. Set `GUIDE_ENGINEERING_BROKER_CONFIG_FILE` to a
private JSON file with these keys.

| Keys | Configuration |
|---|---|
| `tokenFile`, `pauseFile` | Separate private consumer-to-broker token and broker pause marker. |
| `feedOrigin`, `feedTokenFile` | The existing scoped, read-only observer origin and grant. |
| `state`, `commissionedFile`, `credentialDirectory` | A dedicated broker journal, approved native accounts and routing projection, and the isolated native credential mount. |
| `gateFile`, `gateSha256` | The trusted gate file shared with the consumer and its exact SHA-256. |
| `callSeconds`, `outputTokens`, `dailyAttempts` | Explicit per-call deadline, per-call output cap, and daily attempt cap. |
| `engineer` | The campaign's exact provider, model and native effort. |
| `policySha256` | The commissioned fallback campaign's exact `routing.tasks.parser_repair` policy digest. Mutually exclusive with `engineer`. |

Use the commissioned `routing.tasks.parser_repair` configuration. The broker
preserves the native proposal broker's OpenAI and Claude peer ordering for
generic use and puts Grok last among the admitted subscriptions. A named
campaign checks its pin on both ends before admitting a route. OpenAI
subscription routes must list the exact model and advertise the exact effort
in the account's authenticated catalog. If the campaign has no eligible route,
the supervisor reports `reader_engineering_pinned_engineer_unavailable` and
leaves the work queued. Requests and receipts retain the exact engineer and
route epoch. The broker rechecks the route around its read-only vision and
structured-output canary and before retaining a reader result. A changed
catalog or route generation requires a fresh canary.

Shared paid API budget reservation is unavailable to this adapter. The
provider sees only the allowlisted base readers, the target descriptions,
and bounded source readbacks. The broker reopens scoped originals before and
after inference. Raw prompts and evidence bytes live only for the request.

Generate the fallback campaign pin inside the trusted commissioning
environment from the existing policy projection. The command prints only the
pin, with no account contents or credential paths. Give the worker this JSON
and put the same `policySha256` in the private broker configuration.

```sh
python - /private/engineering/commissioned.json <<'PY'
import hashlib
import json
import sys

with open(sys.argv[1], encoding='utf-8') as stream:
    policy = json.load(stream)['routing']['tasks']['parser_repair']
encoded = json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
print(json.dumps({'policySha256': hashlib.sha256(encoded.encode()).hexdigest()}))
PY
```

In this mode the authenticated route status lists the admissible model,
connection and native settings for the pinned policy. It also reports
`apiAuthorization: "shared_budget_unavailable"`. Mount only the enabled
commissioned subscriptions that the campaign may use. Eligible OpenAI and
Claude subscriptions are peers, with Grok last. Each exact route needs its own
current engineering vision and structured-output canary. A definitively
failed canary or a journaled refusal before dispatch can move work to another
commissioned route. An uncertain invocation or interrupted reservation stops
the job and preserves its journal for review. An authenticated result carries
the actual route, attempt and canary identifiers through private staging.

To qualify fallback, keep the same scope, base readers and gate for both arms.
Check the authenticated routing status using the engineering broker token.
An exact unavailable pin should report zero routes. Under the policy pin,
an enabled alternative that has exact vision commissioning should appear in
the route list. Use a fresh private journal for the separate policy arm and
the normal consumer command above with `--policy-pin`. Inspect the broker's
canary and call journals and the consumer's `native_staged` event for matching
route, connection, settings, attempt and canary. Replaying a settled exact
request should leave the call count unchanged. A shared monthly budget and
an authenticated reservation and settlement path are prerequisites for future
API fallback. An API account listed by the policy does not supply that
authority to this isolated process.

An operator with Configure access can reopen the already connected subscription
under Settings, Accounts, Manage account, then select **Refresh
account**. The authenticated workspace request is
`POST /api/workspace/v1/agent-connections/{connection_id}/model-catalog/refresh`.
The existing subscription client performs a catalog read under the account
lock. Check the refreshed model list and advertised efforts before
commissioning the exact route. The refresh itself runs no model turn and
updates the account catalog without editing task routing.

The consumer accepts only unique, non-overlapping edits against the exact
base-file bytes and in-scope affected holds. It uses local Git plumbing and
the existing gate's static policy to stage a single private commit. It never
executes candidate code. Claim, preparation, result and staging identifiers
are durable. An interruption before native dispatch can resume the same
request. If an official client already reserved an inference and the output
was lost, the ledger records `native_attempt_unconfirmed` for review. Use
`replay` for retained outcomes, or `candidate WORK_ID` to export the exact
normalized handoff to the independent checker. Missing independent scope,
unavailable evidence and conclusive no-code outcomes are recorded on the
work item. A changed source evidence binding, pinned baseline, or admitted
native route can reopen the corresponding prerequisite block, with up to
three such recoveries per work item. Unchanged prerequisites produce no new
claims. Source transport deferrals release the affected lease so another
group can progress. Confirmed no-code readings and uncertain native attempts
remain in the ledger for review. Each recovery preserves the original age and
the previous outcome.

An uncertain dispatch is a terminal **technical hold**, not a confirmed
provider reply, no-code proof, or successful repair. The ordinary consumer
reports the reason and a persistent `uncertainNativeAlarm` in its supervised
status output while such held work remains current; `engineering status`
also reports the total, oldest original first-seen time and a bounded sample
of work IDs. The independent intake sweep clears the active alarm if the
source hold genuinely ceases to be current, but retains every attempt.
Unrelated eligible work continues. Do not resolve an uncertain request by
changing a route, deadline, evidence, contract or code version: no new native
dispatch is automatically admitted for that work.

New uncertain receipts include a bounded `uncertainCalls` projection of
the broker's same-job journal (the most recent 16, in insertion order).
Separate canary and reader attempt IDs, known provider/model/route, local
outcome, dispatch disposition, elapsed seconds and raw journal receipt
digests remain distinct from a successful provider receipt. A reservation
with missing durable response stays unknown; a cached canary belonging to
a different job is not represented as a new call. The newly recorded local
deadline is available on future failure receipts, never inferred for old
receipts. The consumer preserves these diagnostics in `native_uncertain`
history, but does not let them authorize a candidate. Old receipt bodies
are unchanged. To inspect an exact old terminal result, run within the
authorized private broker environment (not the importer or public gateway):

```
python -m rockingest_engine.guide_engineering_broker --inspect-uncertain REQUEST_KEY RECEIPT_SHA256
```

This is a bounded read-only journal operation against the existing
configuration, checking the exact original job receipt digest; it makes no
provider call, reserves no budget, and does not alter the old receipt.
A mismatched key/digest is refused. `agent_timeout` here identifies a local
native call deadline: the broker's `callSeconds` (15–300 seconds) is passed
to `AgentRequest.timeout_seconds`, which bounds the official subscription
client's monotonic pipe-drain and child process. This does not prove that
a provider did not execute the request. There is no authoritative
native-request lookup in this route.

For **distinct, not yet dispatched** work, an externally authorized policy
may choose a different deadline within the existing allowed range, or a
currently commissioned alternative model/effort/account with a valid
matching vision/structured canary. These options are not automatic retries
or entitlement to a larger budget. Set the consumer request timeout long
enough for the entire bounded broker operation (signed evidence reads,
route checks, possible canary and planned native calls, persistence and
reply); the existing worker lease requires a further margin of at least
60 seconds. For a campaign with multiple allowed pre-dispatch alternatives,
budget for all admitted canary attempts up to the existing route-try limit.
Do not take a lease that will expire while the permitted call may be active.
An indeterminate dispatch stops fallback even when the account is in
cooldown and another commissioned subscription is available.


New native work uses response contract `reader-edit-selectors-v2`. The
outer request/receipt ABI remains v1. The model receives exact choices for
work IDs, each target's own reopened evidence IDs, allowed reader paths and
their base digests, and the closed no-code vocabulary. A candidate has an
empty reason; a no-code answer has empty edit and target arrays. The dedicated
vision/structured canary exercises the typed selectors and authentic printed
digits, and cannot inherit the legacy schema's cached receipt. The broker
retains a closed `validation` code on a rejected structured response and its
native-response SHA-256, never raw invalid text. Consumer event replay includes
these safe diagnostics and the response contract.

An already-settled legacy `native_reader_edit_invalid` may be reconsidered
once on this contract upgrade. The normal consumer binds the earlier claim,
terminal result digest and request key, preserves the hold's age, and requires
the same reader baseline and currently scoped observation. The broker reopens
the identical source/evidence signatures and independently checks the original
settled native attempt and canary in its existing journal. It reserves that
predecessor to one new exact request, then requires the new canary before a
native read. Keep both journals; replacing them with empty state cannot prove
recovery. An unchanged or second invalid reading, genuine no-code, changed
evidence, missing original receipt, or uncertain dispatch does not authorize
another attempt. The independent checker and reader-only gate are unchanged.
Legacy exact request replays remain supported.

## Independent result and review branch

Import the reported commit into a checker-controlled Git object repository
without checking out or executing candidate code. Retain the output from
`submit` as `candidate.json`. The independent runner owns the protected
manifest and the separate work that produces the before and after evidence.
Run the trusted wrapper from the independently pinned checkout.

```sh
python3 -I -B /trusted/guide_observer/engineering_review.py \
  --git-dir /checker/reader.git --baseline "$BASELINE_COMMIT" \
  --candidate-file /incoming/candidate.json \
  --trust /checker/manifest/trust.json --trust-sha256 "$CHECKER_MANIFEST_SHA256" \
  --review-directory /checker/results
```

The wrapper requires one commit directly on the pinned baseline and matches
each declared source, edition, original, sector and format with the separate
census. The existing gate remains responsible for the reader path policy and
the independent regression checks. Each result gets an immutable review ID
binding the submission, exact gate request, manifest and gate output. Preserve
inconclusive and rejected receipts as well as passes. Give the engineer no
write access to the manifest, checkout or receipts. Expose checker results to
the publisher through a group-readable directory owned by the checker UID.

The optional publisher is a separate trusted process. Its API token is scoped
to creating review pull requests on the one configured repository. Supply a
dedicated Git credential helper authorized for the isolated branch namespace.
Ensure branch protection reserves the base and the reader engineering
namespace for the intended identities. Put its state and lock in a stable
private directory shared by all retries of that publisher. It requires the
same explicit enable and pause switch as the coordinator.

```sh
python3 -I -B /trusted/guide_observer/engineering_publish.py \
  --enable --pause-file /publisher/pause --state-directory /publisher/state \
  --review-directory /checker/results --review-id "$REVIEW_ID" \
  --checker-id "$CHECKER_ID" --reviewer-uid "$CHECKER_UID" \
  --git-dir /publisher/reader.git --baseline "$BASELINE_COMMIT" \
  --git-config /publisher/gitconfig --git-remote "https://github.com/$REPOSITORY.git" \
  --base-branch "$REVIEW_BASE_BRANCH" --api-origin https://api.github.com \
  --repository "$REPOSITORY" --api-token-file /publisher/token
```

Only a `passed` receipt owned by the configured checker can publish. The
publisher verifies both Git trees and the reader-only diff, then uses a
create-only push to the deterministic review branch on the pinned base. It
looks for an existing pull request across all states before creating a draft.
The local journal records the intent before that outbound call. If its reply
is lost, the next call first reconciles open and closed pull requests by exact
head, base and candidate. After two minutes, an authoritative empty lookup
permits retry of the identical request. This recovers a publisher that stopped
after it recorded intent and before it sent the request. Retry up to three
times total, reconcile conflicts by the same exact lookup, and send unresolved
cases for review. For isolated tests use an absolute path to a private bare
remote and an unauthenticated GitHub-shaped peer on `http://127.0.0.1:PORT`.

Keep promotion disabled throughout qualification. This workflow ends with an
independently reviewed candidate and a draft pull request.

## Continuous independent handoff

Start the supervisor from a pinned checker checkout in an independently
controlled runtime. It reads candidate events and private staging objects
through read-only mounts. Give it its own writable bare checker object
repository, preloaded with the exact base commit. It reconstructs the candidate
from reader blobs, checks the exact tree and single parent, and retains the
private ref under `refs/reader-checker/`. No staging Git hooks or transport
are needed. The engineer never supplies a command or an evidence path.

```sh
python3 -I -B /trusted/guide_observer/engineering_review_service.py review \
  --enable --config /checker/review-service.json
```

The operator-owned configuration uses contract
`rockingest.reader-engineering-supervisor.v1` and these keys.

| Keys | Configuration |
|---|---|
| `stateDirectory`, `reviewDirectory` | Private supervisor journal and immutable gate results. |
| `coordinatorState`, `stagingGit`, `checkerGit` | Read-only coordinator SQLite, read-only staging bare Git, and checker-owned bare Git. Honor SQLite WAL consistency when granting read access. |
| `baseline`, `checkerId` | Full baseline commit ID and independent checker identity. |
| `control` | Shared supervisor control directory with `activity.lock` and a `pause` marker. Its shared lock covers each complete measurement, gate, or publish turn. |
| `pinDirectory`, `artifactDirectory`, `artifactUid` | Read-only independent pins and gate artifacts, owned by the configured artifact producer. |
| `qualification` | An independently approved fixed measurement profile as described below. |

The profile `frozen_website_sector` takes `scope` with the exact gate scope
`id`, `sourceId`, `editionId`, `originalSha256` and `section`. `archive` and
`fonts` each contain an absolute `path` and a `sha256` pin. The archive pin
identifies the frozen website archive and equals the scope original
digest. The font pin is the SHA-256 of canonical JSON for the ordered
`[filename, SHA-256]` entries in `engineering_website_pair.GLYPHS`.
`sitePackages` points at the release-managed read-only native Python packages
compatible with the sandbox's `/usr/bin/python3`. Set `runnerId` to the
independent runner identity and `seconds` to the timeout for each side.

The operator supplies `sourceManifest` with an absolute `path` and a `sha256`
pin. The manifest uses contract `rockingest.reader-engineering-website-source.v1`
and the same `scope`. Its `primaryUrl`, `archiveManifestSha256`, and `documents`
bind the exact archived sector, internal ZIP manifest, and each archived
language page. Each document specifies `url`, `inventorySha256` and
`tableRows`. Its `slots` lists every published gallery placement by `slot`,
`slug` and `assetUrl`. Record the retained `originalUrl` and `originalSha256`
for every available image. Use `null` for both fields at an unavailable
placement. Keep physical slot numbers in a sparse capture and preserve the
exact placed URL and the captured rendition URL separately. The legacy
`ravina_frozen_website` profile still accepts its original configuration.

Each side runs the existing frozen catalogue and photo readers in a separate
Bubblewrap namespace with the same runtime and archive. The adapter retains
each row, its source appearances and observed holds, including the ordinary
printed-key associations. It reports measured and unmeasured placements and
the observations at each declared target for both commits. Its raw records
leave outputs such as full trace verification, cleaned image preparation and
owner publication to their independent checks. The namespace receives only
the selected source and reader runtime. A PDF candidate or an unregistered
sector stays in an explicit prerequisite hold.

The paired record lives in `stateDirectory/paired/JOB_ID.json` and contains the
exact commits, trees, gate request, work ID and original digests. An independent checker can
produce the existing gate's complete edition accounting, owner receipts,
checks and view inspections, using that paired record as part of its input.
The gate still requires the separate verification of affected holds and
unmeasured views. A raw reading is retained evidence for that work.

The independent release process publishes `pinDirectory/JOB_ID.json` with
contract `rockingest.reader-engineering-independent-pin.v1`, `jobId`,
`pairSha256`, `baseline`, `candidate`, `gateRequestSha256` and `trust`.
`trust` is the exact manifest descriptor with a `path` relative to
`artifactDirectory` and `sha256`. Every referenced artifact must be
independently available and hash-valid before an immutable gate result is
issued. A later manifest pin can revisit inconclusive coverage while retaining
the first result. Polling backs off while prerequisites are missing. Use
`status --config … --after SEQUENCE` to replay decisions in bounded order.

Run the optional publisher as a separate supervisor with its own
configuration and credential mount. Its config uses the same contract with
`stateDirectory`, `control`, `reviewDirectory`, `checkerId`, `baseline`,
`reviewState` (the read-only `review-supervisor.sqlite`), `reviewerUid`,
`gitDir`, `gitRemote`, `gitConfig`, `baseBranch`, `apiOrigin`, `repository`
and `apiTokenFile`. Start it explicitly with `publish --enable --config …`.
It processes only a passed checker receipt through `engineering_publish.py`.
Use `publication-status` to replay the resulting draft or reconciliation state.

### Repeated local numeral and attached ink while the line is unresolved

A repeated-number panorama can establish a route's sourced photograph
membership even if no complete path, pitch chain or end can be followed.
The deterministic website inventory now retains a distinct
`repeated-caption-number-attached-ink-v1` observation: at least two checked
same-colour, same-number local markers, matching the exact unique authored
numbered caption and current catalogue row, and a native attached chromatic
component at one or more of those numerals. The component is measured in
the actual original, without filling gaps or following a competing branch.
Known foreign-wall markers are never used. The original, caption locator,
marker and exact native crop digest are bound in the blocked trace
requirement. This is a membership proof, not a trace, and neither promotes
geometry nor says which endpoints are correct.

The optional existing pending-source-line owner capability may scope a
missing line to those authenticated original/photo projections. Ordinary
Catalog preparation, current source-fact/requirement recheck, proof crop
integrity, seals, and receipt checks still apply. This new membership
admission does not revive a completed drawing or alter an already verified
sibling's trace. Other missing elements, in particular photographs,
remain ordinary publication blockers; a prepared shared background or
unattributed plate is not an approved route photograph.

Separately, unbound embedded key rows and unread key columns are source
coverage holds, not catalogue membership. An overlaid key's letter and
numeric namespaces and individually observed native row/column boxes
remain distinct on the read-only observer ledger; only exact duplicates
share an observation. These holds can issue ordinary bounded printed-key
questions against that original, even when no subject has safely been
assigned. Photo preparation and pending Catalog projection holds are
visible per appearance. A result cannot create an automatic route or
approve an unprepared annotated photo.

A newly identified route photograph is separate from drawing completion.
If no ordinary photo association exists for a named route, two distinct
original panoramas can corroborate its photo-only membership with the
existing native swatch-numeral reader: at least two unambiguous same-colour
numbers per view, original frame locations, rim/attached pigment, multiple
independent OCR/glyph votes, exact unique authored number/name/grade rows
and their matching language citations. Only this positive membership
enters the existing `rock_photo` source fact path. The ordinary registered
frame and Catalog asset/preparation receipt are still required; no false
photograph omission, raw-annotated image relabel, full line, or pitch
sequence is synthesized. This fallback neither adds incidental media to
an already photo-attributed route nor identifies a differently numbered
historical plate. Unknown artwork and other per-view requirements remain
independently visible to the observer.
### Independent recheck of a settled static-verifier refusal (zero dispatch)

A native response can be a genuine structured `candidate` even if the
worker hands off no code because the trusted static gate refuses the tree.
Future refusals retain a `native_static_rejected` history event, original
native result digest and prospective private commit, exact gate file SHA,
code and reader path. The ordinary work submission still records
`reader_candidate_failed_static_gate_policy`; this does not requeue or
redispatch a settled candidate. A candidate rejected before this diagnostic
existed is recheckable only with all of the original independent artifacts.

The external verifier operator, **not** the automatic reader-editing role,
can re-evaluate that exact retained native result with the changed trusted
verifier. Keep the closed SQLite copies and original plan, approved scope
registry, and structured output in a private protected directory. Do not
expose retained signed handles, native connection identity or raw SQLite
contents to an untrusted candidate. Keep the old verifier bytes and its
independent SHA. A separate writable private bare candidate repository
(no remote, exact original baseline) and a protected writable output
directory are required. From the trusted checkout, use:

```sh
PYTHONPATH=workers/guide_observer/src python -B workers/guide_observer/engineering_recheck.py \
  --work WORK.sqlite --work-sha EXACT_WORK_SHA \
  --ledger OBSERVER.sqlite --ledger-sha EXACT_LEDGER_SHA \
  --broker BROKER.sqlite --broker-sha EXACT_BROKER_SHA \
  --plan ORIGINAL_PLAN.json --plan-sha EXACT_PLAN_SHA \
  --scope ORIGINAL_SCOPE.json --scope-sha EXACT_SCOPE_SHA \
  --native-output ORIGINAL_STRUCTURED_OUTPUT.json --native-output-sha EXACT_OUTPUT_SHA \
  --previous-gate OLD_TRUSTED_GATE.py --previous-gate-sha EXACT_OLD_GATE_SHA \
  --gate workers/guide_observer/engineering_gate.py --gate-sha EXACT_NEW_GATE_SHA \
  --broker-receipt-sha EXACT_RETAINED_BROKER_JOB_RECEIPT_SHA \
  --baseline EXACT_ORIGINAL_BASE --git-dir PRIVATE_BARE_REPO \
  --output-directory PRIVATE_NEW_RESULTS
```

The tool reconstructs the original request key and byte SHA from the
retained offer, ordinary ledger, base reader bytes and original scope and
route. It checks the immutable broker candidate, exact native/canary call
IDs and evidence-byte digests, including the actually used subset of the
original signed preflight reads. It proves the old static refusal on the
same deterministic commit and runs the new static verifier. No feed or
broker network call is made; no worker state or broker journal is changed.
Only a statically accepted candidate receives an unreviewed private branch
and a separate normal independent-review handoff. The report explicitly
records prior worker refusal and native outcome, both verifier results,
all input pins, zero dispatch and no promotion authority. Replaying exact
inputs reuses the same immutable result; mismatched inputs and a still
refused candidate never construct an approved handoff. This observes a
historical snapshot, not a new authorization of a current source hold.

Use the emitted candidate file with the normal `engineering_review.py`
independent checker, supplying the **separately trusted** current
qualification evidence and original baseline. Static acceptance does not
prove the named hold was clearable, the prior native task was substantively
correct, or any affected/unchanged official route is safe. Do not publish,
retry or promote on the strength of static recheck alone.

### External targeted negative review of a rechecked native reader

The full independent gate still requires the complete edition/corpus,
receipt and comparison manifest for a pass. A statically accepted historical
recheck can separately have one decisive **negative**: its independently
reopened original and exact paired detector still produce the same nonempty
targeted failure. A previous owner drawing can be valid independently of
that retained low-level diagnostic. Neither conclusion certifies the rest
of that edition.

The external checker (never the reader worker or publisher) can issue an
immutable standard review envelope with a separate rejection-only evidence
domain using `engineering_targeted_review.py`. The checker-owned trust
manifest uses contract `rockingest.reader-engineering-targeted-negative.v1`,
profile `website-unchanged-numbered-marker-diagnostic.v1`, and independent
`checkerId` / `runnerId`. Its seven exact path/SHA descriptors are:

- `handoff`: the candidate emitted by the ordinary static recheck.
- `staticRecheck`: its retained independently verified recheck report.
- `workerPlan`: the exact original **inner** worker plan pinned in that
  report (not an outer subprocess receipt wrapper); `scopeRegistry` is
  the original independent scope registry.
- `currentInventory`: a trusted current head census with source/edition,
  heads including the exact current section inventory ID and canonical
  input hash, and its `currentInput` entries/appearances.
- `auditProgram` and `auditResult`: the independently assessed executed
  audit source and retained result. This external checker authorizes the
  **report**; neither source nor candidate code is executed by the receipt
  writer. The website marker profile requires the actual target row,
  source subject/slot/original/numeral, preserved current requirement and
  exact marker point/crop roster, same nonempty before/after issue count
  and one digest attesting identical actual detector outputs; the independent
  audit must really have compared both outputs, not inferred equality
  from their counts. The changed files and unchanged detector bytes are
  rechecked from the original Git objects.

All inputs remain protected checker-owned files outside repository
worktrees, with exact hashes externally supplied. Start with a no-write
validation:

```sh
python3 -I /trusted/rockingest/workers/guide_observer/engineering_targeted_review.py \
  --git-dir /checker/reader.git --baseline EXACT_ORIGINAL_BASE \
  --trust /checker/targeted/trust.json --trust-sha256 EXACT_MANIFEST_SHA \
  --review-directory /checker/reviews
```

For a verified negative, repeat with `--record`. Exact replay is immutable
and idempotent; malformed, stale, wrong-source or ambiguous measurements
produce no receipt. There is no passing outcome in this domain. Its
standard review envelope says rejected, target coverage is exactly one,
and the separate gate-result contract explicitly reports
`independent_full_corpus_not_run`, with owner receipts not requalified.
The existing publisher refuses it. The original coordinator terminal
history, hold age, native journal and work state are not rewritten; this
review is durable against the same original work and rechecked handoff.
No native retry, owner operation or automatic reader promotion results.

### Explicit expanded internal engineering profile

The external engineering release may commission `reader-source-mapping-v1`
separately on both the broker and ordinary consumer. Without the exact matching
profile and pinned gate the old reader-only access remains unchanged. The
consumer adds `--access-profile reader-source-mapping-v1`; the broker's
protected config also requires `accessProfile`, `readRepository` (absolute,
read-only independent bare baseline Git copy), `readBaseline` (exact historical
commit) and `diagnosticTurns` (0–3). No checkout, Git network, raw database
credentials, owner credentials, or shell are available to native inference.

The new native schema is `reader-source-mapping-edits-v3`: final candidate or
no-code results carry `reads:[]`; an intermediate `read_context` returns an empty
reason/targets/edits and at most four typed selectors `{kind,key,page}`.
`code` selects an exact baseline code path from the pinned Git object catalogue;
`source_projection` and `source_log` select a current offered work ID. Pages
are 12 KiB UTF-8 windows (complete codepoints) with source or commit/object
digest, page digest, range and next page. Production code, ordinary tests and
checker implementation can be read (never authority to change them), while
answer-bearing independent artifacts, protected references, candidate/post-fix
trees and credentials are excluded. The source diagnostics GET uses the same
existing source/edition/receipt/snapshot grant and exact signed item evidence,
and returns only scoped ordinary projection and bounded typed source-run
metadata. Missing/expired/replaced evidence stops further dispatch.

Each additional turn uses the ordinary commissioned native reservation path;
it is not a separate quota or free call. The new vision+structured canary checks
the actual edit and typed read shape. No route/account switches to manufacture
quota. The private journal retains each diagnostic request, page digest and
provider attempt ID before a following call. Repeated pages are refused. A
turn or real reservation cap leaves `diagnostic_budget_exhausted` without a
speculative retry. Outside write authority, an explicit
`external_engineering_proposal` event binds current held source evidence and
has `writeAuthorized:false`. The CLI `--list-code` and
`--read-code <path>` expose the pinned production code without any inference.

This is an access and admission boundary, not a source qualification or a
change to source/owner verifiers. A static scope failure, an incomplete
independent replay or a native abstention remains held. Candidate-only Git
branches are unreviewed, and no external publication is enabled by this
profile. The existing pause and separate publisher setting remain required;
a frozen release must not enable promotion.

The v3 request separates `editableIndex` (every currently authorized exact
baseline path and content SHA-256) from bounded initial `readers` (at most
380 KiB of exact text). A deferred editable file must first be genuinely read
through typed diagnostic pages covering the returned unique anchor; the
broker and worker independently reopen that anchor from their pinned Git
tree. An absent helper file may have any new generic pure
`reader_extension_<identifier>.py` name in an approved source directory;
future implementation filenames are never supplied as historical hints.
Mixed modules allow alternate nonshadowing new pure helpers while their
existing protected functions and dependency imports stay byte-identical.

A restart resumes only a documented intermediate model read decision if
its exact prior native call receipt, requested pages, original evidence,
commissioned route and local diagnostic cap all still bind. A terminal
stop or any unconfirmed subsequent paid call is retained instead of retried.
The supervisor and publisher both respect the separately operator-owned
`freeze-promotions` marker beside `pause`; review and private study can
continue but no branch or PR write is admitted.

An independently authorized retrospective finding uses the separately typed
`externalFinding` marker, one bound primary work (no section/inventory
invention), and the existing evidence capability with external-finding
digest headers. It needs separately protected broker configuration
`externalFindings:true`. The external observer adapter owns independent
finding registration and grant validation; this transport does not issue
findings or turn a retrospective claim into ordinary current source evidence.

Expanded source-mapping broker startup checks the executable Git path, the exact
bare no-remote read repository and the pinned original commit/tree before native
admission. Authenticated route health and candidate submission return precise
bounded `reader_diagnostic_{git,repository,baseline}_unavailable` conditions;
an exact source catalogue mismatch returns
`reader_diagnostic_baseline_binding_changed`. The worker retains the work as a
prerequisite/backoff rather than a completed negative or uncertain paid call.
These are dependency diagnostics, not evidence that a reader failed. No
credentials, file paths or Git stderr are reported.

Expanded native requests now use the explicitly keyed paged-v1 code index.
The independently reopened historical Git catalogue covers production source,
ordinary tests, apps, SQL migrations, operations and root/build configuration.
Checker algorithms are read-only; protected independent references, score
fixtures, benchmark answers, live credential/account records, and private
runtime state remain inaccessible. The model receives complete compact path
names and may use code_index (root plus page) for exact catalogue metadata or
code (file path plus page) for actual source bytes. Each index receipt binds
baseline, catalogue checksum, byte range and page digest, independently
validated by the worker. Eager editable bodies shrink to fit the fixed wire
limit rather than discarding code paths. New mode and field-specific
vision/JSON canary have distinct immutable identities; a settled old work
journal cannot be reissued under the new mode. The edit allowlist is unchanged.

Ordinary producer diagnostics use the dedicated engine-only
ENGINE_GUIDE_OBSERVER_GRANT_FILE (exact sources/editions/originals/intake actor
scopes, separate signing key). The broker receives only the observer HTTP token
and current per-evidence capability. The current ordinary source projection
and safe bounded operational log categories are reopened via the
/guide-observer/v1/editions/{source}/{edition}/sections/{inventory}/reader-diagnostics/{evidence}
route (edition-level numbered-PDF route omits inventory); the engine performs
a read-only repeatable-read transaction and checks current edition, item,
snapshot, signature/expiry and original receipt. Unknown error text is digest
only. No importer DB credentials, arbitrary SQL or raw sensitive logs are
given to an engineering actor or broker.

The next expanded response contract, reader-source-mapping-edits-v4, uses
codeIndexMode search-v1. It keeps the verified ordinary source path universe
and exact existing proof rules, and makes large historical files navigable:
each diagnostic read has fields kind/key/page/query/line. The model can
request code_search (literal text in an exact offered file), code_symbols
(actual existing definition names, signatures and lines), code_window
(raw UTF-8 context around an exact positive line), code_symbol (unique
existing symbol or exact declaration line; ambiguous names refuse), or
source_search (literal field/value search over the signed current scoped
projection/log). Four reads remain the cap per diagnostic round (zero
through three commissioned rounds). No regex, arbitrary commands, loose
repository paths or unscoped source queries. Search findings contain exact
line/adjacent context with a source blob and digest plus separate result
digest. A deferred edit still requires an actual raw code/window/symbol
anchor read, not just a search excerpt or symbol summary.

Compact editable symbol inventory and current symptom-token ordering are
derived only from the unchanged pinned historical source and actual held
item, without experimenter or future-fix paths. Every continuation exposes
its remaining rounds and on the final answer explicitly says submit a
supported candidate or abstain. V4 has a separate typed vision/schema
canary and immutable request identity. A prior settled V3 no-code, or
ambiguous reservation, does not become a retry; any separate experimental
benchmark round requires new independently authorized work and all budget
and routing history is retained. Each root index remains paged; literal
search is restricted to exact offered files or exact scoped source work,
rather than an unbounded checkout/source scan.

V5 (reader-source-mapping-edits-v5, codeIndexMode trace-v1) extends diagnosis
without changing any checker, verifier, owner contract or editable authority.
The exact immutable baseline catalogue now supports tree_search for a literal
ASCII term in ordinary tests, ordinary production code, all readable code,
or an exact offered subtree. The broker invokes a single bounded read-only
Git match-list against the exact enumerated approved files; no shell,
unbounded external search or reference paths. Results contain the complete
matching-file count, stable six-file pages, exact original blob and line
locations, nearby ordinary test names where available, and bounded snippets.
More matches are explicitly paged, not treated as absent. A code search
result alone never establishes a writable anchor. The initial context adds
ordinary test path candidates and published schema path candidates computed
from the actual historical catalogue, not known fixes.

The engineer is asked to trace source observation, evidence binding,
assembly and published contract before changing a field. Existing ordinary
tests/callers and contracts are available for diagnosis and must not be
edited to pass a candidate. A source-side numeral or reading is not
automatically the corresponding public presentation field. The genuine
historical source-number, grade and physical-hold fixtures showed that an
ordinary test can be present even if a prior actor never opened it; cross-tree
search resolves that navigation limitation without disclosing future patches.
The V5 actual-pre-fix control locates the source-number test's original
assertion through the ordinary test index; the protected oracle is never
read by the actor and no new acceptance shortcut is added.

A V5 no-code answer has an explicitly bounded proposed diagnosis (cause,
requested action, short explanation, exact observed code line references,
current primary evidence IDs). Both broker and worker independently bind
references to actual supplied code/data and baseline; invalid/fabricated
references are refused. The durable native and external proposal events
identify the diagnosis as unreviewed; no owner write, hold clearing, branch
or checker credit follows. Machine refusals (timeouts, failed canaries,
budget exhaustion, stale evidence) carry no model diagnosis. Candidate/read
context must supply the exact empty diagnostic object. Distinct V5 request
and fresh vision/schema canary identities retain old V3/V4 reservations and
outcomes; old V4 helper mode remains available for independently authorized
historical comparison only. Ordinary current source/log reads remain the
signed item/edition HTTP route and real repeatable-read/read-only
PostgreSQL query; the optional PostgreSQL control separately verifies target
section/edition filtering, foreign and superseded rejection, and raw
exception/capability redaction under the database transaction.

The V5 read-only catalogue audit also admits the verified ordinary
extensionless production launchers, ordinary observer test modules,
backup/capture fixture implementation, algorithm-only readback/checker
scripts, and the published RockSuite delivery/assembly documentation
that were formerly omitted from the source index. This is implemented by
the read protocol only, not the gate's editable policy. Independent
reference-generators and source-specific oracle comparisons with embedded
guide answers (for example compare_sources.py), gold/reference corpora,
checker acceptance fixtures, private evidence/answer artifacts and runtime
credentials remain unoffered in benchmark mode. The ordinary production
verification and JSON contract definitions remain visible. Blind
qualification uses the precise pre-fix tree; no later commit, reference
body or expected benchmark output is accepted as diagnostic input.

### Independent benchmark material is not actor context

Neither ordinary nor expanded diagnostic lookup may expose benchmark case,
checker-only reference, expected-outcome, score, measurement or threshold
material, including nested/versioned benchmark directories. This restriction
is applied independently by the gate and native wire (before any ordinary
trace-only path exceptions). Future diagnostic profiles inherit the mask.
Answer-free ordinary source, tests and checker algorithms remain readable;
read visibility never grants edit authority. Previously sealed historical
request/catalogue identities are not rewritten.
